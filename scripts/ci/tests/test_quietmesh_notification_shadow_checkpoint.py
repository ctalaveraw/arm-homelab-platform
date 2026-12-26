"""Shadow continuity across controller invocations, never a delivery cursor."""

import asyncio
import fcntl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notification_journal_audit import STAMP, audit, page
from test_quietmesh_notify import notify

NEW = "2026-12-26T00:01:00Z"


def report(total, previous=None, published=STAMP, stream="a" * 32, mutate=None):
    state = audit.JournalAudit(previous)
    while not state.complete:
        value = page(total, state.after, stream)
        value["published_at"] = published
        if mutate is not None:
            mutate(value)
        state.accept(value)
    return state.report()


class PrefixTests(unittest.TestCase):
    def test_append_preserves_prefix_inside_page(self):
        previous = audit.checkpoint_from_report(report(11))
        result = report(23, previous, NEW)
        self.assertEqual(result["shadow_prefix_verified_rows"], 11)
        self.assertEqual(result["rows_audited"], 23)
        self.assertNotEqual(result["projection_sha256"], previous["projection_sha256"])
        self.assertEqual(report(11, previous)["projection_sha256"], previous["projection_sha256"])

    def test_zero_baseline_and_exact_page_boundary(self):
        for size in (0, 10, 512):
            previous = audit.checkpoint_from_report(report(size))
            with self.subTest(size=size):
                result = report(size, previous)
                self.assertEqual(result["shadow_prefix_verified_rows"], size)
                self.assertEqual(result["projection_sha256"], previous["projection_sha256"])

    def test_rollback_stream_and_publication_regression_hold(self):
        previous = audit.checkpoint_from_report(report(11, published=NEW))
        for args in ((10, NEW, "a" * 32), (11, NEW, "b" * 32),
                     (11, STAMP, "a" * 32), (12, NEW, "a" * 32)):
            with self.subTest(args=args), self.assertRaises(audit.AuditHold):
                report(args[0], previous, args[1], args[2])

    def test_replacement_of_old_row_holds_even_with_same_receipt_id(self):
        previous = audit.checkpoint_from_report(report(11))
        def mutate(value):
            if value["after_cursor"] == 10:
                value["rows"][0]["scratch_cleanup"] = "pass"
        for total in (11, 23):
            with self.subTest(total=total), self.assertRaises(audit.AuditHold):
                report(total, previous, NEW, mutate=mutate)

    def test_invalid_checkpoint_schema_and_digest_hold(self):
        previous = audit.checkpoint_from_report(report(0))
        for key, value in (("schema", "unknown"), ("rows_audited", True),
                           ("projection_sha256", "invalid"), ("published_at", "bad")):
            with self.subTest(key=key), self.assertRaises(audit.AuditHold):
                audit.JournalAudit(dict(previous, **{key: value}))


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "shadow.json"

    def query(self, total=0, published=STAMP, stream="a" * 32, mutate=None):
        async def fetch(after):
            value = page(total, after, stream)
            value["published_at"] = published
            if mutate is not None:
                mutate(value)
            return value
        async def run(previous):
            return await audit.audit_pages(fetch, previous)
        return run

    def test_explicit_initialization_no_reset_on_restart(self):
        with self.assertRaises(audit.AuditHold):
            notify.checkpoint_terminal_journal(self.path, False, self.query())
        self.assertFalse(self.path.exists())
        first = notify.checkpoint_terminal_journal(self.path, True, self.query())
        self.assertEqual(first["shadow_checkpoint"], "initialized")
        before = self.path.read_bytes()
        stamp = self.path.stat().st_mtime_ns
        with self.assertRaises(audit.AuditHold):
            notify.checkpoint_terminal_journal(self.path, True, self.query(1, NEW))
        same = notify.checkpoint_terminal_journal(self.path, False, self.query())
        self.assertEqual(same["shadow_checkpoint"], "unchanged")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.path.stat().st_mtime_ns, stamp)

    def test_append_and_failed_mutation_leave_checkpoint_unchanged(self):
        notify.checkpoint_terminal_journal(self.path, True, self.query(11))
        result = notify.checkpoint_terminal_journal(self.path, False, self.query(23, NEW))
        self.assertEqual(result["shadow_checkpoint"], "advanced")
        self.assertEqual(result["prior_rows_verified"], 11)
        self.assertFalse(result["production_cursor_advanced"])
        self.assertEqual(result["events_enqueued"], 0)
        before = self.path.read_bytes()
        with self.assertRaises(audit.AuditHold):
            notify.checkpoint_terminal_journal(self.path, False, self.query(22, NEW))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(notify.read_shadow_checkpoint(self.path)["rows_audited"], 23)

    def test_partial_traversal_failure_and_precommit_error_preserve_state(self):
        notify.checkpoint_terminal_journal(self.path, True, self.query(11))
        before = self.path.read_bytes()
        def malformed(value):
            if value["after_cursor"] == 10:
                value["stream"] = "b" * 32
        with self.assertRaises(audit.AuditHold):
            notify.checkpoint_terminal_journal(self.path, False, self.query(23, NEW, mutate=malformed))
        with patch.object(notify, "write_json", side_effect=OSError("fixture")), self.assertRaises(OSError):
            notify.checkpoint_terminal_journal(self.path, False, self.query(23, NEW))
        self.assertEqual(self.path.read_bytes(), before)

    def test_lock_contention_holds_before_query(self):
        notify.checkpoint_terminal_journal(self.path, True, self.query())
        before = self.path.read_bytes()
        with self.path.with_suffix(".lock").open("r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(audit.AuditHold):
                notify.checkpoint_terminal_journal(self.path, False, self.query(1, NEW))
        self.assertEqual(self.path.read_bytes(), before)

    def test_unsafe_checkpoint_and_lock_not_followed(self):
        target = self.path.parent / "target"
        target.write_text("do not modify")
        target.chmod(0o600)
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            notify.checkpoint_terminal_journal(self.path, True, self.query())
        self.path.unlink()
        lock = self.path.with_suffix(".lock")
        lock.unlink()
        lock.symlink_to(target)
        with self.assertRaises(OSError):
            notify.checkpoint_terminal_journal(self.path, True, self.query())
        self.assertEqual(target.read_text(), "do not modify")

    def test_duplicate_and_unsafe_mode_rejected_without_reset(self):
        notify.checkpoint_terminal_journal(self.path, True, self.query())
        self.path.chmod(0o644)
        with self.assertRaises(audit.AuditHold):
            notify.checkpoint_terminal_journal(self.path, False, self.query())
        self.path.chmod(0o600)
        original = self.path.read_text()
        self.path.write_text(original.rstrip()[:-1] + ', "schema": "duplicate"}')
        with self.assertRaises(audit.AuditHold):
            notify.checkpoint_terminal_journal(self.path, False, self.query())


if __name__ == "__main__":
    unittest.main()
