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
            db.execute("PRAGMA user_version=99")
            db.commit()
        self.assertEqual(state.inspect(self.path)["state"], "hold")
        with self.assertRaises(state.ProgressHold):
            state.record(self.path, self.second, NOW)

    def test_pending_coalesces_without_resetting_retry(self):
        self.baseline()
        self.assertEqual(state.queue(self.path, self.second, NOW, milestone_percent=10)["pending"], "queued")
        first = state.claim(self.path, NOW, milestone_percent=10)
        self.assertEqual(first["attempt"], 1)
        self.assertFalse(first["delivery_eligible"])
        newer = observation(40, 3, NOW + 10)
        self.assertEqual(state.queue(self.path, newer, NOW + 10, milestone_percent=10)["state"], "claim_active")
        self.assertIsNone(state.claim(self.path, NOW + 10, milestone_percent=10))
        self.assertFalse(state.settle(self.path, self.second, first["token"], NOW + 10, False))
        state.queue(self.path, newer, NOW + 10, milestone_percent=10)
        self.assertIsNone(state.claim(self.path, NOW + 59, milestone_percent=10))
        second = state.claim(self.path, NOW + 60, milestone_percent=10)
        self.assertEqual(second["observation"], newer)
        self.assertEqual(second["attempt"], 2)
        self.assertIn("40%", second["presentation"]["body"])
        with self.assertRaises(state.ProgressHold):
            state.settle(self.path, newer, first["token"], NOW + 61, True)
        self.assertTrue(state.settle(self.path, newer, second["token"], NOW + 61, True))
        self.assertEqual(state.inspect(self.path)["pending_scopes"], 0)
        self.assertEqual(state.record(self.path, newer, NOW + 62)["preview"]["decision"], "unchanged")

    def test_claim_expiry_and_exhaustion_survive_replacement(self):
        state.queue(self.path, self.first, NOW)
        claim = state.claim(self.path, NOW)
        with self.assertRaises(state.ProgressHold):
            state.settle(self.path, self.first, claim["token"], NOW + 30, True)
        for number, elapsed in enumerate((60, 180, 420), 2):
            item = observation(10 + number, number, NOW + elapsed)
            state.queue(self.path, item, NOW + elapsed)
            claim = state.claim(self.path, NOW + elapsed)
            self.assertEqual(claim["attempt"], number)
        newest = observation(25, 5, NOW + 900)
        self.assertEqual(state.queue(self.path, newest, NOW + 900)["pending"], "exhausted")
        self.assertIsNone(state.claim(self.path, NOW + 900))
        self.assertEqual(state.inspect(self.path)["exhausted_scopes"], 1)

    def test_stale_quiet_and_terminal_fence_skip_without_blocking_other_scope(self):
        self.assertIsNone(state.claim(self.path, NOW))
        self.assertFalse(self.path.exists())
        state.queue(self.path, self.first, NOW)
        self.assertIsNone(state.claim(self.path, NOW, delivery_policy="quiet"))
        self.assertIsNone(state.claim(self.path, NOW + 301))
        fresh = observation(30, 2, NOW + 301)
        state.queue(self.path, fresh, NOW + 301)
        state.fence_attempt(self.path, receipt(self.first), NOW + 301)
        other = dict(fresh, operation_id="other")
        state.queue(self.path, other, NOW + 301)
        claim = state.claim(self.path, NOW + 301)
        self.assertEqual(claim["observation"], other)
        self.assertEqual(state.inspect(self.path)["fenced_pending_scopes"], 1)

    def test_fence_after_claim_cannot_ack_or_retry(self):
        state.queue(self.path, self.first, NOW)
        claim = state.claim(self.path, NOW)
        state.fence_attempt(self.path, receipt(self.first), NOW)
        with self.assertRaises(state.ProgressHold):
            state.settle(self.path, self.first, claim["token"], NOW + 1, True)
        self.assertIsNone(state.claim(self.path, NOW + 60))

    def test_direct_ack_cannot_bypass_pending_claim(self):
        state.queue(self.path, self.first, NOW)
        with self.assertRaises(state.ProgressHold):
            state.record_acceptance(self.path, self.first, NOW, NOW)

    def test_superseded_pending_cannot_claim_even_after_quiet_changes(self):
        state.queue(self.path, self.first, NOW)
        state.queue(self.path, self.second, NOW, delivery_policy="quiet")
        self.assertIsNone(state.claim(self.path, NOW))
        state.queue(self.path, self.second, NOW)
        self.assertEqual(state.claim(self.path, NOW)["observation"], self.second)

    def test_additive_v1_migration_preserves_baseline_and_fence(self):
        self.baseline()
        state.fence_attempt(self.path, receipt(dict(self.first, operation_id="other")), NOW)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE retirements")
            db.execute("DROP TABLE pending")
            db.execute("PRAGMA user_version=1")
            db.commit()
        before = self.path.read_bytes()
        self.assertEqual(state.inspect(self.path)["state"], "legacy")
        self.assertEqual(self.path.read_bytes(), before)
        state.queue(self.path, self.second, NOW, milestone_percent=10)
        self.assertEqual(state.claim(self.path, NOW, milestone_percent=10)["observation"], self.second)
        self.assertEqual(state.inspect(self.path)["terminal_fences"], 1)
        self.assertEqual(state.inspect(self.path)["state"], "ready")

    def test_queue_rolls_back_observation_on_pending_failure(self):
        self.baseline()
        original = state.record_in_transaction

        def interrupted(*args):
            original(*args)
            raise RuntimeError("fixture interruption before pending admission")

        with patch.object(state, "record_in_transaction", side_effect=interrupted), self.assertRaises(RuntimeError):
            state.queue(self.path, self.second, NOW, milestone_percent=10)
        self.assertEqual(state.record(self.path, self.first, NOW)["state"], "replayed")
        self.assertEqual(state.inspect(self.path)["pending_scopes"], 0)
        self.assertEqual(state.queue(self.path, self.second, NOW, milestone_percent=10)["pending"], "queued")

    def retirement(self, item, receipt_id="fixture-retirement", when=NOW):
        return {**{field: item[field] for field in notify.progress.IDENTITY},
                "sequence": item["sequence"], "observation_sha256": state.observation_digest(item),
                "receipt_id": receipt_id, "occurred_at": stamp(when)}

    def test_retire_exact_scope_and_preserve_other_phases(self):
        state.queue(self.path, self.first, NOW)
        phase = dict(self.first, phase="verify")
        state.queue(self.path, phase, NOW)
        receipt = self.retirement(self.first)
        self.assertTrue(state.retire_scope(self.path, receipt, NOW))
        self.assertFalse(state.retire_scope(self.path, receipt, NOW + 1))
        self.assertEqual(state.queue(self.path, self.second, NOW)["state"], "phase_retired")
        self.assertEqual(state.claim(self.path, NOW)["observation"], phase)
        self.assertEqual(state.inspect(self.path)["retired_pending_scopes"], 1)
        self.assertEqual(state.inspect(self.path)["terminal_fences"], 0)
        self.assertEqual(state.queue(self.path, dict(self.second, attempt=2), NOW)["state"], "recorded")

    def test_retirement_requires_exact_latest_and_immutable_receipt(self):
        state.queue(self.path, self.first, NOW)
        state.queue(self.path, self.second, NOW)
        for receipt in (self.retirement(self.first),
                        dict(self.retirement(self.second), observation_sha256="0" * 64),
                        self.retirement(dict(self.second, phase="unknown"))):
            with self.assertRaises(state.ProgressHold):
                state.retire_scope(self.path, receipt, NOW)
        receipt = self.retirement(self.second)
        self.assertTrue(state.retire_scope(self.path, receipt, NOW))
        with self.assertRaises(state.ProgressHold):
            state.retire_scope(self.path, dict(receipt, receipt_id="different"), NOW)
        other = dict(self.second, phase="verify")
        state.queue(self.path, other, NOW)
        with self.assertRaises(state.ProgressHold):
            state.retire_scope(self.path, self.retirement(other), NOW)
        self.assertEqual(state.inspect(self.path)["retired_scopes"], 1)

    def test_retirement_blocks_claim_settlement_without_resetting_budget(self):
        state.queue(self.path, self.first, NOW)
        claim = state.claim(self.path, NOW)
        state.retire_scope(self.path, self.retirement(self.first), NOW + 1)
        with self.assertRaises(state.ProgressHold):
            state.settle(self.path, self.first, claim["token"], NOW + 1, True)
        self.assertIsNone(state.claim(self.path, NOW + 60))
        self.assertEqual(state.inspect(self.path)["retired_pending_scopes"], 1)

    def test_v2_migration_preserves_pending_claim(self):
        state.queue(self.path, self.first, NOW)
        claim = state.claim(self.path, NOW)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE retirements")
            db.execute("PRAGMA user_version=2")
            db.commit()
        before = self.path.read_bytes()
        self.assertEqual(state.inspect(self.path)["state"], "legacy")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(state.settle(self.path, self.first, claim["token"], NOW + 1, True))
        self.assertEqual(state.inspect(self.path)["state"], "ready")

    def test_serialized_dispatch_persists_claim_before_provider_and_accepts(self):
        self.baseline()
        state.queue(self.path, self.second, NOW, milestone_percent=10)
        sent = []

        def provider(presentation):
            with closing(sqlite3.connect(self.path, timeout=0)) as competing:
                row = competing.execute("SELECT attempts,token FROM pending").fetchone()
                self.assertEqual(row[0], 1)
                self.assertIsNotNone(row[1])
                with self.assertRaises(sqlite3.OperationalError):
                    competing.execute("BEGIN IMMEDIATE")
            sent.append(presentation)

        result = state.dispatch_one(self.path, provider, lambda: NOW, lambda: 100,
                                    milestone_percent=10)
        self.assertEqual(result, "accepted")
        self.assertEqual(len(sent), 1)
        self.assertIn("30%", sent[0]["body"])
        self.assertEqual(state.inspect(self.path)["pending_scopes"], 0)
        self.assertEqual(state.record(self.path, self.second, NOW)["preview"]["decision"], "unchanged")

    def test_dispatch_fence_between_claim_and_transport(self):
        state.queue(self.path, self.first, NOW)
        original = state.claim

        def claim_then_fence(*args):
            result = original(*args)
            state.fence_attempt(self.path, receipt(self.first), NOW)
            return result

        sent = []
        with patch.object(state, "claim", side_effect=claim_then_fence):
            self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW, lambda: 100),
                             "claim_suppressed")
        self.assertEqual(sent, [])
        self.assertEqual(state.inspect(self.path)["fenced_pending_scopes"], 1)

    def test_dispatch_retirement_between_claim_and_transport(self):
        state.queue(self.path, self.first, NOW)
        original = state.claim

        def claim_then_retire(*args):
            result = original(*args)
            state.retire_scope(self.path, self.retirement(self.first), NOW)
            return result

        sent = []
        with patch.object(state, "claim", side_effect=claim_then_retire):
            self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW, lambda: 100),
                             "claim_suppressed")
        self.assertEqual(sent, [])

    def test_ambiguous_provider_failure_retries_after_backoff(self):
        state.queue(self.path, self.first, NOW)
        sent = []

        def fail(presentation):
            sent.append(presentation)
            raise TimeoutError("private fixture")

        self.assertEqual(state.dispatch_one(self.path, fail, lambda: NOW, lambda: 100),
                         "provider_outcome_unknown")
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW + 59, lambda: 100),
                         "no_ready")
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW + 60, lambda: 100),
                         "accepted")
        self.assertEqual(sent[0], sent[1])

    def test_dispatch_late_return_never_accepts_and_clock_rollback_holds(self):
        state.queue(self.path, self.first, NOW)
        sent = []
        wall = iter((NOW, NOW, NOW + 1))
        mono = iter((100, 100, 130))
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: next(wall), lambda: next(mono)),
                         "provider_outcome_unknown")
        self.assertEqual(state.inspect(self.path)["pending_scopes"], 1)
        wall = iter((NOW + 60, NOW + 59))
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: next(wall), lambda: 100),
                         "claim_window_insufficient")
        self.assertEqual(len(sent), 1)

    def test_dispatch_unsafe_start_window_no_send(self):
        state.queue(self.path, self.first, NOW)
        sent = []
        wall = iter((NOW, NOW + 11))
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: next(wall), lambda: 100),
                         "claim_window_insufficient")
        self.assertEqual(sent, [])

    def test_dispatch_rechecks_freshness_and_provider_contract(self):
        near_expiry = observation(10, 1, NOW - 299)
        state.queue(self.path, near_expiry, NOW)
        sent = []
        wall = iter((NOW, NOW + 2))
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: next(wall), lambda: 100),
                         "claim_suppressed")
        self.assertEqual(sent, [])
        state.queue(self.path, self.second, NOW + 60)
        self.assertEqual(state.dispatch_one(self.path, lambda _: True, lambda: NOW + 60, lambda: 100),
                         "provider_outcome_unknown")
        self.assertEqual(state.inspect(self.path)["pending_scopes"], 1)

    def test_dispatch_post_acceptance_commit_failure_keeps_retry_claim(self):
        state.queue(self.path, self.first, NOW)
        sent = []
        original = state.accept_in_transaction

        def interrupted(*args):
            original(*args)
            raise OSError("fixture interruption before commit")

        with patch.object(state, "accept_in_transaction", side_effect=interrupted), self.assertRaises(OSError):
            state.dispatch_one(self.path, sent.append, lambda: NOW, lambda: 100)
        self.assertEqual(state.inspect(self.path)["pending_scopes"], 1)
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW + 60, lambda: 100), "accepted")
        self.assertEqual(len(sent), 2)

    def test_dispatch_no_state_creation_or_quiet_send(self):
        sent = []
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW, lambda: 100), "no_ready")
        self.assertFalse(self.path.exists())
        self.assertFalse(state.dispatch_readiness(state.inspect(self.path))["activation_authorized"])
        state.queue(self.path, self.first, NOW)
        self.assertEqual(state.dispatch_one(self.path, sent.append, lambda: NOW, lambda: 100,
                                            delivery_policy="quiet"), "no_ready")
        self.assertEqual(sent, [])

    def test_self_test(self):
        notify.progress_state_self_test()
