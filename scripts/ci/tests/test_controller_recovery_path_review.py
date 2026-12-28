import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location(
    "path_review",
    Path(__file__).resolve().parents[2]
    / "quietmesh/controller-recovery-path-review.py",
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class PathReviewTests(unittest.TestCase):
    def test_existing_lock_identity_not_changed(self):
        with tempfile.TemporaryDirectory() as path:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                self.assertEqual(
                    mod.lock_identity(fd, os.geteuid(), "")["state"], "missing"
                )
                lock = Path(path) / "lock"
                lock.touch(mode=0o600)
                before = lock.stat()
                proc = f"1: FLOCK ADVISORY WRITE 100 {os.major(before.st_dev):x}:{os.minor(before.st_dev):x}:{before.st_ino} 0 EOF"
                result = mod.lock_identity(fd, os.geteuid(), proc)
                self.assertEqual(result["observed_holders"], 1)
                self.assertEqual(lock.stat().st_ino, before.st_ino)
                self.assertEqual(lock.read_bytes(), b"")
                run = Path(path) / ("a" * 64)
                run.mkdir(mode=0o700)
                self.assertFalse(mod.runs(fd, os.geteuid())[0]["complete_marker"])
                marker = run / "complete"
                marker.write_bytes(b"complete\n")
                marker.chmod(0o600)
                self.assertTrue(mod.runs(fd, os.geteuid())[0]["complete_marker"])
            finally:
                os.close(fd)

    def test_exact_ref(self):
        result = mod.references(
            "/srv/platform",
            "a" * 40,
            run=lambda *a, **k: SimpleNamespace(
                returncode=0, stdout="a:scripts/run.py\n"
            ),
        )
        self.assertEqual(result, ["a:scripts/run.py"])
        with self.assertRaises(ValueError):
            mod.references("/srv/platform", "main")
