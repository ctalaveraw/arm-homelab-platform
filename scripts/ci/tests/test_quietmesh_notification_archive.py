"""Isolated ledger archive durability, replay and tamper tests."""
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from test_quietmesh_notification_progress import observation
from test_quietmesh_notification_progress_state import receipt
from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notification_source import SOURCE, STREAM, live, page
from test_quietmesh_notify import NOW, notify

archive = notify.archive
core = notify.core
sources = notify.sources


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "ledger"
        self.archives = self.root / "archives"
        self.event = notify.test_event(NOW)
        core.enqueue(self.path, self.event, NOW)
        self.path.chmod(0o600)
        core.dispatch_one(self.path, NOW, lambda _: None)

    def test_exact_restore_preserves_event_dedup_and_source_replay(self):
        sources.activate(self.path, SOURCE, STREAM, 0, stamp(NOW), NOW)
        first = page(0, [live(1)])
        sources.admit_page(self.path, first, NOW)
        before = self.path.read_bytes()
        saved = archive.export_snapshot(self.path, self.archives)
        bundle = self.archives / saved["archive"]
        self.assertEqual(archive.inspect(self.archives)["complete_candidates"], 1)
        self.assertTrue(archive.verify_archive(bundle, rehearse=True)["restore_rehearsed"])
        restored = self.root / "restore-only"
        shutil.copyfile(bundle / "ledger.sqlite3", restored)
        self.assertFalse(core.enqueue(restored, self.event, NOW))
        with self.assertRaises(core.EventConflict):
            core.enqueue(restored, dict(self.event, summary="conflicting"), NOW)
        self.assertTrue(sources.admit_page(restored, first, NOW)["replayed"])
        self.assertEqual(core.inspect(restored)["accepted"], 1)
        self.assertEqual(core.inspect(restored)["pending"], 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_archive_missing_or_tampered_manifest_holds(self):
        self.assertEqual(archive.inspect(self.archives)["state"], "not_initialized")
        self.assertFalse(self.archives.exists())
        saved = archive.export_snapshot(self.path, self.archives)
        bundle = self.archives / saved["archive"]
        manifest = bundle / "manifest.json"
        manifest.write_text(manifest.read_text().replace('"accepted":1', '"accepted":2'))
        with self.assertRaises(ValueError):
            archive.verify_archive(bundle)
        self.assertFalse(archive.inspect(self.archives)["content_verified"])

    def test_invalid_ledger_and_unknown_schema_rejected(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE unrecognized (value TEXT)")
            db.commit()
        with self.assertRaises(ValueError):
            archive.export_snapshot(self.path, self.archives)
        self.assertEqual(list(self.archives.iterdir()), [])

    def test_private_permissions_and_archive_count(self):
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            archive.export_snapshot(self.path, self.archives)
        self.path.chmod(0o600)
        for _ in range(archive.MAX_ARCHIVES):
            archive.export_snapshot(self.path, self.archives)
        with self.assertRaises(ValueError):
            archive.export_snapshot(self.path, self.archives)
        self.assertEqual(archive.inspect(self.archives)["state"], "review")

    def test_snapshot_bytes_changed_holds(self):
        saved = archive.export_snapshot(self.path, self.archives)
        bundle = self.archives / saved["archive"]
        with closing(sqlite3.connect(bundle / "ledger.sqlite3")) as db:
            db.execute("UPDATE events SET profile='verbose'")
            db.commit()
        with self.assertRaises(ValueError):
            archive.verify_archive(bundle)

class ProgressArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "progress.sqlite3"
        self.archives = self.root / "progress-archives"
        self.state = notify.progress_state
        self.first = observation()
        self.latest = observation(30, 2, NOW)
        self.state.record(self.path, self.first, NOW - 60)
        self.state.record_acceptance(self.path, self.first, NOW - 60, NOW)
        self.state.queue(self.path, self.latest, NOW, milestone_percent=10)
        self.claim = self.state.claim(self.path, NOW, milestone_percent=10)
        other = dict(self.latest, phase="verify")
        self.state.queue(self.path, other, NOW)
        retirement = {**{field: other[field] for field in notify.progress.IDENTITY},
                      "sequence": other["sequence"], "observation_sha256": self.state.observation_digest(other),
                      "receipt_id": "fixture-phase", "occurred_at": stamp(NOW)}
        self.state.retire_scope(self.path, retirement, NOW)
        fenced = dict(self.latest, operation_id="terminal")
        self.state.queue(self.path, fenced, NOW)
        self.state.fence_attempt(self.path, receipt(fenced), NOW)

    def test_exact_restore_preserves_pending_claim_retirements_and_fences(self):
        before = self.path.read_bytes()
        saved = archive.export_progress(self.path, self.archives)
        bundle = self.archives / saved["archive"]
        self.assertEqual(saved["counts"], {"scopes": 3, "fences": 1, "pending": 3, "retirements": 1})
        self.assertEqual(archive.inspect(self.archives, "progress")["complete_candidates"], 1)
        self.assertTrue(archive.verify_progress(bundle, rehearse=True)["restore_rehearsed"])
        restored = self.root / "restore-only.sqlite3"
        shutil.copyfile(bundle / "progress.sqlite3", restored)
        restored.chmod(0o600)
        self.assertTrue(self.state.settle(restored, self.latest, self.claim["token"], NOW + 1, True))
        self.assertIsNone(self.state.claim(restored, NOW + 60))
        self.assertEqual(self.state.inspect(restored)["retired_pending_scopes"], 1)
        self.assertEqual(self.state.inspect(restored)["fenced_pending_scopes"], 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_pending_refuses_archive(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE pending SET attempts=99")
            db.commit()
        with self.assertRaises(ValueError):
            archive.export_progress(self.path, self.archives)
        self.assertEqual(list(self.archives.iterdir()), [])

    def test_invalid_retirement_and_missing_state_fail_closed(self):
        absent_root = self.root / "absent-archives"
        with self.assertRaises(ValueError):
            archive.export_progress(self.root / "absent.sqlite3", absent_root)
        self.assertFalse(absent_root.exists())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE retirements SET source_receipt='invalid'")
            db.commit()
        with self.assertRaises(ValueError):
            archive.export_progress(self.path, self.archives)
        self.assertEqual(list(self.archives.iterdir()), [])

    def test_changed_archive_refuses_verification_and_wrong_kind(self):
        saved = archive.export_progress(self.path, self.archives)
        bundle = self.archives / saved["archive"]
        with self.assertRaises(ValueError):
            archive.verify_archive(bundle)
        with closing(sqlite3.connect(bundle / "progress.sqlite3")) as db:
            db.execute("UPDATE pending SET next_at=next_at+1")
            db.commit()
        with self.assertRaises(ValueError):
            archive.verify_progress(bundle)

    def test_legacy_export_does_not_migrate_source(self):
        legacy = self.root / "legacy.sqlite3"
        self.state.queue(legacy, self.first, NOW)
        with closing(sqlite3.connect(legacy)) as db:
            db.execute("DROP TABLE retirements")
            db.execute("PRAGMA user_version=2")
            db.commit()
        before = legacy.read_bytes()
        saved = archive.export_progress(legacy, self.archives)
        self.assertEqual(saved["state_version"], 2)
        self.assertTrue(archive.verify_progress(self.archives / saved["archive"], rehearse=True)["restore_rehearsed"])
        self.assertEqual(legacy.read_bytes(), before)
        self.assertEqual(self.state.inspect(legacy)["state"], "legacy")


class PairedArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.events, self.progress, self.state, self.archives = (
            self.root / name for name in ("events", "progress", "state", "archives"))
        core.enqueue(self.events, notify.test_event(NOW), NOW)
        self.events.chmod(0o600)

    def paired(self):
        sources.activate(self.events, SOURCE, STREAM, 0, stamp(NOW), NOW)
        rec = notify.receipt_test_batch(NOW)["receipts"][0]
        fence = {name: rec[name] for name in ("source", "operation_id", "correlation_id", "receipt_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        notify.admit_terminal_page(self.state, self.events, self.progress, page(0, [live(1, rec)]), [fence], NOW)

    def export(self):
        with notify.sender_lock(self.state):
            return archive.export_pair(self.events, self.progress, self.archives)

    def test_absent_progress_preserved_without_initializing_source(self):
        before = self.events.read_bytes()
        saved = self.export()
        self.assertIsNone(saved["progress"])
        self.assertEqual(saved["progress_state"], "not_initialized")
        self.assertFalse(self.progress.exists())
        self.assertTrue(archive.verify_pair(self.archives / saved["archive"], rehearse=True)["restore_rehearsed"])
        self.assertEqual(self.events.read_bytes(), before)
        self.assertEqual(archive.inspect(self.archives, "pair")["complete_candidates"], 1)

    def test_exact_pair_and_disposable_restore(self):
        self.paired()
        before = self.events.read_bytes(), self.progress.read_bytes()
        saved = self.export()
        self.assertEqual(saved["paired_terminal_events"], 1)
        self.assertTrue(archive.verify_pair(self.archives / saved["archive"], rehearse=True)["restore_rehearsed"])
        self.assertEqual((self.events.read_bytes(), self.progress.read_bytes()), before)

    def test_missing_link_and_missing_progress_hold(self):
        self.paired()
        with closing(sqlite3.connect(self.progress)) as db:
            db.execute("DELETE FROM fences")
            db.commit()
        with self.assertRaises(ValueError):
            self.export()
        self.progress.unlink()
        with self.assertRaises(ValueError):
            self.export()

    def test_tampered_progress_and_wrong_manifest_hold(self):
        self.paired()
        saved = self.export()
        bundle = self.archives / saved["archive"]
        with closing(sqlite3.connect(bundle / "progress.sqlite3")) as db:
            db.execute("DELETE FROM fences")
            db.commit()
        with self.assertRaises(ValueError):
            archive.verify_pair(bundle, rehearse=True)

    def test_refuses_wal(self):
        self.paired()
        with closing(sqlite3.connect(self.progress)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        with self.assertRaises(ValueError):
            self.export()
