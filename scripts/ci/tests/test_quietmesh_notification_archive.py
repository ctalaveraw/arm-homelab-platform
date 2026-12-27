"""Isolated ledger archive durability, replay and tamper tests."""
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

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
