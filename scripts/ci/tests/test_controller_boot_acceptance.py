"""Offline evidence comparator fixtures; never invoke controller commands."""
import copy
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "controller-boot-acceptance.py"
if not SCRIPT.exists():
    SCRIPT = HERE.parents[1] / "quietmesh" / "controller-boot-acceptance.py"
spec = importlib.util.spec_from_file_location("boot_evidence", SCRIPT)
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)


def fixture():
    units = {u: {"ActiveState": "active", "UnitFileState": "enabled",
                 "LastTriggerUSecMonotonic": "1"} for u in (boot.GATEWAY, *boot.TIMERS)}
    units[boot.GATEWAY].update(Result="success", NRestarts="0")
    for unit in boot.SERVICES:
        units[unit] = {"ActiveState": "inactive", "Result": "success",
                       "ExecMainStatus": "0", "ExecMainStartTimestampMonotonic": "1",
                       "ExecMainExitTimestampMonotonic": "2"}
    return {"schema": boot.SCHEMA, "host": boot.HOST, "boot_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12,
            "mount_uuid": "1" * 8 + "-1111-1111-1111-" + "1" * 12,
            "release": "a" * 40, "platform": "b" * 40, "captured_at": 10,
            "units": units, "state": {"authority_sha256": "c" * 64,
                                       "configuration_sha256": "d" * 64,
                                       "generation": 1, "terminal_cursor": 3,
                                       "terminal_fences": 2, "accepted": 4,
                                       "sample_age_seconds": 5}}


class BootAcceptance(unittest.TestCase):
    def setUp(self):
        self.before = fixture()
        self.after = copy.deepcopy(self.before)
        self.after["boot_id"] = "2" * 8 + "-2222-2222-2222-" + "2" * 12
        self.after["captured_at"] += 10

    def test_forward(self):
        self.after["state"]["accepted"] += 1
        r = boot.compare(self.before, self.after)
        self.assertEqual(r["state"], "local_boot_continuity_pass")
        self.assertFalse(r["storage_resume_authorized"])
        self.assertFalse(r["external_connector_verified"])

    def test_same_boot(self):
        self.after["boot_id"] = self.before["boot_id"]
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_identity_drift(self):
        for key in ("release", "platform", "mount_uuid"):
            with self.subTest(key=key):
                post = copy.deepcopy(self.after)
                post[key] = self.before["boot_id"] if key == "mount_uuid" else "e" * 40
                with self.assertRaises(ValueError):
                    boot.compare(self.before, post)

    def test_route_drift(self):
        for key in ("authority_sha256", "configuration_sha256", "generation"):
            with self.subTest(key=key):
                post = copy.deepcopy(self.after)
                post["state"][key] = 2 if key == "generation" else "e" * 64
                with self.assertRaises(ValueError):
                    boot.compare(self.before, post)

    def test_counter_regressions(self):
        for key in ("terminal_cursor", "terminal_fences", "accepted"):
            with self.subTest(key=key):
                post = copy.deepcopy(self.after)
                post["state"][key] -= 1
                with self.assertRaises(ValueError):
                    boot.compare(self.before, post)

    def test_sample_stale(self):
        self.after["state"]["sample_age_seconds"] = 301
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_inactive_timer(self):
        self.after["units"][boot.TIMERS[0]]["ActiveState"] = "inactive"
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_timer_not_triggered(self):
        self.after["units"][boot.TIMERS[0]]["LastTriggerUSecMonotonic"] = "0"
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_typed_timer_timestamp(self):
        with patch.object(boot, "command", side_effect=[
            "ActiveState=active\nUnitFileState=enabled\n",
            'o "/org/freedesktop/systemd1/unit/quietmesh_2dnotify_2dsample_2etimer"',
            "t 679664557867",
        ]) as call:
            result = boot.properties(boot.TIMERS[1])
            self.assertEqual(result["LastTriggerUSecMonotonic"], "679664557867")
            self.assertEqual(call.call_args.args[-1], "LastTriggerUSecMonotonic")

    def test_malformed_timer_timestamp(self):
        for raw in ("s 679664557867", "t -1", "t 18446744073709551616",
                    "t 1w 20h 47min 44.557867s"):
            with self.subTest(raw=raw), patch.object(boot, "command", side_effect=[
                'o "/org/freedesktop/systemd1/unit/quietmesh_2dnotify_2dsample_2etimer"', raw,
            ]), self.assertRaises(ValueError):
                boot.timer_trigger(boot.TIMERS[1])

    def test_inflight_oneshot(self):
        self.after["units"][boot.SERVICES[0]]["ExecMainExitTimestampMonotonic"] = "0"
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_failed_oneshot(self):
        self.after["units"][boot.SERVICES[0]]["Result"] = "exit-code"
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_oneshot_not_run(self):
        self.after["units"][boot.SERVICES[0]]["ExecMainStartTimestampMonotonic"] = "0"
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)

    def test_legacy_route_rejected(self):
        with self.assertRaises(ValueError):
            boot.project({"state": "legacy_gotify", "managed": False}, {})

    def test_wrong_order(self):
        self.after["captured_at"] = 9
        with self.assertRaises(ValueError):
            boot.compare(self.before, self.after)


if __name__ == "__main__":
    unittest.main()
