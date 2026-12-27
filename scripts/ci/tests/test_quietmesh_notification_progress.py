"""Portable progress observation and preview tests; no production source or sender."""
import json
import unittest
from pathlib import Path

from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify

progress = notify.progress


def observation(completed=10, sequence=1, instant=NOW - 60, **changes):
    value = {
        "schema": progress.SCHEMA, "source": "fixture.progress", "operation_id": "fixture-operation",
        "correlation_id": "fixture-correlation", "attempt": 1, "phase": "copy",
        "phase_label": "Copying", "sequence": sequence, "service": "Fixture",
        "subject": "Synthetic data", "state": "running", "unit": "items",
        "completed": completed, "total": 100, "observed_at": stamp(instant), "emitted_at": stamp(instant),
        "evidence": [{"source": "fixture.progress", "reference": "fixture evidence"}],
    }
    value.update(changes)
    return value


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.previous = observation()
        self.current = observation(30, 2, NOW)

    def evaluate(self, current=None, previous=None, accepted=None, **kwargs):
        return progress.evaluate(current or self.current, previous or self.previous,
                                 accepted or self.previous, NOW - 60, NOW, **kwargs)

    def test_rate_eta_and_milestone_against_last_accepted(self):
        adjacent = observation(25, 2, NOW - 30)
        current = observation(30, 3, NOW)
        result = self.evaluate(current=current, previous=adjacent, milestone_percent=10)
        self.assertAlmostEqual(result["recent_rate_per_second"], 5 / 30)
        self.assertEqual(result["estimated_remaining_seconds"], 420)
        self.assertEqual(result["milestones_crossed"], [20, 30])
        self.assertEqual(result["decision"], "milestone_eligible")
        self.assertFalse(result["delivery_eligible"])
        self.assertFalse(result["terminal_confirmed"])

    def test_unknown_total_and_unstable_denominator(self):
        previous = observation(total=None)
        current = observation(30, 2, NOW, total=None)
        result = self.evaluate(current, previous, previous, milestone_percent=10)
        self.assertIsNone(result["percent_floor"])
        self.assertIsNotNone(result["recent_rate_per_second"])
        self.assertIsNone(result["estimated_remaining_seconds"])
        self.assertEqual(result["milestones_crossed"], [])
        result = self.evaluate(dict(self.current, total=200), milestone_percent=10)
        self.assertEqual(result["adjacent_comparison"], "denominator_changed")
        self.assertIsNone(result["recent_rate_per_second"])
        self.assertEqual(result["milestones_crossed"], [])

    def test_changed_identity_never_infers_delta(self):
        for key, value in (("operation_id", "other"), ("correlation_id", "other"),
                           ("attempt", 2), ("source", "other.source"), ("phase", "restore"), ("unit", "bytes")):
            with self.subTest(key=key):
                result = self.evaluate(dict(self.current, **{key: value}), milestone_percent=10)
                self.assertEqual(result["adjacent_comparison"], "scope_changed")
                self.assertEqual(result["milestones_crossed"], [])
                self.assertIsNone(result["recent_rate_per_second"])

    def test_replay_conflict_regression_and_out_of_order(self):
        self.assertEqual(self.evaluate(self.previous)["decision"], "unchanged")
        for sample in (dict(self.previous, completed=11), observation(9, 2, NOW),
                       observation(30, 2, NOW - 61)):
            with self.subTest(sample=sample):
                report = self.evaluate(sample, milestone_percent=10)
                self.assertEqual(report["decision"], "hold_inconsistent_observation")
                self.assertIsNone(report["estimated_remaining_seconds"])
                self.assertEqual(report["milestones_crossed"], [])

    def test_stale_and_future_observations(self):
        old = observation(30, 2, NOW - 301)
        report = progress.evaluate(old, None, None, None, NOW, milestone_percent=10)
        self.assertEqual(report["decision"], "stale_observation")
        self.assertIsNone(report["estimated_remaining_seconds"])
        with self.assertRaises(ValueError):
            self.evaluate(observation(30, 2, NOW + 6))

    def test_rate_window_and_paused_state(self):
        for sample in (observation(30, 2, NOW - 40), dict(self.current, state="paused"),
                       observation(10, 2, NOW)):
            report = self.evaluate(sample, milestone_percent=10)
            self.assertIsNone(report["recent_rate_per_second"])
            self.assertIsNone(report["estimated_remaining_seconds"])
        previous = observation(10, 1, NOW - 1801)
        report = progress.evaluate(self.current, previous, None, None, NOW)
        self.assertIsNone(report["recent_rate_per_second"])

    def test_count_reached_is_never_terminal_and_quiet_suppresses(self):
        report = self.evaluate(dict(self.current, completed=100), milestone_percent=10)
        self.assertTrue(report["count_reached"])
        self.assertFalse(report["terminal_confirmed"])
        self.assertIsNone(report["estimated_remaining_seconds"])
        self.assertIn("awaiting terminal evidence", progress.render_preview(report)["body"])
        quiet = self.evaluate(delivery_policy="quiet", milestone_percent=10)
        self.assertEqual(quiet["decision"], "routine_suppressed")
        self.assertEqual(quiet["milestones_crossed"], [20, 30])

    def test_routine_cadence_and_timestamp_only(self):
        result = self.evaluate()
        self.assertEqual(result["decision"], "routine_suppressed")
        unchanged = self.evaluate(observation(10, 2, NOW), delivery_policy="debug")
        self.assertEqual(unchanged["decision"], "unchanged")
        first = progress.evaluate(self.current, None, None, None, NOW)
        self.assertEqual(first["decision"], "routine_eligible")

    def test_preview_schema_and_human_rendering(self):
        schema = json.loads((Path(__file__).resolve().parents[3] /
                             "schemas/notification-progress-v1.json").read_text())
        self.assertEqual(set(schema["required"]), progress.FIELDS)
        self.assertEqual(schema["properties"]["schema"]["const"], progress.SCHEMA)
        report = self.evaluate(milestone_percent=10)
        human = progress.render_preview(report)["body"]
        self.assertIn("30 / 100 items", human)
        self.assertIn("Estimated remaining", human)
        self.assertNotIn("fixture-operation", human)
        self.assertNotIn("fixture evidence", human)
        self.assertEqual(json.loads(progress.render_preview(report, "json")["body"]), report)

    def test_validation_and_duplicate_request(self):
        for changes in ({"completed": True}, {"completed": 101}, {"total": 0}, {"sequence": 0},
                        {"state": "completed"}, {"evidence": []}, {"unit": "percent"},
                        {"subject": "bad\ntext"}, {"emitted_at": stamp(NOW - 100)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                progress.validate(dict(self.current, **changes))
        with self.assertRaises(ValueError):
            progress.load_request(b'{"observation":{},"observation":{}}')
        with self.assertRaises(ValueError):
            progress.load_request(b"x" * (progress.MAX_REQUEST_BYTES + 1))

    def test_self_test(self):
        progress.self_test()
