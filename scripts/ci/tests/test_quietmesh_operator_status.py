import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "operator_status",
    Path(__file__).resolve().parents[2] / "quietmesh/operator-status.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class StatusTests(unittest.TestCase):
    def test_timer_and_oneshot(self):
        def command(*args):
            if args[2].endswith(".timer") or args[2] == module.UNITS[0]:
                return "ActiveState=active\nUnitFileState=enabled"
            return "ActiveState=inactive\nResult=success\nExecMainStatus=0"

        self.assertTrue(all(x["healthy"] for x in module.units(command).values()))

    def test_failed_oneshot(self):
        def command(*args):
            return "ActiveState=failed\nResult=exit-code\nExecMainStatus=1"

        self.assertFalse(any(x["healthy"] for x in module.units(command).values()))

    def test_notification_summary_not_phone_proof(self):
        result = module.notification(
            {
                "state": "managed_pin_matched",
                "managed": True,
                "route": {"provider": "gotify", "generation": 1},
            },
            {
                "feed": "observed",
                "sample_age_seconds": 10,
                "explicit_events": {"pending": 0, "accepted": 6, "exhausted": 0},
                "trusted_source_activation": {"state": "active"},
                "progress_dispatch_readiness": {"state": "active"},
            },
        )
        self.assertEqual(result["accepted"], 6)
        self.assertFalse(result["phone_delivery_verified"])
