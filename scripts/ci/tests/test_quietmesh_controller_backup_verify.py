import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "backup_verify",
    Path(__file__).resolve().parents[2] / "quietmesh/controller-backup-verify.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BackupTests(unittest.TestCase):
    def test_same_filesystem_not_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a"
            b = Path(tmp) / "b"
            a.mkdir()
            b.mkdir()
            raw = json.dumps(
                {
                    "schema": "quietmesh.recovery-work-copy.v1",
                    "state": "copy_verified",
                    "files": {"complete": hashlib.sha256(b"done").hexdigest()},
                    "bytes": 4,
                }
            ).encode()
            with self.assertRaisesRegex(ValueError, "same_filesystem"):
                module.verify(a, b, raw, hashlib.sha256(raw).hexdigest())

    def test_bad_receipt_pin_rejected_before_io(self):
        with self.assertRaisesRegex(ValueError, "manifest_pin"):
            module.verify("/does-not-exist", "/also-missing", b"{}", "a" * 64)
