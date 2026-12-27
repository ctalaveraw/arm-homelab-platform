"""Offline policy and sampled-state reconciliation tests."""

import tempfile
import unittest
from pathlib import Path

from test_quietmesh_notify import NOW, notify, raw

cadence = notify.cadence


class GenericPolicyTests(unittest.TestCase):
    def test_interval_bounds_and_immediate_bypass(self):
        for minutes in (14, 31, True, 15.0, "15", None):
            with self.subTest(minutes=minutes), self.assertRaises(ValueError):
                cadence.interval_seconds(minutes)
        for mode in cadence.POLICIES:
            self.assertEqual(cadence.decision(True, True, NOW, NOW, mode, 30), "immediate")
            self.assertEqual(cadence.decision(False, False, NOW, None, mode), "unchanged")
        self.assertEqual(cadence.decision(True, False, NOW, NOW + 60, "normal"), "routine_suppressed")

    def test_pending_policy_priority(self):
        for mode in cadence.POLICIES:
            self.assertEqual(cadence.pending_decision(True, True, True, mode), "retry_pending")
            self.assertEqual(cadence.pending_decision(False, True, True, mode), "discard_expired")
        self.assertEqual(cadence.pending_decision(False, False, True, "normal"), "discard_superseded")
        self.assertEqual(cadence.pending_decision(False, False, False, "quiet"), "discard_quiet")

    def test_milestone_integer_crossings_and_policy(self):
        for invalid in (True, -1, 5, 10.0, "10", 100):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                cadence.validate_milestone(invalid)
        self.assertEqual(cadence.crossed_milestones(4, 6, 54, 10), [10])
        self.assertEqual(cadence.crossed_milestones(0, 54, 54, 25), [25, 50, 75, 100])
        self.assertEqual(cadence.crossed_milestones(6, 4, 54, 10), [])
        self.assertEqual(cadence.crossed_milestones(4, 6, 54, 0), [])
        self.assertEqual(cadence.crossed_milestones(1, 2, 0, 10), [])
        self.assertEqual(cadence.decision(True, False, NOW, NOW, "normal", milestone=True),
                         "milestone_eligible")
        self.assertEqual(cadence.decision(True, False, NOW, NOW, "quiet", milestone=True),
                         "routine_suppressed")


class SamplePolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.sample, self.state, self.queue = root / "sample", root / "state", root / "queue"
        self.sent = []
        self.write_sample(NOW, 0)
        notify.reconcile(self.state, self.sample, NOW, self.sent.append)

    def write_sample(self, current, delta, hold=0):
        fixture = raw()
        stamp = notify.dt.datetime.fromtimestamp(current, notify.dt.timezone.utc).isoformat()
        fixture.update(pve_observed_at=stamp, pbs_observed_at=stamp)
        fixture["phases"]["historical_byte_match"] += delta
        fixture["phases"]["census_required"] -= delta
        fixture["native_jobs"]["pve"]["counts"]["hold"] = hold
        notify.write_json(self.sample, notify.projection(fixture, current), 0o640)

    def fail_send(self, delta=1, hold=0):
        self.write_sample(NOW + 1, delta, hold)
        def fail(_):
            raise OSError("fixture")
        with self.assertRaises(OSError):
            notify.reconcile(self.state, self.sample, NOW + 1, fail, policy="debug")

    def test_latest_observation_replaces_failed_routine(self):
        self.fail_send()
        self.write_sample(NOW + 2, 2)
        before = self.state.read_bytes()
        report = notify.diagnose(self.state, self.sample, self.queue, NOW + 2, "debug", 30)
        self.assertEqual(report["status_pending_decision"], "discard_superseded")
        self.assertEqual(report["progress_interval_seconds"], 1800)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append, policy="debug"))
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 61, self.sent.append, policy="debug"))
        self.assertEqual(len(self.sent), 2)
        self.assertIn("+2 since last delivered status", self.sent[-1]["body"])
        self.assertFalse(self.queue.exists())

    def test_reverted_observation_cancels_undelivered_routine(self):
        self.fail_send()
        self.write_sample(NOW + 2, 0)
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append, policy="debug"))
        state = notify.read_json(self.state)
        self.assertIsNone(state["pending"])
        self.assertEqual(state["last_sent_at"], NOW)
        self.assertEqual(len(self.sent), 1)

    def test_quiet_suppresses_existing_routine_pending(self):
        self.fail_send()
        report = notify.diagnose(self.state, self.sample, self.queue, NOW + 2, "quiet")
        self.assertEqual(report["status_pending_decision"], "discard_quiet")
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append, policy="quiet"))
        self.assertIsNone(notify.read_json(self.state)["pending"])
        self.assertEqual(len(self.sent), 1)

    def test_important_pending_preserved_in_quiet(self):
        self.fail_send(hold=1)
        pending = notify.read_json(self.state)["pending"]["presentation"]
        self.write_sample(NOW + 2, 2, hold=1)
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append, policy="quiet"))
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 61, self.sent.append, policy="quiet"))
        self.assertEqual(self.sent[-1], pending)
        self.assertEqual(len(self.sent), 2)

    def test_thirty_minute_cadence_persists_across_invocations(self):
        self.write_sample(NOW + 1799, 2)
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 1799, self.sent.append, minutes=30))
        self.write_sample(NOW + 1800, 3)
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 1800, self.sent.append, minutes=30))
        self.assertIn("+3 since last delivered status", self.sent[-1]["body"])
        self.assertEqual(notify.read_json(self.state)["last_sent_at"], NOW + 1800)

    def test_milestone_bypasses_normal_cadence_once_not_quiet(self):
        self.write_sample(NOW + 1, 2)
        before = self.state.read_bytes()
        report = notify.diagnose(self.state, self.sample, self.queue, NOW + 1, milestone_percent=10)
        self.assertEqual(report["status_milestones_crossed"], [10])
        self.assertEqual(report["status_decision"], "milestone_eligible")
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 1, self.sent.append,
                                          policy="quiet", milestone_percent=10))
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 1, self.sent.append,
                                         milestone_percent=10))
        self.assertIn("10% (observed only)", self.sent[-1]["body"])
        self.assertIn("not job completion", self.sent[-1]["body"])
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append,
                                          milestone_percent=10))

    def test_milestone_never_crosses_different_plan_or_total(self):
        _, previous = notify.read_effective(self.sample, NOW)
        self.write_sample(NOW + 1, 2)
        _, value = notify.read_effective(self.sample, NOW + 1)
        value["plan_id"] = "b" * 64
        self.assertEqual(notify.observed_milestones(value, previous, 10), [])
        value["plan_id"] = previous["plan_id"]
        value["phases"]["census_required"] += 1
        self.assertEqual(notify.observed_milestones(value, previous, 10), [])

    def test_milestone_retry_carries_backoff_and_original_payload(self):
        self.write_sample(NOW + 1, 2)
        with self.assertRaises(TimeoutError):
            notify.reconcile(self.state, self.sample, NOW + 1,
                             lambda _: (_ for _ in ()).throw(TimeoutError()), milestone_percent=10)
        pending = notify.read_json(self.state)["pending"]
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append,
                                          milestone_percent=10))
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 61, self.sent.append,
                                         milestone_percent=10))
        self.assertEqual(self.sent[-1], pending["presentation"])


if __name__ == "__main__":
    unittest.main()
