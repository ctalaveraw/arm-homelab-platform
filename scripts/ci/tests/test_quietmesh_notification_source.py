"""Offline source stream identity, cursor and outbox transaction tests."""

import copy
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notification_receipts import batch_at, stamp
from test_quietmesh_notify import NOW, notify

sources = notify.sources
core = notify.core
SOURCE = "fixture.source"
STREAM = "fixture-instance-1"


def live(position, receipt=None):
    return {"cursor": position, "origin": "native", "delivery_eligible": True,
            "receipt": receipt or batch_at()["receipts"][0]}


def excluded(position, origin="historical"):
    return {"cursor": position, "origin": origin, "delivery_eligible": False,
            "receipt_id": f"fixture-excluded-{position}"}


def page(after, rows, stream=STREAM):
    return {"schema": sources.SCHEMA, "source": SOURCE, "stream": stream,
            "after_cursor": after, "rows": rows}


class SourceCursorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "events.sqlite3"

    def activate(self, after=0):
        return sources.activate(self.path, SOURCE, STREAM, after, stamp(NOW), NOW)

    def position(self):
        return sources.inspect_source(self.path, SOURCE)["cursor"]

    def test_activation_is_explicit_immutable_and_idempotent(self):
        with self.assertRaises(sources.SourceHold):
            sources.admit_page(self.path, page(0, [live(1)]), NOW)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.activate(4))
        self.assertFalse(self.activate(4))
        with self.assertRaises(sources.SourceHold):
            self.activate(5)
        with self.assertRaises(sources.SourceHold):
            sources.activate(self.path, SOURCE, "replacement", 4, stamp(NOW), NOW)
        self.assertEqual(self.position(), 4)

    def test_initial_cursor_and_exact_last_page_replay(self):
        self.activate(4)
        first = page(4, [live(5), excluded(6), excluded(7, "synthetic")])
        result = sources.admit_page(self.path, first, NOW)
        self.assertEqual(result, {"created": 1, "duplicates": 0, "cursor": 7,
                                  "historical_skipped": 0, "excluded": 2, "replayed": False})
        replay = sources.admit_page(self.path, copy.deepcopy(first), NOW + 3600)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["created"], 0)
        self.assertEqual(self.position(), 7)
        self.assertEqual(core.inspect(self.path)["pending"], 1)
        sources.admit_page(self.path, page(7, [live(8)]), NOW + 3600)
        with self.assertRaises(sources.SourceHold):
            sources.admit_page(self.path, first, NOW + 3600)
        self.assertEqual(self.position(), 8)

    def test_ineligible_native_and_noncontiguous_rows_fail_closed(self):
        self.activate()
        for rows in ([live(2)], [live(1), live(3)], [dict(live(1), delivery_eligible=False)],
                     [dict(excluded(1), origin="native")], [dict(live(1), origin="synthetic")],
                     [dict(live(1), delivery_eligible=1)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                sources.admit_page(self.path, page(0, rows), NOW)
            self.assertEqual(self.position(), 0)
            self.assertEqual(core.inspect(self.path)["pending"], 0)

    def test_wrong_stream_and_changed_replay_are_holds(self):
        self.activate()
        first = page(0, [live(1)])
        sources.admit_page(self.path, first, NOW)
        different = copy.deepcopy(first)
        different["rows"][0]["receipt"]["summary"] = "Modified receipt"
        for proposed in (different, page(1, [live(2)], "other"), page(2, [live(3)])):
            with self.assertRaises(sources.SourceHold):
                sources.admit_page(self.path, proposed, NOW)
        self.assertEqual(self.position(), 1)
        self.assertEqual(core.inspect(self.path)["pending"], 1)

    def test_failure_after_event_insert_rolls_back_cursor_and_queue(self):
        self.activate()
        original = core.insert_prepared

        def interrupted(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("simulated interruption before cursor update")

        p = page(0, [live(1)])
        with patch.object(core, "insert_prepared", interrupted), self.assertRaises(RuntimeError):
            sources.admit_page(self.path, p, NOW)
        self.assertEqual(self.position(), 0)
        self.assertEqual(core.inspect(self.path)["pending"], 0)
        self.assertEqual(sources.admit_page(self.path, p, NOW)["created"], 1)

    def test_conflict_and_capacity_roll_back_cursor_and_new_events(self):
        self.activate()
        receipt = batch_at()["receipts"][0]
        sources.admit_page(self.path, page(0, [live(1, receipt)]), NOW)
        conflict = dict(receipt, summary="Conflict")
        with self.assertRaises(core.EventConflict):
            sources.admit_page(self.path, page(1, [live(2), live(3, conflict)]), NOW)
        self.assertEqual(self.position(), 1)
        with patch.object(core, "MAX_EVENTS", 2), self.assertRaises(core.LedgerFull):
            sources.admit_page(self.path, page(1, [live(2), live(3)]), NOW)
        self.assertEqual(self.position(), 1)
        self.assertEqual(core.inspect(self.path)["pending"], 1)

    def test_local_source_inventory_inactive_and_read_only(self):
        empty = sources.inspect_all(self.path)
        self.assertEqual(empty["state"], "not_activated")
        self.assertFalse(self.path.exists())
        self.activate()
        sources.admit_page(self.path, page(0, [live(1)]), NOW)
        before = self.path.read_bytes()
        report = sources.inspect_all(self.path)
        self.assertEqual((report["state"], report["count"], report["upstream_freshness"]),
                         ("activated", 1, "not_checked"))
        self.assertEqual(report["cursors"][0]["current"], 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_retained_capacity_holds_source_cursor_without_forgetting_accepted(self):
        self.activate()
        receipt = batch_at()["receipts"][0]
        sources.admit_page(self.path, page(0, [live(1, receipt)]), NOW)
        core.dispatch_one(self.path, NOW, lambda _: None)
        with patch.object(core, "MAX_RETAINED_EVENTS", 1):
            with self.assertRaises(core.HistoryFull):
                sources.admit_page(self.path, page(1, [live(2)]), NOW)
            self.assertEqual(self.position(), 1)
            result = sources.admit_page(self.path, page(1, [live(2, receipt)]), NOW)
            self.assertEqual((result["created"], result["duplicates"], self.position()), (0, 1, 2))
        self.assertEqual(core.inspect(self.path)["accepted"], 1)

    def test_existing_event_dedup_and_fixed_cutoff(self):
        self.activate()
        past = batch_at(NOW - 30)["receipts"][0]
        exact = batch_at()["receipts"][0]
        core.enqueue(self.path, notify.receipts.project(exact), NOW)
        result = sources.admit_page(self.path, page(0, [live(1, past), live(2, exact)]), NOW + 7200)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["historical_skipped"], 1)
        self.assertEqual(self.position(), 2)
        self.assertEqual(core.inspect(self.path)["pending"], 1)

    def test_empty_page_does_not_forget_previous_replay(self):
        self.activate()
        first = page(0, [excluded(1)])
        sources.admit_page(self.path, first, NOW)
        result = sources.admit_page(self.path, page(1, []), NOW)
        self.assertEqual(result["cursor"], 1)
        self.assertTrue(sources.admit_page(self.path, first, NOW)["replayed"])
        self.assertEqual(core.inspect(self.path)["pending"], 0)

    def test_bounds_and_invalid_receipt_never_advance(self):
        self.activate()
        invalid = batch_at()["receipts"][0]
        invalid["outcome"] = "observed"
        for p in (page(0, [live(1), live(2, invalid)]),
                  page(False, []), page(0, [excluded(i) for i in range(1, 34)]),
                  page(0, [live(1, batch_at(NOW + 60)["receipts"][0])])):
            with self.assertRaises(ValueError):
                sources.admit_page(self.path, p, NOW)
        self.assertEqual(self.position(), 0)
        self.assertEqual(core.inspect(self.path)["pending"], 0)

    def test_legacy_database_remains_compatible(self):
        core.enqueue(self.path, notify.receipts.project(batch_at()["receipts"][0]), NOW)
        with self.assertRaises(sources.SourceHold):
            sources.inspect_source(self.path, SOURCE)
        self.activate()
        sources.admit_page(self.path, page(0, [live(1)]), NOW)
        delivered = []
        core.dispatch_one(self.path, NOW, delivered.append)
        core.dispatch_one(self.path, NOW, delivered.append)
        self.assertEqual(len(delivered), 2)
        self.assertEqual(self.position(), 1)

    def test_source_limit_and_no_production_selftest_write(self):
        with patch.object(sources, "MAX_SOURCES", 1):
            self.activate()
            with self.assertRaises(sources.SourceHold):
                sources.activate(self.path, "other.source", STREAM, 0, stamp(NOW), NOW)
        before = self.path.read_bytes()
        with (patch.object(notify, "EVENTS", self.path),
              patch.object(notify, "now", return_value=NOW),
              patch("builtins.print") as printed):
            notify.source_self_test()
        self.assertIn("no production cursor", str(printed.call_args_list))
        self.assertEqual(self.path.read_bytes(), before)


class PairedTerminalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.events, self.progress, self.state = (root / name for name in ("events", "progress", "status"))
        sources.activate(self.events, SOURCE, STREAM, 0, stamp(NOW), NOW)
        self.events.chmod(0o600)
        self.receipt = batch_at()["receipts"][0]
        self.fence = {name: self.receipt[name] for name in ("source", "operation_id", "correlation_id", "receipt_id")}
        self.fence.update(attempt=1, outcome="completed", occurred_at=self.receipt["occurred_at"])

    def admit(self, rows=None, fences=None):
        return notify.admit_terminal_page(self.state, self.events, self.progress,
                                          page(0, [live(1, self.receipt)] if rows is None else rows),
                                          [self.fence] if fences is None else fences, NOW)

    def counts(self):
        return (sources.inspect_source(self.events, SOURCE)["cursor"], core.inspect(self.events)["pending"],
                notify.progress_state.inspect(self.progress)["terminal_fences"])

    def test_commit_and_exact_replay_bind_attempt(self):
        self.assertEqual(self.admit()["created"], 1)
        self.assertEqual(self.counts(), (1, 1, 1))
        self.assertTrue(self.admit()["replayed"])
        with self.assertRaises(sources.SourceHold):
            self.admit(fences=[dict(self.fence, attempt=2)])
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_precommit_fault_rolls_back_both_databases(self):
        original = notify.progress_state.fence_in_transaction
        def interrupted(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("fixture interrupted after fence insert")
        with (patch.object(notify.progress_state, "fence_in_transaction", interrupted),
              self.assertRaises(RuntimeError)):
            self.admit()
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertEqual(self.admit()["created"], 1)
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_process_exit_before_commit_recovers_both_ledgers(self):
        # Real abrupt process exit after both ledgers have been written but
        # before commit; disposable local files only.
        worker = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import notification_source as source
import notification_progress_state as progress
original = progress.fence_in_transaction
def interrupt(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(73)
progress.fence_in_transaction = interrupt
request = json.load(sys.stdin)
source.admit_page_with_fences(Path(sys.argv[2]), Path(sys.argv[3]), **request)
"""
        result = subprocess.run([sys.executable, "-IB", "-c", worker,
                                 str(Path(notify.__file__).parent), str(self.events), str(self.progress)],
                                input=json.dumps({"page": page(0, [live(1, self.receipt)]),
                                                  "fences": [self.fence], "current": NOW}),
                                text=True, capture_output=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 73, result.stderr)
        # Reopen writable connections to allow SQLite hot-journal recovery
        # before read-only diagnostics. This never alters production state.
        with closing(core.connect(self.events)), closing(notify.progress_state.connect(self.progress)):
            pass
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertEqual(self.admit()["created"], 1)

    def test_replay_missing_fence_is_hold_not_reconstruction(self):
        self.admit()
        with closing(sqlite3.connect(self.progress)) as db:
            db.execute("DELETE FROM fences")
            db.commit()
        with self.assertRaises(sources.SourceHold):
            self.admit()
        self.assertEqual(self.counts(), (1, 1, 0))

    def test_ineligible_mismatched_and_missing_fences_hold(self):
        with self.assertRaises(ValueError):
            self.admit(rows=[dict(live(1, self.receipt), delivery_eligible=False)])
        for fences in ([], [dict(self.fence, outcome="failed")],
                       [dict(self.fence, correlation_id="different")],
                       [dict(self.fence, receipt_id="different")]):
            with self.assertRaises(ValueError):
                self.admit(fences=fences)
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_holds_and_pre_cutoff_records_do_not_fence(self):
        hold = dict(self.receipt, outcome="uncertain", postcondition="unknown")
        past = batch_at(NOW - 1)["receipts"][0]
        with self.assertRaises(sources.SourceHold):
            self.admit(rows=[live(1, hold), live(2, past)])
        result = self.admit(rows=[live(1, hold), live(2, past)], fences=[])
        self.assertEqual((result["historical_skipped"], self.counts()), (1, (2, 1, 0)))

    def test_capacity_rejection_and_sender_contention(self):
        with patch.object(core, "MAX_EVENTS", 0), self.assertRaises(core.LedgerFull):
            self.admit()
        with notify.sender_lock(self.state), self.assertRaises(notify.SenderBusy):
            self.admit()
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_wal_mode_holds_without_cursor_or_fence(self):
        with closing(sqlite3.connect(self.events)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        with self.assertRaises(sources.SourceHold):
            self.admit()
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_atomic_fence_conflict_rolls_back_entire_page(self):
        other = batch_at()["receipts"][0]
        other_fence = {name: other[name] for name in ("source", "operation_id", "correlation_id", "receipt_id")}
        other_fence.update(attempt=1, outcome="completed", occurred_at=other["occurred_at"])
        notify.progress_state.fence_attempt(self.progress, dict(other_fence, receipt_id="conflict"), NOW)
        with self.assertRaises(notify.progress_state.ProgressHold):
            self.admit(rows=[live(1, self.receipt), live(2, other)], fences=[self.fence, other_fence])
        self.assertEqual(self.counts(), (0, 0, 1))


if __name__ == "__main__":
    unittest.main()
