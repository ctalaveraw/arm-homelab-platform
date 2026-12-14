"""Simulate late DHCP without changing any host addresses."""

import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "bind_check", ROOT / "ansible/files/wait_for_bind.py"
)
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


def rendered(*hosts):
    ports = [{"host_ip": ip} for ip in hosts]
    return {"services": {"server": {"ports": ports}, "other": {"ports": []}}}


class BindTests(unittest.TestCase):
    def test_ready_immediately(self):
        links = [{"addr_info": [{"local": "192.0.2.5"}]}]
        with patch.object(guard, "read_json", side_effect=[rendered("192.0.2.5"), links]), \
                patch.object(guard.time, "sleep") as sleep:
            guard.main("server", ".env")
            sleep.assert_not_called()

    def test_late_dhcp_and_separate_ssh(self):
        required = guard.targets(rendered("192.0.2.1", "192.0.2.2"), "server")
        self.assertEqual(required, {"192.0.2.1", "192.0.2.2"})
        samples = [{"192.0.2.99"}, {"192.0.2.1"}, required]
        with patch.object(guard, "local_addresses", side_effect=samples), \
                patch.object(guard.time, "sleep") as sleep:
            guard.wait_for(required)
            self.assertEqual(sleep.call_count, 2)

    def test_timeout(self):
        with patch.object(guard, "local_addresses", return_value=set()), \
                patch.object(guard.time, "monotonic", side_effect=[0, 180]), \
                self.assertRaisesRegex(SystemExit, "timeout"):
            guard.wait_for({"192.0.2.1"})

    def test_invalid_or_unscoped(self):
        for config in [rendered(), rendered("0.0.0.0"), rendered("invalid"), {},
                       {"services": {"server": {"ports": [{}]}}}]:
            with patch.object(guard, "read_json", return_value=config), \
                    self.assertRaisesRegex(SystemExit, "Compose"):
                guard.main("server", ".env")

    def test_no_secret_in_failure(self):
        error = subprocess.CalledProcessError(1, ["compose"], stderr="CANARY")
        with patch.object(guard, "read_json", side_effect=error), \
                self.assertRaises(SystemExit) as caught:
            guard.main("server", ".env")
        self.assertNotIn("CANARY", str(caught.exception))

    def test_wiring(self):
        names = {"forgejo", "gotify", "uptime-kuma", "apt-cacher-ng", "caddy", "grafana"}
        checked = set()
        for path in (ROOT / "compose").glob("*/*.service"):
            unit = path.read_text()
            if "platform-wait-for-bind" not in unit:
                continue
            checked.add(path.stem)
            args = "grafana /dev/null" if path.stem == "grafana" else "server .env"
            self.assertIn("platform-wait-for-bind " + args, unit)
            self.assertLess(unit.index("-check-storage"), unit.index("platform-wait-for-bind"))
            self.assertLess(unit.index("platform-wait-for-bind"), unit.index("ExecStart="))
            play = next((ROOT / "ansible/playbooks").glob("*-" + path.stem + ".yml"))
            self.assertLess(play.read_text().index("install-bind-check.yml"),
                            play.read_text().index("/etc/systemd/system/"))
        self.assertEqual(checked, names)
