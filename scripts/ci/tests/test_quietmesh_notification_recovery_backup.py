"""Independent backup and receipt acceptance: local fixtures only."""
# ruff: noqa: I001
import os
import tempfile
import unittest
from pathlib import Path

from test_quietmesh_notification_progress import observation
from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify

import notification_recovery_backup as backup


class RecoveryBackupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_atomic_bundle_replay_tamper_and_extra_directory(self):
        stage = self.root / ".staging-test"
        stage.mkdir(mode=0o700)
        files = {f"pair/file-{i}": backup.write_item(stage, f"pair/file-{i}", bytes([i]))
                 for i in range(6)}
        result = backup.finalize(stage, self.root, files, {}, os.geteuid())
        target = self.root / result["checkpoint"]
        self.assertTrue(result["changed"])
        self.assertFalse(stage.exists())
        self.assertEqual(backup.verify_bundle(target, result["manifest_sha256"], os.geteuid())["files"], files)
        stage.mkdir(mode=0o700)
        for i in range(6):
            backup.write_item(stage, f"pair/file-{i}", bytes([i]))
        replay = backup.finalize(stage, self.root, files, {}, os.geteuid())
        self.assertFalse(replay["changed"])
        (target / "extra").mkdir()
        with self.assertRaises(ValueError):
            backup.verify_bundle(target, result["manifest_sha256"], os.geteuid())
        (target / "extra").rmdir()
        (target / "pair/file-0").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            backup.verify_bundle(target, result["manifest_sha256"], os.geteuid())

    def test_exact_terminal_receipt_and_accepted_progress(self):
        events, progress, state = (self.root / name for name in ("events", "progress", "state"))
        source = "fixture.source"
        snapshot = {"schema": notify.trusted_source.SCHEMA, "source": source, "stream": "a" * 32,
                    "published_at": stamp(NOW), "rows": []}
        approval = {**notify.trusted_source.candidate(snapshot, NOW), "activation_authorized": True}
        notify.sources.activate(events, source, snapshot["stream"], 0, approval["cutoff"], NOW)
        events.chmod(0o600)
        receipt = notify.receipt_test_batch(NOW)["receipts"][0]
        receipt.update(source=source, receipt_id="b" * 64)
        fence = {name: receipt[name] for name in ("source", "receipt_id", "operation_id",
                                                  "correlation_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        sample = observation(source=source, operation_id=receipt["operation_id"],
                             correlation_id=receipt["correlation_id"])
        notify.progress_state.record(progress, sample, NOW - 60)
        notify.progress_state.record_acceptance(progress, sample, NOW - 60, NOW)
        snapshot["rows"].append({"row": {"cursor": 1, "origin": "native",
                                         "delivery_eligible": True, "receipt": receipt}, "fence": fence})
        with notify.sender_lock(state):
            notify.trusted_source.admit_verified_snapshot(events, progress, snapshot, approval, NOW)
        report = backup.audit_receipt(events, progress, receipt["receipt_id"])
        self.assertTrue(report["exact_terminal_fence"])
        self.assertFalse(report["terminal_provider_accepted"])
        self.assertFalse(report["progress_replay_eligible"])
        self.assertEqual(report["accepted_progress_baselines"], 1)
        sent = []
        notify.core.dispatch_burst(events, sent.append, lambda: NOW, lambda: 0)
        report = backup.audit_receipt(events, progress, receipt["receipt_id"])
        self.assertTrue(report["terminal_provider_accepted"])
        self.assertEqual(report["fenced_pending_scopes"], 0)
        self.assertFalse(report["delivery_attempted"])
        self.assertEqual(report, backup.audit_receipt(events, progress, receipt["receipt_id"]))
        self.assertEqual(len(sent), 1)
        with self.assertRaises(ValueError):
            backup.audit_receipt(events, progress, "c" * 64)
