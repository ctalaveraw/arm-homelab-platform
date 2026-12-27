"""Keep the independent receipt producer's installed dependencies explicit."""

import unittest
from pathlib import Path

import yaml

TASKS = Path(__file__).resolve().parents[3] / "ansible/tasks/quietmesh-terminal.yml"


class TerminalBundleTests(unittest.TestCase):
    def setUp(self):
        self.tasks = yaml.safe_load(TASKS.read_text())
        self.by_name = {task["name"]: task for task in self.tasks}

    def test_standalone_dependencies(self):
        install = self.by_name["Install receipt producer from sealed MCP release"]
        self.assertTrue(
            {
                "gateway/receipt_ledger.py",
                "gateway/terminal_snapshot.py",
                "ops/receipt_ledger.py",
                "ops/controller_receipt.py",
                "ops/terminal_publish.py",
                "ops/host_observe.py",
                "config/recovery-compare02.json",
            }.issubset(install["loop"])
        )
        historical = self.by_name[
            "Install historical terminal module when supplied by release"
        ]
        absent = self.by_name[
            "Remove historical terminal module absent from sealed release"
        ]
        self.assertEqual(
            historical["ansible.builtin.copy"]["dest"],
            absent["ansible.builtin.file"]["path"],
        )
        self.assertEqual(
            historical["when"], "quietmesh_historical_module.stat.exists"
        )
        self.assertEqual(
            absent["when"], "not quietmesh_historical_module.stat.exists"
        )

    def test_import_probe_precedes_publication(self):
        probe = self.by_name["Verify installed receipt producer imports"]
        publish = self.by_name["Validate producer and publish current bounded snapshot"]
        self.assertLess(self.tasks.index(probe), self.tasks.index(publish))
        self.assertEqual(probe["become_user"], "runner")
        self.assertEqual(
            probe["ansible.builtin.command"]["argv"],
            ["/usr/local/sbin/quietmesh-terminal-receipts", "--help"],
        )
        self.assertIs(probe["changed_when"], False)
        self.assertTrue(
            publish["changed_when"].startswith(
                "quietmesh_terminal_snapshot.rc == 0 and"
            )
        )
