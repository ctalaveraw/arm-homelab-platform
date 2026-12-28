import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "quietmesh/controller-evidence-role.py"
spec = importlib.util.spec_from_file_location("role", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ControllerRoleTests(unittest.TestCase):
    def test_private_role_does_not_repair_existing_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                module.custody(fd, os.geteuid(), private=True)
                path.chmod(0o755)
                with self.assertRaises(ValueError):
                    module.custody(fd, os.geteuid(), private=True)
                self.assertEqual(path.stat().st_mode & 0o777, 0o755)
            finally:
                os.close(fd)

    def test_failed_identity(self):
        with self.assertRaises(ValueError):
            module.prepare("not-a-uuid", False)
