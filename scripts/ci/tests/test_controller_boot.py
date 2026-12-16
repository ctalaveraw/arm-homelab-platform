"""Verify the controller boot policy without changing any system units."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SOURCE = (ROOT / "ansible/playbooks/12-controller-boot.yml").read_text()
PREFLIGHT, PLAY = yaml.safe_load(SOURCE)
BLOCKS = PLAY["tasks"]
TASKS = [item for block in BLOCKS for item in block.get("block", [block])]


def actions(module):
    return [task for task in TASKS if "ansible.builtin." + module in task]


class ControllerBootTests(unittest.TestCase):
    def test_default_is_preserve(self):
        self.assertEqual(PREFLIGHT["import_playbook"], "00-preflight.yml")
        self.assertEqual(PLAY["hosts"], "management")
        for key in ("wait_action", "https_action"):
            self.assertIn("default('preserve')", PLAY["vars"][key])

    def test_wait_command_matches_probe(self):
        probe, state = actions("command")
        argv = probe["ansible.builtin.command"]["argv"]
        self.assertEqual(argv, ["{{ wait_tool }}", "--interface={{ wait_link }}:routable",
                                "--ipv4", "--timeout=10"])
        self.assertIn("default(180)", PLAY["vars"]["wait_seconds"])
        install, = actions("copy")
        content = install["ansible.builtin.copy"]["content"]
        self.assertIn("ExecStart=\nExecStart=" + " ".join(argv[:-1]) + " --timeout=", content)
        self.assertLess(TASKS.index(probe), TASKS.index(install))
        self.assertLess(TASKS.index(state), TASKS.index(install))
        self.assertIn("zz-platform-management.conf", PLAY["vars"]["wait_file"])
        self.assertNotIn("--any", SOURCE)

    def test_scoped_rollback(self):
        remove, = [t for t in actions("file") if t["ansible.builtin.file"]["state"] == "absent"]
        self.assertEqual(remove["when"], "wait_action == 'remove'")
        self.assertEqual(remove["ansible.builtin.file"]["path"], "{{ wait_file }}")
        self.assertIn("previous_policy.content | b64decode", SOURCE)
        self.assertEqual(remove["notify"], "Reload systemd")
        self.assertEqual(PLAY["handlers"][0]["ansible.builtin.systemd_service"],
                         {"daemon_reload": True})

    def test_no_public_or_runtime_changes(self):
        disable, = actions("systemd_service")
        self.assertEqual(disable["when"], "https_action == 'disable'")
        self.assertEqual(disable["ansible.builtin.systemd_service"],
                         {"name": "caddy.service", "enabled": False})
        self.assertIn("not private_env.stat.exists", SOURCE)
        self.assertIn("private_status.stdout in ['inactive', 'failed']", SOURCE)
        self.assertNotIn("caddy-public", SOURCE)
