"""Durable progress state and exact terminal suppression; no source or provider."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notification_progress import observation
from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify

state = notify.progress_state


def receipt(sample, **changes):
    value = {name: sample[name] for name in state.ATTEMPT_KEYS}
    value.update(receipt_id="fixture-terminal", outcome="completed", occurred_at=stamp(NOW))
    value.update(changes)
    return value


class ProgressStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "progress.sqlite3"
        self.first = observation()
        self.second = observation(30, 2, NOW)

    def baseline(self):
        state.record(self.path, self.first, NOW - 60)
        state.record_acceptance(self.path, self.first, NOW - 60, NOW)

    def test_replayed_progress_uses_durable_separate_baselines(self):
        self.baseline()
        adjacent = observation(25, 2, NOW - 30)
        current = observation(30, 3, NOW)
        state.record(self.path, adjacent, NOW - 30, milestone_percent=10)
        first = state.record(self.path, current, NOW, milestone_percent=10)
        replayed = state.record(self.path, current, NOW, milestone_percent=10)
        self.assertEqual(first["preview"], replayed["preview"])
        self.assertEqual(replayed["state"], "replayed")
        self.assertEqual(replayed["preview"]["milestones_crossed"], [20, 30])
        self.assertEqual(replayed["preview"]["estimated_remaining_seconds"], 420)
        self.assertTrue(state.record_acceptance(self.path, current, NOW, NOW))
        self.assertFalse(state.record_acceptance(self.path, current, NOW + 1, NOW + 1))
        self.assertEqual(state.record(self.path, current, NOW + 1)["preview"]["decision"], "unchanged")

    def test_interleaved_distinct_operations_and_attempts(self):
        self.baseline()
        other = dict(self.first, operation_id="other")
        state.record(self.path, other, NOW)
        state.record_acceptance(self.path, other, NOW, NOW)
        result = state.record(self.path, self.second, NOW, milestone_percent=10)
        self.assertEqual(result["preview"]["milestones_crossed"], [20, 30])
        other_next = dict(self.second, operation_id="other", completed=11)
        self.assertEqual(state.record(self.path, other_next, NOW, milestone_percent=10)["preview"]["decision"],
                         "routine_suppressed")
        self.assertEqual(state.inspect(self.path)["scopes"], 2)

    def test_denominator_rebase_forgets_counter_not_cooldown(self):
        self.baseline()
        changed = dict(self.second, total=200)
        result = state.record(self.path, changed, NOW, milestone_percent=10)
        self.assertEqual(result["state"], "rebased")
        self.assertEqual(result["preview"]["decision"], "routine_suppressed")
        self.assertEqual(result["preview"]["milestones_crossed"], [])
        previous_total = observation(35, 3, NOW + 30)
        result = state.record(self.path, previous_total, NOW + 30, milestone_percent=10)
        self.assertEqual(result["state"], "rebased")
        self.assertEqual(result["preview"]["milestones_crossed"], [])
        next_sample = observation(45, 4, NOW + 60)
        result = state.record(self.path, next_sample, NOW + 60, milestone_percent=10)
        self.assertEqual(result["preview"]["milestones_crossed"], [])
        self.assertEqual(result["preview"]["decision"], "routine_suppressed")

    def test_stale_and_conflict_do_not_mutate(self):
        stale = observation(1, 1, NOW - 301)
        self.assertEqual(state.record(self.path, stale, NOW)["state"], "stale")
        self.assertFalse(self.path.exists())
        self.baseline()
        before = self.path.read_bytes()
        for item in (dict(self.first, completed=11), observation(9, 2, NOW),
                     observation(20, 2, NOW - 61)):
            with self.subTest(item=item):
                self.assertEqual(state.record(self.path, item, NOW)["state"], "hold")
                self.assertEqual(self.path.read_bytes(), before)

    def test_superseded_acceptance_and_fence_hold(self):
        self.baseline()
        state.record(self.path, self.second, NOW)
        with self.assertRaises(state.ProgressHold):
            state.record_acceptance(self.path, self.first, NOW, NOW)
        terminal = receipt(self.first)
        self.assertTrue(state.fence_attempt(self.path, terminal, NOW))
        self.assertFalse(state.fence_attempt(self.path, terminal, NOW))
        with self.assertRaises(state.ProgressHold):
            state.fence_attempt(self.path, dict(terminal, outcome="failed"), NOW)
        with self.assertRaises(state.ProgressHold):
            state.record_acceptance(self.path, self.second, NOW, NOW)

    def test_terminal_fence_across_phase_and_unit_but_not_attempt(self):
        self.baseline()
        phase = dict(self.second, phase="restore", unit="bytes")
        state.record(self.path, phase, NOW)
        state.fence_attempt(self.path, receipt(self.first), NOW)
        for item in (self.second, phase, dict(phase, phase="verify")):
            result = state.record(self.path, item, NOW, milestone_percent=10)
            self.assertEqual(result["state"], "terminal_fenced")
            self.assertFalse(result["delivery_eligible"])
            self.assertEqual(result["preview"]["milestones_crossed"], [])
        result = state.record(self.path, dict(phase, attempt=2), NOW)
        self.assertEqual(result["state"], "recorded")
        self.assertEqual(state.inspect(self.path)["fenced_scopes"], 2)

    def test_terminal_before_first_observation_and_no_receipt_reuse(self):
        terminal = receipt(self.first)
        state.fence_attempt(self.path, terminal, NOW)
        self.assertEqual(state.record(self.path, self.first, NOW)["state"], "terminal_fenced")
        self.assertEqual(state.inspect(self.path)["scopes"], 0)
        with self.assertRaises(state.ProgressHold):
            state.fence_attempt(self.path, dict(terminal, attempt=2), NOW)

    def test_reported_full_count_never_creates_fence(self):
        result = state.record(self.path, dict(self.second, completed=100), NOW)
        self.assertTrue(result["preview"]["count_reached"])
        self.assertFalse(result["preview"]["terminal_confirmed"])
        self.assertEqual(state.inspect(self.path)["terminal_fences"], 0)

    def test_capacity_no_purge_and_inspect_no_creation(self):
        self.assertEqual(state.inspect(self.path)["state"], "not_initialized")
        self.assertFalse(self.path.exists())
        with patch.object(state, "MAX_SCOPES", 1), patch.object(state, "MAX_FENCES", 1):
            self.baseline()
            state.fence_attempt(self.path, receipt(self.first), NOW)
            with self.assertRaises(state.ProgressHold):
                state.record(self.path, dict(self.second, operation_id="other"), NOW)
            with self.assertRaises(state.ProgressHold):
                state.fence_attempt(self.path, receipt(self.first, attempt=2, receipt_id="second"), NOW)
            self.assertEqual(state.inspect(self.path)["state"], "review")
            self.assertEqual(state.inspect(self.path)["scopes"], 1)

    def test_unknown_version_or_insecure_mode_holds(self):
        state.record(self.path, self.first, NOW)
        self.path.chmod(0o644)
        self.assertEqual(state.inspect(self.path)["state"], "hold")
        with self.assertRaises(state.ProgressHold):
            state.record(self.path, self.second, NOW)
        self.path.chmod(0o600)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version=2")
            db.commit()
        self.assertEqual(state.inspect(self.path)["state"], "hold")
        with self.assertRaises(state.ProgressHold):
            state.record(self.path, self.second, NOW)

    def test_self_test(self):
        notify.progress_state_self_test()
