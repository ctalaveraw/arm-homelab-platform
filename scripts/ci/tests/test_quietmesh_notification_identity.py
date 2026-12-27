"""Verify operator/deployment identity parity without running host commands."""

import re
import subprocess
import unittest
from pathlib import Path

import yaml
from test_quietmesh_notify import notify

ROOT = Path(__file__).resolve().parents[3]


class NotificationIdentityTests(unittest.TestCase):
    def setUp(self):
        self.helper = (ROOT / "scripts/quietmesh/notify-accept.sh").read_text()
        unit = (ROOT / "ansible/templates/quietmesh-notify-sample.service.j2").read_text()
        fields = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
        self.expected = [
            "-u", fields["User"], "-g", fields["Group"], "-G", fields["SupplementaryGroups"], "--",
        ]
        playbook = yaml.safe_load((ROOT / "ansible/playbooks/quietmesh-notify.yml").read_text())
        self.tasks = playbook[0]["tasks"]

    def test_loaded_settings_parser(self):
        prefix = ("{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -IB "
                  "/usr/local/libexec/quietmesh-recovery-notify.py send ")
        self.assertEqual(notify.parse_sender_settings(prefix + "verbose quiet 30 25 ; }"),
                         ("verbose", "quiet", 30, 25))
        self.assertEqual(notify.parse_sender_settings(prefix + "concise normal 15 ; }"),
                         ("concise", "normal", 15, 0))
        for args in ("bad normal 15 10", "concise normal 5 10", "concise normal 15 11",
                     "concise normal 15 10 secret", "concise normal 15 10 ; argv[]=bad"):
            with self.subTest(args=args), self.assertRaises(ValueError):
                notify.parse_sender_settings(prefix + args + " ; }")

    def test_manual_sampler_matches_systemd_credentials(self):
        match = re.search(r"^run_as_sampler\(\) \{\n.*?^\}", self.helper, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(match)
        # Substitute a recorder, never invoke real runuser or the controller launcher.
        definition = match.group().replace("/usr/sbin/runuser", "record_args")
        result = subprocess.run(
            ["bash", "-c", 'record_args() { printf "%s\\n" "$@"; }\n'
             + definition + '\nrun_as_sampler /usr/local/libexec/quietmesh-notify-sample --init-shadow'],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(result.stdout.splitlines(), [
            *self.expected, "/usr/local/libexec/quietmesh-notify-sample", "--init-shadow",
        ])

    def test_deployment_probe_matches_service_credentials(self):
        task = next(task for task in self.tasks if task["name"] == "Verify sampler state access with exact service groups")
        argv = task["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[:8], ["/usr/sbin/runuser", *self.expected])
        self.assertIn({"flag": "-x", "path": "{{ notify_root }}"}, task["loop"])
        self.assertIn({"flag": "-w", "path": "{{ notify_root }}/feed"}, task["loop"])

    def test_live_modes_preflight_under_same_identity(self):
        self.assertIn('run_as_sampler /usr/bin/test -x "$notify_root"', self.helper)
        self.assertIn('run_as_sampler /usr/bin/test -w "$notify_root/feed"', self.helper)
        self.assertIn('run_as_sampler /usr/local/libexec/quietmesh-notify-sample "$mode"', self.helper)
        self.assertNotIn('/usr/sbin/runuser -u quietmesh-mcp -- /usr/local/libexec/quietmesh-notify-sample', self.helper)


    def test_canary_is_manual_static_and_uses_same_credential_boundary(self):
        root = ROOT / "ansible/templates"
        sender = (root / "quietmesh-notify-send.service.j2").read_text()
        canary = (root / "quietmesh-notify-canary.service.j2").read_text()
        for key in ("User=", "Group=", "UMask=", "LoadCredential=", "ProtectSystem=",
                    "ProtectHome=", "PrivateTmp=", "CapabilityBoundingSet=", "InaccessiblePaths=", "ReadWritePaths="):
            self.assertEqual([line for line in sender.splitlines() if line.startswith(key)],
                             [line for line in canary.splitlines() if line.startswith(key)])
        self.assertNotIn("[Install]", canary)
        self.assertIn("bounded-provider-canary", canary)
        self.assertIn("Restart=no", canary)
        enable = next(task for task in self.tasks if task["name"] ==
                      "Enable independent timers only with explicit activation")
        self.assertNotIn("quietmesh-notify-canary.service", enable["loop"])
        self.assertIn('if [[ "$mode" == --test-bounded-provider ]]; then', self.helper)
        self.assertEqual(self.helper.count("systemctl start quietmesh-notify-canary.service"), 1)


if __name__ == "__main__":
    unittest.main()
