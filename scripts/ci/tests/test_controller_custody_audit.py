import importlib.util
import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "quietmesh/controller-custody-audit.py"
spec = importlib.util.spec_from_file_location("custody_audit", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CustodyTests(unittest.TestCase):
    def test_boot_manifest_and_drift(self):
        base = module.base
        blobs = {name: name.encode() for name in (*base.FILES, "comparison.json")}
        pins = {name: base.digest(raw) for name, raw in blobs.items()}
        manifest = {
            "schema": "quietmesh.controller-evidence-copy.v1",
            "helper_sha256": pins["boot-acceptance.py"],
            "source_retained": True,
            "independent_backup": False,
            "cleanup_authorized": False,
            "files": pins,
        }

        def read(_fd, name, _uid):
            return (
                json.dumps(manifest).encode() if name == "COPIED.json" else blobs[name]
            )

        with (
            patch.object(base, "HELPER", pins["boot-acceptance.py"]),
            patch.object(base, "directory", side_effect=lambda *_: nullcontext(1)),
            patch.object(base, "admit"),
            patch.object(base, "mount_id", return_value="1"),
            patch.object(base, "read", side_effect=read),
        ):
            result = module.boot_audit("boot.123", "uuid", 1000)
            self.assertEqual(result["files"], 4)
            blobs["before.json"] = b"drift"
            with self.assertRaises(ValueError):
                module.boot_audit("boot.123", "uuid", 1000)

    def test_receipt_missing_copy_fails(self):
        with (
            patch.object(module.receipt, "copy") as review,
            patch.object(module.base, "directory", return_value=nullcontext(1)),
            patch.object(module.base, "admit"),
            patch.object(module.base, "read", side_effect=FileNotFoundError),
        ):
            with self.assertRaises(FileNotFoundError):
                module.receipt_audit("receipt", "pin", "uuid", 1000)
            review.assert_called_once_with("receipt", "uuid", "pin", review=True)
