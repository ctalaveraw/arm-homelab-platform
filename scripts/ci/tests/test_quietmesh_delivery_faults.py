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

    def exhausted_status(self, pending=False):
        """A failed new hold after a previously accepted observation."""
        self.write_sample(NOW)
        notify.reconcile(self.state, self.sample, NOW, self.sent.append)
        self.write_sample(NOW + 1, hold=1)
        _, value = notify.read_effective(self.sample, NOW + 1)
        state = notify.read_json(self.state)
        if pending:
            state["pending"] = {"value": value, "attempts": 6, "next_at": NOW + 900}
        else:
            state["exhausted"] = {"value": value, "attempts": 6}
        notify.write_json(self.state, state, 0o600)
        return state

    def test_rearm_preserves_accepted_baseline_and_uses_new_observation(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                self.state.unlink(missing_ok=True)
                self.sent.clear()
                before = self.exhausted_status(pending)
                self.assertEqual(notify.rearm_sampled(self.state, self.sample, NOW + 1), "rearmed")
                after = notify.read_json(self.state)
                self.assertEqual(after["last"], before["last"])
                self.assertEqual(after["last_sent_at"], NOW)
                self.assertIsNone(after["pending"])
                self.assertNotIn("exhausted", after)
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(notify.rearm_sampled(self.state, self.sample, NOW + 1), "not_exhausted")
                self.write_sample(NOW + 2, hold=2)
                self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 2, self.sent.append))
                self.assertEqual(notify.read_json(self.state)["last"]["jobs"]["pve"]["hold"], 2)

    def test_rearm_refuses_stale_changed_and_active_pending_without_writes(self):
        self.exhausted_status()
        before = self.state.read_bytes()
        self.assertEqual(notify.rearm_sampled(self.state, self.sample, NOW + 302),
                         "fresh_observation_required")
        self.write_sample(NOW + 2, hold=2)
        self.assertEqual(notify.rearm_sampled(self.state, self.sample, NOW + 2), "observation_changed")
        self.assertEqual(self.state.read_bytes(), before)
        self.state.unlink()
        self.exhausted_status(pending=True)
        state = notify.read_json(self.state)
        state["pending"]["attempts"] = 5
        notify.write_json(self.state, state, 0o600)
        before = self.state.read_bytes()
        self.assertEqual(notify.rearm_sampled(self.state, self.sample, NOW + 1), "pending_active")
        self.assertEqual(self.state.read_bytes(), before)

    def test_rearm_lock_contention_and_unsafe_lock(self):
        self.exhausted_status()
        before = self.state.read_bytes()
        with notify.sender_lock(self.state), self.assertRaises(notify.SenderBusy):
            notify.rearm_sampled(self.state, self.sample, NOW + 1)
        self.assertEqual(self.state.read_bytes(), before)
        lock = self.state.with_name(self.state.name + ".lock")
        lock.unlink()
        lock.symlink_to(self.state)
        with self.assertRaises(OSError):
            notify.rearm_sampled(self.state, self.sample, NOW + 1)
        self.assertEqual(self.state.read_bytes(), before)

    def test_rearm_does_not_override_quiet_policy(self):
        self.write_sample(NOW)
        notify.reconcile(self.state, self.sample, NOW, self.sent.append)
        data = notify.read_json(self.sample)
        data["jobs"]["pve"]["accepted"] += 1
        notify.write_json(self.sample, data, 0o640)
        state = notify.read_json(self.state)
        state["exhausted"] = {"value": notify.effective(data, NOW), "attempts": 6}
        notify.write_json(self.state, state, 0o600)
        self.assertEqual(notify.rearm_sampled(self.state, self.sample, NOW), "rearmed")
        self.assertFalse(notify.reconcile(self.state, self.sample, NOW, self.sent.append, policy="quiet"))
        self.assertEqual(len(self.sent), 1)

    def test_read_only_ledger_health_and_backoff(self):
        empty = notify.core.inspect(self.queue, NOW)
        self.assertFalse(self.queue.exists())
        self.assertEqual(empty["ledger_remaining"], notify.core.MAX_EVENTS)
        notify.core.enqueue(self.queue, admission_fixture(), NOW)
        before = self.queue.read_bytes()
        report = notify.core.inspect(self.queue, NOW + 10)
        self.assertEqual((report["ready"], report["waiting"], report["oldest_pending_age_seconds"]),
                         (1, 0, 10))
        self.assertEqual(report["next_eligible_in_seconds"], 0)
        self.assertEqual(report["ledger_remaining"], notify.core.MAX_EVENTS - 1)
        self.assertEqual(self.queue.read_bytes(), before)
        with self.assertRaises(TimeoutError):
            notify.core.dispatch_one(self.queue, NOW + 10, lambda _: (_ for _ in ()).throw(TimeoutError()))
        report = notify.core.inspect(self.queue, NOW + 11)
        self.assertEqual((report["ready"], report["waiting"], report["next_eligible_in_seconds"]),
                         (0, 1, 59))
        notify.core.dispatch_one(self.queue, NOW + 70, self.sent.append)
        self.assertEqual(notify.core.inspect(self.queue, NOW + 80)["last_provider_acceptance_age_seconds"], 10)

    def test_neutral_pending_survives_rollback_and_lost_ack(self):
        self.write_sample(NOW)
        with self.assertRaises(TimeoutError):
            notify.reconcile(self.state, self.sample, NOW, lambda _: (_ for _ in ()).throw(TimeoutError()))
        before = notify.read_json(self.state)
        pending = before["pending"]
        self.assertEqual(notify.pending_format(pending), "neutral")
        self.assertNotIn("payload", pending)
        self.assertNotIn("message", pending)
        expected = notify.gotify.payload(pending["presentation"])
        self.assertEqual(notify.prepare_gotify_rollback(self.state), "converted")
        migrated = notify.read_json(self.state)
        self.assertEqual(migrated["pending"]["payload"], expected)
        self.assertEqual(migrated["pending"]["attempts"], pending["attempts"])
        self.assertEqual(migrated["pending"]["next_at"], pending["next_at"])
        self.assertEqual(migrated["last"], before["last"])
        self.assertEqual(notify.prepare_gotify_rollback(self.state), "already_legacy")
        snapshot = self.state.read_bytes()
        with self.assertRaises(ValueError):
            notify.reconcile(self.state, self.sample, NOW + 60, self.sent.append)
        self.assertEqual(self.state.read_bytes(), snapshot)
        self.assertTrue(notify.reconcile(self.state, self.sample, NOW + 60,
                                         lambda _: self.fail("neutral path used"), legacy_send=self.sent.append))
        self.assertEqual(self.sent, [expected])

    def test_mixed_invalid_pending_and_oversize_hold_without_writes(self):
        self.write_sample(NOW)
        with self.assertRaises(TimeoutError):
            notify.reconcile(self.state, self.sample, NOW, lambda _: (_ for _ in ()).throw(TimeoutError()))
        state = notify.read_json(self.state)
        state["pending"]["message"] = "mixed format"
        notify.write_json(self.state, state, 0o600)
        before = self.state.read_bytes()
        with self.assertRaises(ValueError):
            notify.reconcile(self.state, self.sample, NOW + 60, self.sent.append)
        self.assertEqual(self.state.read_bytes(), before)
        with self.assertRaises(ValueError):
            notify.prepare_gotify_rollback(self.state)
        with self.assertRaises(ValueError):
            notify.write_json(self.state, {"x": "x" * notify.MAX_STATUS_BYTES}, 0o600)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(self.sent, [])

    def enqueue_burst(self, n):
        events = []
        for index in range(n):
            event = admission_fixture()
            event["event_id"] = str(notify.uuid.uuid4())
            event["operation_id"] = f"fixture-{index}"
            event["severity"] = "critical" if index == n - 1 else "info"
            notify.core.enqueue(self.queue, event, NOW + index)
            events.append(event)
        return events

    def test_burst_priority_limit_and_exact_retained_backlog(self):
        self.enqueue_burst(6)
        report = notify.core.dispatch_burst(self.queue, self.sent.append, lambda: NOW + 10, lambda: 0)
        self.assertEqual(report, {"accepted": 4, "stop": "event_limit"})
        self.assertEqual(self.sent[0]["severity"], "critical")
        self.assertEqual(notify.core.inspect(self.queue)["pending"], 2)
        report = notify.core.dispatch_burst(self.queue, self.sent.append, lambda: NOW + 10, lambda: 0)
        self.assertEqual(report, {"accepted": 2, "stop": "empty"})
        self.assertEqual(notify.core.inspect(self.queue)["accepted"], 6)

    def test_burst_time_budget_and_failure_preserve_prior_acceptance(self):
        self.enqueue_burst(4)
        ticks = iter([0, 15])
        report = notify.core.dispatch_burst(self.queue, self.sent.append, lambda: NOW + 10, lambda: next(ticks))
        self.assertEqual(report, {"accepted": 1, "stop": "time_budget"})
        def accept_then_fail(presentation):
            if len(self.sent) == 2:
                raise TimeoutError("ambiguous provider")
            self.sent.append(presentation)
        with self.assertRaises(TimeoutError):
            notify.core.dispatch_burst(self.queue, accept_then_fail, lambda: NOW + 10, lambda: 0)
        health = notify.core.inspect(self.queue, NOW + 10)
        self.assertEqual((health["accepted"], health["pending"], health["ready"], health["waiting"]),
                         (2, 2, 1, 1))
        self.assertEqual(notify.core.dispatch_burst(self.queue, self.sent.append, lambda: NOW + 10, lambda: 0),
                         {"accepted": 1, "stop": "waiting"})

    def test_active_and_retained_limits_preserve_exact_history(self):
        first = admission_fixture()
        second = dict(first, event_id=str(notify.uuid.uuid4()))
        third = dict(first, event_id=str(notify.uuid.uuid4()))
        with patch.object(notify.core, "MAX_EVENTS", 1), patch.object(notify.core, "MAX_RETAINED_EVENTS", 2):
            notify.core.enqueue(self.queue, first, NOW)
            with self.assertRaises(notify.core.LedgerFull):
                notify.core.enqueue(self.queue, second, NOW)
            notify.core.dispatch_one(self.queue, NOW, self.sent.append)
            self.assertTrue(notify.core.enqueue(self.queue, second, NOW + 1))
            self.assertFalse(notify.core.enqueue(self.queue, first, NOW + 1))
            with self.assertRaises(notify.core.EventConflict):
                notify.core.enqueue(self.queue, dict(first, summary="Changed"), NOW + 1)
            notify.core.dispatch_one(self.queue, NOW + 1, self.sent.append)
            with self.assertRaises(notify.core.HistoryFull):
                notify.core.enqueue(self.queue, third, NOW + 2)
            before = self.queue.read_bytes()
            health = notify.core.inspect(self.queue, NOW + notify.core.RETENTION_REVIEW_SECONDS + 1)
            self.assertEqual((health["accepted"], health["active_remaining"], health["ledger_remaining"]),
                             (2, 1, 0))
            self.assertEqual(health["retention_review"], "full")
            self.assertEqual(health["accepted_older_than_30d"], 2)
            self.assertEqual(self.queue.read_bytes(), before)
            self.assertFalse(notify.core.enqueue(self.queue, second, NOW + 2))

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
