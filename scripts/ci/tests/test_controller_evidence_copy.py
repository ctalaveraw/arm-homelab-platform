"""Offline custody and copy tests; no controller access."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "quietmesh/controller-evidence-copy.py"
SPEC = importlib.util.spec_from_file_location("evidence_copy", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class CopyTests(unittest.TestCase):
    def test_exclusive_write_and_link_denial(self):
        with tempfile.TemporaryDirectory() as tmp:
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                MODULE.write(fd, "before.json", b"receipt")
                self.assertEqual(
                    MODULE.read(fd, "before.json", os.geteuid()), b"receipt"
                )
                with self.assertRaises(FileExistsError):
                    MODULE.write(fd, "before.json", b"overwrite")
                os.link(Path(tmp) / "before.json", Path(tmp) / "alias")
                with self.assertRaises(ValueError):
                    MODULE.read(fd, "before.json", os.geteuid())
                (Path(tmp) / "link").symlink_to("before.json")
                with self.assertRaises(OSError):
                    MODULE.read(fd, "link", os.geteuid())
            finally:
                os.close(fd)

    def test_wrong_helper_pin(self):
        with self.assertRaises(ValueError):
            MODULE.compare(Path("/nonexistent"), {"boot-acceptance.py": b"untrusted"})
