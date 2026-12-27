"""Offline source stream identity, cursor and outbox transaction tests."""

import copy
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
