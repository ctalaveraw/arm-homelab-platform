import importlib.util
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "quietmesh/native-observer-activate.py"
spec = importlib.util.spec_from_file_location("activate", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ActivationTests(unittest.TestCase):
    def sample(self, time, ok=True):
        return json.dumps(
            {
                "version": 1,
                "target": "pve",
                "hostname": "node",
                "observed_at": time.isoformat(),
                "sections": {
                    "block": {"ok": ok},
                    "kernel_storage_events": {"ok": True},
                    "hba_links": {"ok": True},
                },
            }
        ).encode()

    def test_parity(self):
        now = datetime.now(UTC)
        prior = self.sample(now - timedelta(seconds=60))
        module.parity(prior, self.sample(now), "node", now)
        for current in (
            self.sample(now, False),
            prior,
            self.sample(now - timedelta(seconds=121)),
        ):
            with self.assertRaises(ValueError):
                module.parity(prior, current, "node", now)
        with self.assertRaises(ValueError):
            module.parity(prior, self.sample(now), "other", now)

    def test_existing_lock_no_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lock"
            path.touch(mode=0o600)
            info = path.stat()
            if os.geteuid() == 0:
                with (
                    module.locked(path, info.st_dev, info.st_ino),
                    self.assertRaises(BlockingIOError),
                    module.locked(path, info.st_dev, info.st_ino),
                ):
                    pass
            with (
                self.assertRaises(ValueError),
                module.locked(path, info.st_dev, info.st_ino + 1),
            ):
                pass
            with (
                self.assertRaises(FileNotFoundError),
                module.locked(path.with_name("missing"), info.st_dev, info.st_ino),
            ):
                pass
            self.assertFalse(path.with_name("missing").exists())
            self.assertEqual(path.stat().st_ino, info.st_ino)

    def test_stage_path(self):
        self.assertEqual(
            module.receipt_path("a" * 40),
            module.ROOT + "/quietmesh-release-" + "a" * 40,
        )
