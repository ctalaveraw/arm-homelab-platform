import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "quietmesh"))
import notification_mcp_view as view

NOW = 1798448000
EVENT = "12345678-1234-1234-1234-123456789abc"
SECRET = "never-export-this-credential-or-payload"


def unit(_name):
    return {"timer": "active", "result": "success"}


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / "state"
        (self.base / "sender").mkdir(parents=True)
        (self.base / "feed").mkdir()
        self.db = self.base / "sender/events-v2.sqlite3"
        with sqlite3.connect(self.db) as db:
            db.execute(
                "CREATE TABLE events (id TEXT, event TEXT, profile TEXT, status TEXT, "
                "attempts INTEGER, created_at REAL, accepted_at REAL, next_at REAL)"
            )
            db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                (EVENT, SECRET, SECRET, "accepted", 1, NOW - 60, NOW - 30, NOW - 60),
            )
            db.execute(
                "CREATE TABLE notification_sources (source TEXT,current_cursor INTEGER,stream TEXT)"
            )
            db.execute(
                "INSERT INTO notification_sources VALUES (?,?,?)",
                ("quietmesh.recovery-terminal", 1, SECRET),
            )
        self.db.chmod(0o600)
        (self.base / "feed/status.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "state": "observed",
                    "sampled_at": NOW - 20,
                    "private": SECRET,
                }
            )
        )
        (self.base / "sender/state.json").write_text(
            json.dumps(
                {"last": {"private": SECRET}, "pending": None, "last_sent_at": NOW - 30}
            )
        )
        self.dest = self.root / "view"
        self.dest.mkdir(mode=0o750)

    def test_full_projection_no_private_state_change(self):
        before = {
            path: path.read_bytes() for path in self.base.rglob("*") if path.is_file()
        }
        result = view.capture(self.base, NOW, unit)
        view.publish(result, self.dest / "snapshot.json")
        raw = (self.dest / "snapshot.json").read_bytes()
        self.assertNotIn(SECRET.encode(), raw)
        self.assertEqual(result["ledger"]["rows"][0]["event_id"], EVENT)
        self.assertEqual(result["ledger"]["terminal_cursor"], 1)
        self.assertEqual(result["sample"]["sampled_at"], NOW - 20)
        self.assertEqual(result["route"]["state"], "not_initialized")
        self.assertEqual(result["archives"]["paired"]["state"], "not_initialized")
        self.assertEqual((self.dest / "snapshot.json").stat().st_mode & 0o777, 0o640)
        self.assertEqual(
            before,
            {
                path: path.read_bytes()
                for path in self.base.rglob("*")
                if path.is_file()
            },
        )

    def test_absent_ledger_never_initialized(self):
        self.db.unlink()
        result = view.capture(self.base, NOW, unit)
        self.assertEqual(result["ledger"]["state"], "not_initialized")
        self.assertFalse(self.db.exists())

    def test_symlink_ledger_held(self):
        other = self.root / "other.sqlite3"
        self.db.rename(other)
        self.db.symlink_to(other)
        self.assertEqual(view.capture(self.base, NOW, unit)["ledger"]["state"], "hold")

    def test_locked_database_holds_without_waiting_for_sender(self):
        with sqlite3.connect(self.db) as db:
            db.execute("BEGIN EXCLUSIVE")
            result = view.capture(self.base, NOW, unit)
            self.assertEqual(result["ledger"]["state"], "hold")

    def test_untrusted_destination_refused(self):
        other = self.root / "other"
        other.mkdir(mode=0o750)
        self.dest.rmdir()
        self.dest.symlink_to(other)
        with self.assertRaises(ValueError):
            view.publish(
                view.capture(self.base, NOW, unit), self.dest / "snapshot.json"
            )
        self.assertFalse((other / "snapshot.json").exists())

    def test_wiring_no_private_gateway_access_or_sender_actions(self):
        repo = Path(__file__).resolve().parents[3]
        service = (
            repo / "ansible/templates/quietmesh-notify-view.service.j2"
        ).read_text()
        self.assertIn("User=quietmesh-notify", service)
        self.assertIn("Group=quietmesh-mcp", service)
        self.assertIn("PrivateNetwork=yes", service)
        self.assertIn("ProtectSystem=strict", service)
        self.assertIn(
            "ReadOnlyPaths=/srv/storage/state/services/quietmesh-notify", service
        )
        self.assertNotIn("LoadCredential=", service)
        self.assertNotIn("ExecStartPost=", service)
        self.assertNotIn("ReadWritePaths=/srv/", service)


if __name__ == "__main__":
    unittest.main()
