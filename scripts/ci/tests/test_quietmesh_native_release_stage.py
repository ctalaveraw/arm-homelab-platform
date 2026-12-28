"""Placement staging contract fixtures only; no root filesystem writes."""

import hashlib
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_full_stage_recheck(self):
        payload = {name: name.encode() for name in MODULE.FILES}
        raw = json.dumps(
            {
                "revision": "a" * 40,
                "files": {
                    name: hashlib.sha256(data).hexdigest()
                    for name, data in payload.items()
                },
            }
        ).encode()
        pin = hashlib.sha256(raw).hexdigest()
        files = {**payload, "manifest.json": raw, "STAGED": (pin + "\n").encode()}
        with (
            patch.object(MODULE, "read_file", side_effect=lambda fd, name: files[name]),
            patch.object(MODULE.os, "listdir", side_effect=lambda fd: list(files)),
        ):
            self.assertEqual(MODULE.verify_contents(1, pin, "a" * 40), len(payload))
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "b" * 40)
            files["STAGED"] = b"wrong"
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "a" * 40)
            files["STAGED"] = (pin + "\n").encode()
            files["host_observe.py"] = b"changed"
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "a" * 40)
            files["host_observe.py"] = payload["host_observe.py"]
            files["unexpected"] = b"unexpected"
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "a" * 40)
