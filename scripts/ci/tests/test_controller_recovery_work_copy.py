import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

path = (
    Path(__file__).resolve().parents[2] / "quietmesh/controller-recovery-work-copy.py"
)
spec = importlib.util.spec_from_file_location("work_copy", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class WorkCopyTests(unittest.TestCase):
    def test_snapshot_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in {
                "complete": b"complete\n",
                "approval.json": b"{}",
                "events.jsonl": b"{}\n",
                "runner.py": b"# historical detached runner; bytes only\n",
            }.items():
                file = Path(tmp) / name
                file.write_bytes(content)
                file.chmod(0o600)
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                blobs = module.snapshot(fd, os.getuid())
                row = module.receipt("a" * 64, blobs, (1, 2))
                self.assertFalse(row["migration_authorized"])
                self.assertIn("runner.py", row["files"])
                self.assertEqual(len(row["manifest_sha256"]), 64)
                (Path(tmp) / "unreviewed").symlink_to("complete")
                with self.assertRaises(ValueError):
                    module.snapshot(fd, os.getuid())
                (Path(tmp) / "unreviewed").unlink()
                (Path(tmp) / "complete").unlink()
                (Path(tmp) / "complete").symlink_to("approval.json")
                with self.assertRaises(OSError):
                    module.snapshot(fd, os.getuid())
            finally:
                os.close(fd)
