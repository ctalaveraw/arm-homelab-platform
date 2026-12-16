"""Exercise controller startup without Docker or real delays."""

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
RUNNER = ROOT / "compose/forgejo-runner"
SPEC = importlib.util.spec_from_file_location("startup", RUNNER / "startup.py")
startup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(startup)


class RunnerStartup(unittest.TestCase):
    def test_private_and_public_listeners(self):
        for status in (200, 401, 403):
            with patch.object(startup, "listener_status", return_value=status):
                startup.wait_for_listener()

    def test_slow_server(self):
        with patch.object(startup, "time") as clock, patch.object(
            startup, "listener_status", side_effect=[ConnectionRefusedError(), 503, 403]
        ):
            clock.monotonic.return_value = 0
            startup.wait_for_listener()
            self.assertEqual(clock.sleep.call_count, 2)

    def test_timeout(self):
        with patch.object(startup, "time") as clock, patch.object(
            startup, "listener_status", return_value=503
        ):
            clock.monotonic.side_effect = [0, 0, 121]
            with self.assertRaisesRegex(SystemExit, "timeout"):
                startup.wait_for_listener()

    def test_early_exit(self):
        with patch.object(startup, "time"), patch.object(
            startup, "inspect", side_effect=["running", "exited"]
        ):
            with self.assertRaisesRegex(SystemExit, "exited"):
                startup.verify_runner()

    def test_stable(self):
        with patch.object(startup, "time"), patch.object(
            startup, "inspect", return_value="running"
        ) as inspect:
            startup.verify_runner()
            self.assertEqual(inspect.call_count, 11)

    def test_unit_order(self):
        unit = (RUNNER / "forgejo-runner.service").read_text()
        steps = ["check-storage", "startup wait", "up -d", "startup verify"]
        offsets = [unit.index(step) for step in steps]
        self.assertEqual(offsets, sorted(offsets))
