import hashlib
import importlib.util
import json
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "registration_copy",
    Path(__file__).resolve().parents[2] / "quietmesh/controller-registration-copy.py",
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class RegistrationTests(unittest.TestCase):
    def test_descriptor_exact(self):
        doc = {
            "schema": "quietmesh.native-registration.v1",
            "endpoint_id": "elitebook-01",
            "service": "identity_fingerprint_readonly",
            "profile_sha256": "a" * 64,
            "tools": ["machine_ids"],
            "transport": "owner_forwarded_unix",
        }
        raw = json.dumps(doc).encode()
        pin = hashlib.sha256(raw).hexdigest()
        self.assertEqual(mod.descriptor(raw, pin), "elitebook-01-" + pin + ".json")
        with self.assertRaises(ValueError):
            mod.descriptor(raw, "b" * 64)
        doc["socket"] = "/run/user/1000/socket"
        raw = json.dumps(doc).encode()
        with self.assertRaises(ValueError):
            mod.descriptor(raw, hashlib.sha256(raw).hexdigest())
