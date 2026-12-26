"""Controller status is a read-only projection, not an execution gate."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "recovery-wave.py"
if not SCRIPT.exists():
    SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "recovery-wave.py"
SPEC = importlib.util.spec_from_file_location("recovery_wave_status", SCRIPT)
wave = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wave)


class RecoveryStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        ids = [f"{i:064x}" for i in range(17)]
        approval = {"profile": wave.PROFILE, "work_ids": ids}
        self.path = Path(self.temp.name) / wave.fingerprint(approval)
        self.path.mkdir(mode=0o700)
        self.put("approval.json", json.dumps(approval).encode())
        self.events = [{"state": "historical_byte_match" if i < 4 else "admission_preview",
                        "work_id": work} for i, work in enumerate(ids)]
        self.events.append({"state": "complete", "release_authorized": False})

    def put(self, name, raw):
        p = self.path / name
        p.write_bytes(raw)
        os.chmod(p, 0o600)

    def journal(self, partial=False):
        raw = b"".join(json.dumps(e).encode() + b"\n" for e in self.events)
        self.put("events.jsonl", raw + (b"{" if partial else b""))

    def test_complete_requires_marker_and_all_dispositions(self):
        self.journal()
        self.assertEqual(wave.status_summary(self.path, "inactive")["state"], "hold_or_unconfirmed")
        self.put("complete", b"complete\n")
        status = wave.status_summary(self.path, "inactive")
        self.assertEqual(status["state"], "complete")
        self.assertEqual(status["historical_byte_matches"], 4)
        self.assertEqual(status["admission_previews"], 13)
        self.assertFalse(status["release_authorized"])
        self.assertNotEqual(wave.status_summary(self.path, "active")["state"], "complete")

    def test_partial_cleanup_hold_and_missing_disposition(self):
        self.put("complete", b"complete\n")
        self.journal(partial=True)
        self.assertFalse(wave.status_summary(self.path, "inactive")["controller_recorded_cleanup"])
        self.events.pop(0)
        self.journal()
        self.assertNotEqual(wave.status_summary(self.path, "inactive")["state"], "complete")
        self.events.append({"state": "credential_cleanup_hold"})
        self.journal()
        self.assertEqual(wave.status_summary(self.path, "inactive")["state"], "cleanup_hold")


if __name__ == "__main__":
    unittest.main()
