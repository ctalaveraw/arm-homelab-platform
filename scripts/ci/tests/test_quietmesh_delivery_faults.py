"""Delivery fault injection: all providers and state are local fixtures."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notify import NOW, admission_fixture, notify, raw


class DeliveryFaultTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.sample, self.state, self.queue = root / "sample", root / "state", root / "queue"
        self.sent = []

    def write_sample(self, current, hold=0):
        fixture = raw()
        stamp = notify.dt.datetime.fromtimestamp(current, notify.dt.timezone.utc).isoformat()
        fixture.update(pve_observed_at=stamp, pbs_observed_at=stamp)
        fixture["native_jobs"]["pve"]["counts"]["hold"] = hold
        notify.write_json(self.sample, notify.projection(fixture, current), 0o640)

    def test_attempt_persisted_before_transport_and_lost_ack(self):
        self.write_sample(NOW)
        def ambiguous(payload):
            pending = notify.read_json(self.state)["pending"]
            self.assertEqual(pending["attempts"], 1)
            self.assertEqual(pending["next_at"], NOW + 60)
            self.sent.append(payload)
            raise TimeoutError("synthetic lost acknowledgement")
        with self.assertRaises(TimeoutError):
            notify.reconcile(self.state, self.sample, NOW, ambiguous)
        self.assertIsNone(notify.read_json(self.state)["last"])
        before = self.state.read_bytes()
        report = notify.diagnose(self.state, self.sample, self.queue, NOW + 59)
        self.assertEqual(report["status_decision"], "retry_waiting")
        self.assertEqual(report["status_retry_attempts"], 1)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 59, self.sent.append))
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 60, self.sent.append))
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertEqual(notify.read_json(self.state)["last_sent_at"], NOW + 60)

    def test_failed_precommit_does_not_send(self):
        self.write_sample(NOW)
        original = notify.write_json
        def fail_attempt(path, data, mode):
            if data.get("pending", {}).get("attempts"):
                raise OSError("fixture state unavailable")
            original(path, data, mode)
        with patch.object(notify, "write_json", side_effect=fail_attempt), self.assertRaises(OSError):
            notify.reconcile(self.state, self.sample, NOW, self.sent.append)
        self.assertEqual(self.sent, [])
        self.assertNotIn("attempts", notify.read_json(self.state)["pending"])
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW, self.sent.append))

    def test_acceptance_commit_failure_replays_not_false_success(self):
        self.write_sample(NOW)
        original = notify.write_json
        def fail_acceptance(path, data, mode):
            if data.get("last_sent_at") is not None:
                raise OSError("fixture commit failure")
            original(path, data, mode)
        with patch.object(notify, "write_json", side_effect=fail_acceptance), self.assertRaises(OSError):
            notify.reconcile(self.state, self.sample, NOW, self.sent.append)
        self.assertIsNone(notify.read_json(self.state)["last"])
        self.assertEqual(len(self.sent), 1)
        notify.reconcile(self.state, self.sample, NOW + 60, self.sent.append)
        self.assertEqual(self.sent[0], self.sent[1])

    def test_exhaustion_holds_same_observation_across_restart(self):
        current = NOW
        for attempt in range(notify.cadence.MAX_STATUS_ATTEMPTS):
            self.write_sample(current)
            def fail(payload):
                self.sent.append(payload)
                raise OSError("fixture outage")
            with self.assertRaises(OSError):
                notify.reconcile(self.state, self.sample, current, fail)
            current += min(900, 60 * 2 ** attempt)
        self.write_sample(current)
        report = notify.diagnose(self.state, self.sample, self.queue, current)
        self.assertTrue(report["status_exhausted"])
        self.assertEqual(report["status_decision"], "status_exhausted")
        self.assertFalse(notify.reconcile(self.state, self.sample, current, self.sent.append))
        self.assertFalse(notify.reconcile(self.state, self.sample, current + 1, self.sent.append))
        self.assertEqual(len(self.sent), 6)
        state = notify.read_json(self.state)
        self.assertIsNone(state["last"])
        self.assertIsNone(state["pending"])
        self.assertEqual(state["exhausted"]["attempts"], 6)
        self.write_sample(current + 2, hold=1)
        self.assertTrue(notify.reconcile(self.state, self.sample, current + 2, self.sent.append))
        self.assertNotIn("exhausted", notify.read_json(self.state))
        self.assertEqual(len(self.sent), 7)

    def test_explicit_ambiguous_send_keeps_id_and_retry_budget(self):
        event = admission_fixture()
        notify.core.enqueue(self.queue, event, NOW, "json")
        def ambiguous(payload):
            self.sent.append(payload)
            raise TimeoutError("fixture acknowledgement lost")
        with self.assertRaises(TimeoutError):
            notify.core.dispatch_one(self.queue, NOW, ambiguous)
        self.assertEqual(notify.core.inspect(self.queue)["accepted"], 0)
        self.assertEqual(notify.core.dispatch_one(self.queue, NOW + 59, self.sent.append), "waiting")
        self.assertFalse(notify.core.enqueue(self.queue, event, NOW + 60))
        self.assertEqual(notify.core.dispatch_one(self.queue, NOW + 60, self.sent.append), "accepted")
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertEqual(notify.core.inspect(self.queue)["accepted"], 1)


if __name__ == "__main__":
    unittest.main()
