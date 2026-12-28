"""Offline custody and copy tests; no controller access."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
            MODULE.compare({"boot-acceptance.py": b"untrusted"})

    def test_merged_helper_pin_and_actual_comparison(self):
        helper = PATH.with_name("controller-boot-acceptance.py").read_bytes()
        self.assertEqual(MODULE.digest(helper), MODULE.HELPER)
        # Real PR119 validation shape, intentionally synthetic IDs and timestamps.
        timers = (
            "quietmesh-eligible-source.timer",
            "quietmesh-notify-sample.timer",
            "quietmesh-notify-send.timer",
        )
        services = tuple(t.replace(".timer", ".service") for t in timers)
        units = {
            "quietmesh-mcp.service": {
                "ActiveState": "active",
                "UnitFileState": "enabled",
                "Result": "success",
                "NRestarts": "0",
            }
        }
        units.update(
            {
                t: {
                    "ActiveState": "active",
                    "UnitFileState": "enabled",
                    "LastTriggerUSecMonotonic": "100",
                }
                for t in timers
            }
        )
        units.update(
            {
                t: {
                    "ActiveState": "inactive",
                    "Result": "success",
                    "ExecMainStatus": "0",
                    "ExecMainStartTimestampMonotonic": "1",
                    "ExecMainExitTimestampMonotonic": "2",
                }
                for t in services
            }
        )
        before = {
            "schema": "quietmesh.controller-boot-evidence.v1",
            "host": MODULE.HOST,
            "boot_id": "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12,
            "release": "b" * 40,
            "platform": "c" * 40,
            "mount_uuid": "d" * 8 + "-dddd-dddd-dddd-" + "d" * 12,
            "captured_at": 1,
            "units": units,
            "state": {
                "authority_sha256": "e" * 64,
                "configuration_sha256": "f" * 64,
                "generation": 1,
                "terminal_cursor": 1,
                "terminal_fences": 1,
                "accepted": 4,
                "sample_age_seconds": 40,
            },
        }
        after = dict(
            before, boot_id="b" * 8 + "-bbbb-bbbb-bbbb-" + "b" * 12, captured_at=2
        )
        blobs = {
            "boot-acceptance.py": helper,
            "before.json": json.dumps(before).encode(),
            "after.json": json.dumps(after).encode(),
        }
        result = json.loads(MODULE.compare(blobs))
        self.assertEqual(result["state"], "local_boot_continuity_pass")
        self.assertFalse(result["storage_resume_authorized"])
        blobs["after.json"] = blobs["before.json"]
        with self.assertRaises(MODULE.subprocess.CalledProcessError):
            MODULE.compare(blobs)

    def test_physical_ext4_mount_filter(self):
        with patch.object(
            MODULE.subprocess, "check_output", return_value="wrong mount"
        ) as probe:
            with self.assertRaises(ValueError):
                MODULE.admit(1, "fixture")
            self.assertIn("-t", probe.call_args.args[0])
            self.assertIn("ext4", probe.call_args.args[0])
