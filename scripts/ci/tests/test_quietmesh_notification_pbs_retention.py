"""Offline retention review: no network, credentials or scheduling."""
# ruff: noqa: I001
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notify import notify  # noqa: F401 - source import path

import notification_pbs_cycle as cycle
import notification_pbs_retention as retention
import notification_recovery_backup as backup


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.now = 1798429700
        self.plan = {"schema": cycle.SCHEMA, "package": "/fixture/package",
                     "receipt_sha256": "a" * 64, "authority_sha256": "b" * 64,
                     "manifest_sha256": "c" * 64, "repository": "fixture@pbs@pbs.example.invalid:dedicated",
                     "namespace": "quietmesh/notification", "backup_id": "controller-test",
                     "keyfile": "/fixture/key", "keyfile_sha256": "d" * 64, "rate_mib": 2,
                     "runs": "/fixture/runs", "backup_time": self.now - 60}
        snap, _ = cycle.commands(self.plan, Path("/fixture"))
        self.receipt = {"plan_sha256": cycle.sha(self.plan), "snapshot": snap,
                        "receipt_sha256": self.plan["receipt_sha256"], "production_restore_authorized": False,
                        "state": "pbs_cycle_readback_rehearsed", "server_protection_verified": False}
        self.observation = {"schema": retention.OBSERVATION, "repository": self.plan["repository"],
                            "namespace": self.plan["namespace"], "backup_id": self.plan["backup_id"],
                            "observed_at": self.now, "attestation": "owner_observed_exact_group",
                            "snapshots": [{"snapshot": snap, "protected": True,
                                           "verification": "verified", "verified_at": self.now}]}
        self.policy = {"schema": retention.POLICY, "keep_last": 3, "keep_daily": 7, "keep_weekly": 4,
                       "min_protected_verified": 1, "max_backup_age_seconds": 86400}

    def review(self):
        values = []
        for obj in (self.plan, self.receipt, self.observation, self.policy):
            values.extend((obj, cycle.sha(obj)))
        return retention.review(*values, self.now)

    def test_review_ready_is_not_authority(self):
        with patch.object(subprocess, "run", side_effect=AssertionError("network forbidden")):
            result = self.review()
        self.assertEqual(result["state"], "owner_retention_review_ready")
        self.assertTrue(result["exact_readback_snapshot_attested_protected_verified"])
        for key in ("server_evidence_independently_verified", "pbs_contacted", "prune_authorized",
                    "protection_change_authorized", "recurring_schedule_authorized",
                    "production_restore_authorized"):
            self.assertFalse(result[key])
        self.assertNotIn(self.plan["repository"], json.dumps(result))

    def test_protection_or_floor_holds(self):
        self.observation["snapshots"][0]["protected"] = False
        result = self.review()
        self.assertEqual(result["state"], "retention_review_held")
        self.assertEqual(len(result["hold_reasons"]), 2)

    def test_stale_mismatched_and_duplicate_hold(self):
        self.observation["observed_at"] = self.now - 3601
        with self.assertRaises(ValueError):
            self.review()
        self.observation["observed_at"] = self.now
        self.observation["namespace"] = "different"
        with self.assertRaises(ValueError):
            self.review()
        self.observation["namespace"] = self.plan["namespace"]
        self.observation["snapshots"].append(dict(self.observation["snapshots"][0]))
        with self.assertRaises(ValueError):
            self.review()

    def test_unverified_cycle_and_vault_hold(self):
        self.receipt["state"] = "backup_attempt_started"
        with self.assertRaises(ValueError):
            self.review()
        self.receipt["state"] = "pbs_cycle_readback_rehearsed"
        self.plan["repository"] = self.plan["repository"].replace("dedicated", "vault-01")
        self.observation["repository"] = self.plan["repository"]
        self.receipt["plan_sha256"] = cycle.sha(self.plan)
        with self.assertRaises(ValueError):
            self.review()

    def test_schedule_proposal_recomputes_gate_and_never_authorizes_timer(self):
        schedule = {"schema": retention.SCHEDULE_POLICY, "interval_seconds": 86400, "rate_mib": 1,
                    "minimum_free_bytes": 2 * 1024**3, "max_io_pressure_milli_percent": 1000}

        def proposal():
            values = []
            for obj in (self.plan, self.receipt, self.observation, self.policy, schedule):
                values.extend((obj, cycle.sha(obj)))
            return retention.schedule_proposal(*values, self.now)

        with patch.object(subprocess, "run", side_effect=AssertionError("network forbidden")):
            result = proposal()
            self.assertEqual(result["state"], "schedule_proposal_ready")
            self.assertFalse(result["timer_installation_authorized"])
            self.assertFalse(result["recurring_schedule_authorized"])
            self.assertTrue(result["runtime_storage_admission_required"])
            self.observation["snapshots"][0]["protected"] = False
            self.assertEqual(proposal()["state"], "schedule_proposal_held")
            schedule["rate_mib"] = 3
            with self.assertRaises(ValueError):
                proposal()
            schedule["rate_mib"] = 1
            schedule["interval_seconds"] = 2 * 86400
            with self.assertRaises(ValueError):
                proposal()

    def test_private_pinned_document(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "policy"
            path.write_bytes(cycle.encoded(self.policy))
            path.chmod(0o600)
            self.assertEqual(retention.read_pinned(path, cycle.sha(self.policy)), self.policy)
            with self.assertRaises(ValueError):
                retention.read_pinned(path, "0" * 64)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                retention.read_pinned(path, cycle.sha(self.policy))


class BackupPhaseTests(unittest.TestCase):
    def test_nested_phase_preserves_fixed_category_without_secret(self):
        with (self.assertRaises(backup.BackupHold) as captured, backup.phase("scratch"),
              backup.phase("publication_copy")):
            raise PermissionError("synthetic secret must never appear")
        self.assertEqual((captured.exception.phase, captured.exception.category), ("publication_copy", "permission"))
        self.assertNotIn("secret", str(captured.exception))

    def test_known_child_phase_only(self):
        sender = type("Sender", (), {"pw_name": "fixture"})()
        for stderr, expected in (
            ("HOLD: checkpoint phase=sender_source_coherence category=stale; no restoration\n",
             ("sender_source_coherence", "stale")),
            ("arbitrary private subprocess details", ("sender_capture", "subprocess")),
            ("HOLD: checkpoint phase=untrusted category=stale; no restoration\n",
             ("sender_capture", "subprocess")),
        ):
            exc = subprocess.CalledProcessError(1, [], stderr=stderr)
            with patch.object(backup, "command", side_effect=exc), self.assertRaises(backup.BackupHold) as caught:
                backup.child_capture(sender, Path("/fixture"))
            self.assertEqual((caught.exception.phase, caught.exception.category), expected)

    def test_preflight_no_creation_and_nonempty_hold(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "transfer"
            with patch.object(backup, "TRANSFER", target), patch.object(backup, "transfer_parent"), \
                    patch.object(backup, "transfer_target", return_value=target):
                self.assertEqual(backup.transfer_preflight("fixture")["destination"], "not_initialized")
                self.assertFalse(target.exists())
                target.mkdir()
                self.assertEqual(backup.transfer_preflight("fixture")["destination"], "empty")
                (target / "existing").touch()
                with self.assertRaises(backup.BackupHold) as caught:
                    backup.transfer_preflight("fixture")
                self.assertEqual(caught.exception.phase, "destination_empty")


if __name__ == "__main__":
    unittest.main()
