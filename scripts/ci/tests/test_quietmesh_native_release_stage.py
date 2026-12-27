"""Placement staging contract fixtures only; no root filesystem writes."""

import hashlib
import importlib.util
import json
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "quietmesh" / "native-release-stage.py"
SPEC = importlib.util.spec_from_file_location("native_stage", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class NativeStageTests(unittest.TestCase):
    def test_manifest(self):
        good = {
            "revision": "a" * 40,
            "files": {"host_observe.py": "b" * 64, "upgrade-host-observer": "c" * 64},
        }
        raw = json.dumps(good).encode()
        pin = hashlib.sha256(raw).hexdigest()
        self.assertEqual(MODULE.manifest(raw, pin), good)
        with self.assertRaises(ValueError):
            MODULE.manifest(raw, "0" * 64)
        good["files"]["../../etc/passwd"] = "a" * 64
        raw = json.dumps(good).encode()
        with self.assertRaises(ValueError):
            MODULE.manifest(raw, hashlib.sha256(raw).hexdigest())

    def test_no_unreviewed_path(self):
        for path in ("/", "/srv/../root", "/srv//recovery", "relative"):
            with self.assertRaises(ValueError), MODULE.directory(path):
                pass
