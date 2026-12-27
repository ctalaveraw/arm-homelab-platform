"""Exercise genuine-shape offline evidence with disposable synthetic fixtures only."""
import datetime as dt
import socket
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "quietmesh"))
import notification_acceptance_evidence as evidence
import notification_archive as archive
import notification_core as core
import notification_progress_state as state
import notification_source as sources
import notification_trusted_source as trusted


def stamp(t):
    return dt.datetime.fromtimestamp(t, dt.UTC).isoformat()


class AcceptanceEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.events, self.progress, self.archives = root / "events", root / "progress", root / "archives"
        t = 1798271000
        self.source = "fixture.source"
        self.snapshot = {"schema": trusted.SCHEMA, "source": self.source, "stream": "a" * 32,
                         "published_at": stamp(t), "rows": []}
        approval = {**trusted.candidate(self.snapshot, t), "activation_authorized": True}
        sources.activate(self.events, self.source, self.snapshot["stream"], 0, approval["cutoff"], t)
        self.events.chmod(0o600)
        with closing(state.connect(self.progress)):
            pass
        self.baseline = self.export()
        observation = {
            "schema": "quietmesh.notification.progress-observation.v1",
            "source": self.source, "operation_id": "fixture-op", "correlation_id": "fixture-run",
            "attempt": 1, "phase": "read", "phase_label": "Read", "sequence": 1,
            "service": "Fixture", "subject": "Fixture", "state": "running", "unit": "items",
            "completed": 2, "total": 10, "observed_at": stamp(t + 1), "emitted_at": stamp(t + 1),
            "evidence": [{"source": self.source, "reference": "fixture"}],
        }
        state.record(self.progress, observation, t + 1)
        state.record_acceptance(self.progress, observation, t + 2, t + 2)
        receipt = {
            "receipt_id": "receipt-fixture", "source": self.source, "operation_id": "fixture-op",
            "correlation_id": "fixture-run", "subject": "Fixture", "service": "Fixture",
            "type": "fixture.terminal", "outcome": "accepted", "postcondition": "verified",
            "verification": "independently_verified", "severity": "info", "summary": "Test fixture",
            "details": [], "action": None, "occurred_at": stamp(t + 3),
            "observed_at": stamp(t + 3), "emitted_at": stamp(t + 3),
            "evidence": [{"source": self.source, "reference": "fixture"}],
        }
        fence = {name: receipt[name] for name in ("source", "operation_id", "correlation_id",
                                                  "receipt_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        self.snapshot["published_at"] = stamp(t + 4)
        self.snapshot["rows"].append({"row": {"cursor": 1, "origin": "native",
                                               "delivery_eligible": True, "receipt": receipt}, "fence": fence})
        trusted.admit_verified_snapshot(self.events, self.progress, self.snapshot, approval, t + 4)
        core.dispatch_one(self.events, t + 5, lambda _: None)
        self.terminal = self.export()
        trusted.admit_verified_snapshot(self.events, self.progress, self.snapshot, approval, t + 6)
        self.recheck = self.export()
        self.observation = observation
        self.t = t

    def export(self):
        result = archive.export_pair(self.events, self.progress, self.archives)
        return self.archives / result["archive"]

    def report(self, witness=None):
        return evidence.reconcile(self.baseline, self.terminal, self.recheck,
                                  self.snapshot, "receipt-fixture", witness)

    def test_exact_pair_replay_and_witness(self):
        result = self.report()
        self.assertEqual(result["terminal_fence"], "exact")
        self.assertTrue(result["settlement_unchanged"])
        self.assertTrue(result["native_progress_observed"])
        self.assertEqual(result["phone"], "not_witnessed")
        self.assertFalse(result["replay_execution_proven"])
        self.assertFalse(result["remote_exactly_once_proven"])
        witness = {
            "schema": "quietmesh.notification.phone-witness.v1", "event_id": result["terminal_event_id"],
            "progress_observation_sha256": evidence.digest(self.observation),
            "terminal_seen_count": 1, "progress_seen": True, "witnessed_at": stamp(self.t + 7),
        }
        self.assertEqual(self.report(witness)["phone"], "operator_attested")
        witness["terminal_seen_count"] = 2
        with self.assertRaises(ValueError):
            self.report(witness)

    def test_phone_digest_mismatch(self):
        result = self.report()
        with self.assertRaises(ValueError):
            self.report({
                "schema": "quietmesh.notification.phone-witness.v1", "event_id": result["terminal_event_id"],
                "progress_observation_sha256": "b" * 64, "terminal_seen_count": 1,
                "progress_seen": True, "witnessed_at": stamp(self.t + 7),
            })

    def test_wrong_receipt_and_changed_stream(self):
        with self.assertRaises(ValueError):
            evidence.reconcile(self.baseline, self.terminal, self.recheck, self.snapshot, "absent")
        self.snapshot["stream"] = "b" * 32
        with self.assertRaises(ValueError):
            self.report()

    def test_archive_tamper(self):
        manifest = self.recheck / "manifest.json"
        manifest.write_text("{}\n")
        with self.assertRaises(ValueError):
            self.report()

    def test_same_archive_is_not_recheck(self):
        with self.assertRaises(ValueError):
            evidence.reconcile(self.baseline, self.terminal, self.terminal, self.snapshot, "receipt-fixture")

    def test_offhost_copy_receipt(self):
        host = socket.gethostname()
        expected = archive.file_digest(self.terminal / "manifest.json")
        result = evidence.verify_copy(self.terminal, expected, "fixture-controller", host)
        self.assertEqual(result["state"], "copy_content_verified")
        self.assertFalse(result["physical_failure_domain_proven"])
        with self.assertRaises(ValueError):
            evidence.verify_copy(self.terminal, expected, host, host)
        with self.assertRaises(ValueError):
            evidence.verify_copy(self.terminal, "0" * 64, "fixture-controller", host)
        with self.assertRaises(ValueError):
            evidence.verify_copy(self.terminal, expected, "fixture-controller", "wrong-host")

    def test_fence_prevents_late_acceptance(self):
        with self.assertRaises(ValueError):
            state.record_acceptance(self.progress, self.observation, self.t + 7, self.t + 7)
        self.assertTrue(self.report()["settlement_unchanged"])


if __name__ == "__main__":
    unittest.main()
