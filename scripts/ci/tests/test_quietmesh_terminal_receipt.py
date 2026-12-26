"""The controller publishes terminal metadata only after its worker unlocks."""

import fcntl
import hashlib
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "recovery-wave.py"
SPEC = importlib.util.spec_from_file_location("terminal_wave", SCRIPT)
wave = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wave)


class TerminalWorkerTests(unittest.TestCase):
    def fixture(self, base):
        work = "a" * 64
        plan = json.dumps({"queue": [{"work_id": work, "candidates": []}]}).encode()
        approval = {
            "work_ids": [work],
            "plan_sha": hashlib.sha256(plan).hexdigest(),
            "expires": int(time.time()) + 3600,
            "release": "b" * 40,
        }
        path = base / wave.fingerprint(approval)
        path.mkdir()
        (path / "plan.json").write_bytes(plan)
        (path / "approval.json").write_text(json.dumps(approval))
        return path

    def test_publish_after_unlock_and_hold_does_not_rerun(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            path = self.fixture(base)
            source = b"fixture source"

            def remote(_path, _role, command, _raw=None):
                if "source-export" in command:
                    return source
                if "source-stage" in command:
                    return hashlib.sha256(source).hexdigest().encode()
                return b""

            def execute(args, **_kwargs):
                if args[0] == "/usr/local/sbin/quietmesh-terminal-receipts":
                    with (base / "lock").open("r") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertTrue((path / "complete").exists())
                    self.assertTrue((path / "terminal-postconditions.json").exists())
                    return SimpleNamespace(returncode=1)
                return SimpleNamespace(returncode=0)

            with (
                patch.object(wave, "BASE", base),
                patch.object(wave, "remote", side_effect=remote),
                patch.object(wave, "job", return_value={
                    "fits_at_observation": True, "bound_bytes": 1
                }),
                patch.object(wave, "ssh_base", return_value=["ssh"]),
                patch.object(wave.subprocess, "run", side_effect=execute) as run,
            ):
                wave.worker(path)
            marker = json.loads((path / "terminal-postconditions.json").read_text())
            self.assertEqual(marker["run_id"], path.name)
            self.assertTrue(marker["reader_cleanup"])
            self.assertEqual(marker["events_sha256"], hashlib.sha256(
                (path / "events.jsonl").read_bytes()
            ).hexdigest())
            self.assertEqual(run.call_count, 3)

    def test_cleanup_failure_has_no_terminal_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            path = self.fixture(base)

            def remote(_path, _role, command, _raw=None):
                if "reader-clean" in command:
                    raise RuntimeError("fixture cleanup failure")
                if "source-export" in command:
                    return b"source"
                if "source-stage" in command:
                    return hashlib.sha256(b"source").hexdigest().encode()
                return b""

            with (
                patch.object(wave, "BASE", base),
                patch.object(wave, "remote", side_effect=remote),
                patch.object(wave, "job", return_value={
                    "fits_at_observation": True, "bound_bytes": 1
                }),
                patch.object(wave, "ssh_base", return_value=["ssh"]),
                patch.object(wave.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
                self.assertRaises(RuntimeError),
            ):
                wave.worker(path)
            self.assertFalse((path / "complete").exists())
            self.assertFalse((path / "terminal-postconditions.json").exists())
