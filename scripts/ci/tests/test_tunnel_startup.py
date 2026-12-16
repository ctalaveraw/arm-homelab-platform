"""Simulate controller startup without a tunnel or live DNS."""

import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
PROFILE = ROOT / "compose/caddy-public"
SPEC = importlib.util.spec_from_file_location("startup", PROFILE / "tunnel_startup.py")
startup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(startup)


class TunnelTests(unittest.TestCase):
    def test_dns_fallback_with_route(self):
        results = [subprocess.TimeoutExpired("getent", 5), "192.0.2.1 STREAM",
                   '[{"dev":"eth0","prefsrc":"192.0.2.2"}]']
        with patch.object(startup, "output", side_effect=results) as command:
            self.assertTrue(startup.ready(float("inf")))
            self.assertEqual(command.call_count, 3)

    def test_reject_missing_or_loopback_route(self):
        for route in ("[]", "invalid", '[{"dev":"lo","prefsrc":"127.0.0.1"}]'):
            with patch.object(startup, "output", side_effect=["192.0.2.1", route] * 2):
                self.assertFalse(startup.ready(float("inf")))

    def test_delayed_lease(self):
        with patch.object(startup, "ready", side_effect=[False, True]), \
                patch.object(startup.time, "sleep") as sleep:
            startup.wait()
            sleep.assert_called_once_with(2)

    def test_deadline(self):
        with patch.object(startup.time, "monotonic", side_effect=[0, 180]), \
                self.assertRaisesRegex(SystemExit, "timeout"):
            startup.wait()

    def test_diagnostics_only_print_fixed_categories(self):
        with patch.dict(startup.os.environ, SERVICE_RESULT="exit-code"), \
                patch.object(startup, "output", return_value="CANARY no such host"), \
                patch("builtins.print") as emit:
            startup.diagnose()
            emit.assert_called_once_with("Tunnel log hints:", "dns")

    def test_clean_stop(self):
        with patch.dict(startup.os.environ, SERVICE_RESULT="success"), \
                patch.object(startup, "output") as command:
            startup.diagnose()
            command.assert_not_called()

    def test_log_timeout(self):
        with patch.dict(startup.os.environ, SERVICE_RESULT="exit-code"), \
                patch.object(startup, "output", side_effect=subprocess.TimeoutExpired("logs", 6)), \
                patch("builtins.print") as emit:
            startup.diagnose()
            emit.assert_called_once_with("Tunnel log summary unavailable")

    def test_unit_order_and_installation(self):
        unit = (PROFILE / "caddy-public.service").read_text()
        sequence = ["-check-storage", "-startup wait", "ExecStart=", "-startup diagnose",
                    "ExecStopPost=-/usr/local/sbin/zulip-compose down"]
        offsets = [unit.index(item) for item in sequence]
        self.assertEqual(sorted(offsets), offsets)
        play = yaml.safe_load((ROOT / "ansible/playbooks/caddy-public.yml").read_text())[-1]
        copies = [task["ansible.builtin.copy"]["dest"] for task in play["tasks"]
                  if "ansible.builtin.copy" in task]
        self.assertLess(copies.index("/usr/local/sbin/caddy-public-startup"),
                        copies.index("/etc/systemd/system/caddy-public.service"))
