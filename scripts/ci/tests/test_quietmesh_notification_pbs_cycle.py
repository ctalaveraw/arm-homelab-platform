"""Offline plan and explicit-cycle arbitration tests; no PBS client or network."""
# ruff: noqa: I001
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_quietmesh_notify import notify  # noqa: F401 - installs notification source import path

import notification_pbs_cycle as cycle


class CycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.package = self.root / "package"
        self.runs = self.root / "runs"
        self.identity = self.root / "age-key"
        self.key = self.root / "pbs-key"
        for path in (self.package, self.runs):
            path.mkdir(mode=0o700)
        for path in (self.identity, self.key):
            path.write_text("fixture-only")
            path.chmod(0o600)
        self.receipt = "a" * 64
        self.repo = "fixture@pbs!scoped@pbs.example.invalid:dedicated"
        self.result = {"authority_sha256": "b" * 64, "manifest_sha256": "c" * 64}
        self.stamp = 1798429700
        patcher = patch.object(cycle, "rehearsal", return_value=self.result)
        self.rehearse = patcher.start()
        self.addCleanup(patcher.stop)

    def plan(self, **kwargs):
        values = {"package": self.package, "receipt": self.receipt, "identity": self.identity,
                  "repository": self.repo, "namespace": "quietmesh/notification",
                  "backup_id": "controller-test", "keyfile": self.key,
                  "rate_mib": 2, "runs": self.runs, "stamp": self.stamp}
        return cycle.build(**{**values, **kwargs})

    def test_isolated_cli_imports(self):
        root = Path(cycle.__file__).parent
        for name in ("notification_custody", "notification_credential_custody",
                     "notification_checkpoint_review", "notification_pbs_custody", "notification_pbs_cycle"):
            with self.subTest(name=name):
                result = subprocess.run([sys.executable, "-IB", str(root / (name + ".py")), "--help"],
                                        capture_output=True, check=False, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_plan_exact_snapshot_and_encryption_no_network(self):
        plan = self.plan()
        snap, commands = cycle.commands(plan, self.runs / "fixture")
        self.assertTrue(snap.startswith("host/controller-test/"))
        self.assertIn("--backup-time", commands[0])
        self.assertIn(snap, commands[1])
        for command in commands:
            self.assertIn("--crypt-mode", command)
            self.assertIn("encrypt", command)
            self.assertIn("2097152", command)
        self.assertNotIn("fixture-only", json.dumps(plan))

    def test_vault_invalid_scope_rate_and_key_inside_package_hold(self):
        inside = self.package / "secret"
        inside.write_text("fixture")
        inside.chmod(0o600)
        for change in ({"repository": self.repo.replace("dedicated", "vault-01")},
                       {"repository": "user:password@pbs.example.invalid:dedicated"},
                       {"namespace": "../bad"}, {"rate_mib": 17}, {"keyfile": inside}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.plan(**change)
        self.rehearse.assert_not_called()

    def test_wrong_or_expired_approval_does_not_run(self):
        plan = self.plan()
        runner = Mock()
        with self.assertRaises(ValueError):
            cycle.execute(plan, "0" * 64, self.identity, clock=lambda: self.stamp, runner=runner)
        with self.assertRaises(ValueError):
            cycle.execute(plan, cycle.sha(plan), self.identity,
                          clock=lambda: self.stamp + 601, runner=runner)
        runner.assert_not_called()
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_failure_marker_blocks_replay_even_if_backup_outcome_unknown(self):
        plan = self.plan()
        digest = cycle.sha(plan)
        runner = Mock(side_effect=RuntimeError("fixture failure"))
        with self.assertRaises(RuntimeError):
            cycle.execute(plan, digest, self.identity, clock=lambda: self.stamp, runner=runner)
        run = self.runs / ("cycle-" + plan["receipt_sha256"])
        self.assertEqual(json.loads((run / "state.json").read_text())["state"], "backup_attempt_started")
        with self.assertRaises(FileExistsError):
            cycle.execute(plan, digest, self.identity, clock=lambda: self.stamp, runner=runner)
        # A new timestamp/approval must not bypass the receipt-scoped marker.
        later = self.plan(stamp=self.stamp + 1)
        with self.assertRaises(FileExistsError):
            cycle.execute(later, cycle.sha(later), self.identity,
                          clock=lambda: self.stamp + 1, runner=runner)
        self.assertEqual(runner.call_count, 1)

    def test_keyfile_change_invalidates_plan(self):
        plan = self.plan()
        self.key.write_text("different-fixture-key")
        runner = Mock()
        with self.assertRaises(ValueError):
            cycle.execute(plan, cycle.sha(plan), self.identity, clock=lambda: self.stamp, runner=runner)
        runner.assert_not_called()

    def test_roundtrip_receipt_without_protection_or_restore_authority(self):
        plan = self.plan()
        digest = cycle.sha(plan)
        runner = Mock()
        result = cycle.execute(plan, digest, self.identity, clock=lambda: self.stamp, runner=runner)
        self.assertEqual(result["state"], "pbs_cycle_readback_rehearsed")
        self.assertFalse(result["server_protection_verified"])
        self.assertFalse(result["production_restore_authorized"])
        self.assertEqual(runner.call_count, 2)
        self.assertEqual(runner.call_args_list[0].args[0][1], "backup")
        self.assertEqual(runner.call_args_list[1].args[0][1], "restore")


if __name__ == "__main__":
    unittest.main()
