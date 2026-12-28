import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "route", Path(__file__).resolve().parents[2] / "quietmesh/operator-route-install.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RouteTests(unittest.TestCase):
    def test_unit_is_private_and_no_root_proxy(self):
        name, target, socket, service = module.unit_text(
            "elitebook-01", Path("/run/user/1000/private/quietmesh-native.sock")
        )
        self.assertEqual(name, "quietmesh-operator-elitebook-01")
        self.assertEqual(target.name, "quietmesh-native.sock")
        self.assertIn(b"SocketMode=0600", socket)
        self.assertIn(b"SocketUser=quietmesh-mcp", socket)
        self.assertIn(b"User=runner", service)
        self.assertIn(b"RestrictAddressFamilies=AF_UNIX", service)
        self.assertNotIn(b"TCP", socket)

    def test_descriptor_exact_scope(self):
        raw = {
            "schema": "quietmesh.native-registration.v1",
            "endpoint_id": "elitebook-01",
            "service": "identity_fingerprint_readonly",
            "profile_sha256": "a" * 64,
            "tools": ["machine_ids"],
            "transport": "owner_forwarded_unix",
        }
        self.assertEqual(
            module.descriptor(json.dumps(raw).encode(), "elitebook-01"), raw
        )
        raw["tools"].append("os.shell")
        with self.assertRaises(ValueError):
            module.descriptor(json.dumps(raw).encode(), "elitebook-01")

    def test_existing_route_not_replaced(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "registry.json"
            module.existing_or_new(p, b"first", os.getuid(), os.getgid(), 0o400)
            module.existing_or_new(p, b"first", os.getuid(), os.getgid(), 0o400)
            with self.assertRaises(ValueError):
                module.existing_or_new(p, b"second", os.getuid(), os.getgid(), 0o400)
            self.assertEqual(p.read_bytes(), b"first")
