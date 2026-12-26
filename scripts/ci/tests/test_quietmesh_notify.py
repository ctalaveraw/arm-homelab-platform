"""No live host or Gotify access; test the notification contract."""

import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "recovery-notify.py"
SPEC = importlib.util.spec_from_file_location("notify", SCRIPT)
notify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(notify)
NOW = 1798271000
STAMP = "2026-12-26T07:43:00+00:00"


def raw():
    stamp = notify.dt.datetime.fromtimestamp(NOW - 30, notify.dt.timezone.utc).isoformat()
    return {
        "ok": True, "inventory_complete": True, "release_authorized": False,
        "vm_recoverability_proven": False, "atomic_cross_host_sample": False,
        "live": False, "plan_id": "a" * 64, "pve_observed_at": stamp,
        "pbs_observed_at": stamp, "total_queue": 54,
        "phases": {"census_required": 22, "historical_byte_match": 4,
                   "admission_observed_recheck_required": 28},
        "native_jobs": {"pve": {"state": "observed", "counts": {"accepted": 17}},
                        "pbs": {"state": "observed", "counts": {"accepted": 43}}},
        "admission_preview": {"all_fit": False, "execution_authorized": False},
        "private": "DO_NOT_EXPORT",
    }


class NotifyTests(unittest.TestCase):
    def test_projection_is_compact_and_does_not_authorize(self):
        value = notify.projection(raw(), NOW)
        self.assertEqual(value["phases"]["census_required"], 22)
        self.assertFalse(value["release_authorized"])
        self.assertNotIn("DO_NOT_EXPORT", json.dumps(value))
        self.assertEqual(notify.effective(value, NOW + 301), {"state": "unavailable"})

    def test_reject_incomplete_invalid_and_stale(self):
        for key, value in (("inventory_complete", False), ("release_authorized", True),
                           ("total_queue", 53), ("phases", {"unknown": 54}),
                           ("pve_observed_at", "2020-01-01T00:00:00Z")):
            with self.subTest(key=key):
                invalid = raw()
                invalid[key] = value
                with self.assertRaises(ValueError):
                    notify.projection(invalid, NOW)

    def test_dedupe_retry_and_transitions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample, state = root / "sample", root / "state"
            data = notify.projection(raw(), NOW)
            notify.write_json(sample, data, 0o640)
            sent = []
            with self.assertRaises(OSError):
                notify.reconcile(state, sample, NOW, lambda _: (_ for _ in ()).throw(OSError()))
            self.assertIsNotNone(notify.read_json(state)["pending"])
            notify.reconcile(state, sample, NOW, sent.append)
            self.assertEqual(len(sent), 1)
            self.assertFalse(notify.reconcile(state, sample, NOW, sent.append))
            next_data = copy.deepcopy(data)
            next_data["phases"]["census_required"] = 0
            next_data["phases"]["capture_admission_required"] = 22
            notify.write_json(sample, next_data, 0o640)
            self.assertTrue(notify.reconcile(state, sample, NOW, sent.append))
            self.assertIn("Census needed: 0", sent[-1]["message"])
            self.assertIn("No capture or release authorized", sent[-1]["message"])
            self.assertTrue(notify.reconcile(state, sample, NOW + 301, sent.append))
            self.assertIn("unavailable", sent[-1]["message"])
            self.assertFalse(notify.reconcile(state, sample, NOW + 302, sent.append))

    def test_profiles_and_delta(self):
        data = notify.projection(raw(), NOW)
        before = notify.effective(data, NOW)
        data["phases"]["historical_byte_match"] += 1
        data["phases"]["census_required"] -= 1
        value = notify.effective(data, NOW)
        event = notify.notification_event(value, data, before)
        self.assertEqual(event["schema"], "quietmesh.notification.v1")
        self.assertEqual(event["extensions"]["quietmesh.recovery"]["total_queue"], 54)
        self.assertFalse(event["extensions"]["quietmesh.recovery"]["release_authorized"])
        self.assertFalse(event["extensions"]["quietmesh.recovery"]["job_completion_proven"])
        concise = notify.render_event(event)
        self.assertIn("5/54 volumes historically byte-matched (+1", concise["message"])
        self.assertIn("not all fit", concise["message"])
        self.assertNotIn("plan_id", concise["message"])
        self.assertNotIn("DO_NOT_EXPORT", json.dumps(event))
        self.assertEqual(json.loads(notify.render_event(event, "json")["message"]), event)
        self.assertIn(event["extensions"]["quietmesh.recovery"]["plan_id"], notify.render_event(event, "verbose")["message"])
        self.assertEqual(concise["priority"], 4)
        with self.assertRaises(ValueError):
            notify.render_event(event, "unsupported")

    def test_attention_and_unavailable(self):
        data = notify.projection(raw(), NOW)
        data["jobs"]["pve"]["hold"] = 1
        event = notify.notification_event(notify.effective(data, NOW), data)
        self.assertEqual(event["headline"], "Attention")
        self.assertEqual(notify.render_event(event)["priority"], 6)
        self.assertIn("Historical native receipt holds: 1", notify.render_event(event)["message"])
        unavailable = notify.notification_event({"state": "unavailable"}, {})
        payload = notify.render_event(unavailable)
        self.assertIn("unavailable", payload["message"])
        self.assertNotIn("0/", payload["message"])
        self.assertNotIn("extensions", unavailable)
        self.assertEqual(payload["priority"], 6)

    def test_pending_upgrade_and_exact_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample, state = root / "sample", root / "state"
            data = notify.projection(raw(), NOW)
            value = notify.effective(data, NOW)
            notify.write_json(sample, data, 0o640)
            notify.write_json(state, {"last": None, "pending": {
                "message": "legacy pending", "value": value,
            }}, 0o600)
            sent = []
            notify.reconcile(state, sample, NOW, sent.append)
            self.assertEqual(sent[0]["message"], "legacy pending")
            self.assertEqual(len(sent), 1)
            data["phases"]["historical_byte_match"] += 1
            data["phases"]["census_required"] -= 1
            notify.write_json(sample, data, 0o640)
            with self.assertRaises(OSError):
                notify.reconcile(state, sample, NOW, lambda _: (_ for _ in ()).throw(OSError()), policy="debug")
            pending = notify.read_json(state)["pending"]["payload"]
            notify.reconcile(state, sample, NOW, sent.append, "verbose")
            self.assertEqual(sent[-1], pending)
            self.assertEqual(len(sent), 2)

    def test_cadence_and_independent_profile(self):
        policy = notify.should_notify
        self.assertFalse(policy(False, False, NOW, NOW - 1000, "debug"))
        self.assertFalse(policy(True, False, NOW, NOW - 899, "normal"))
        self.assertTrue(policy(True, False, NOW, NOW - 900, "normal"))
        self.assertFalse(policy(True, False, NOW, NOW - 1000, "quiet"))
        self.assertTrue(policy(True, True, NOW, NOW, "quiet"))
        self.assertTrue(policy(True, False, NOW, NOW, "debug"))
        with self.assertRaises(ValueError):
            policy(True, False, NOW, NOW, "invalid")

    def test_coalesces_progress_and_persists_cadence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample, state = root / "sample", root / "state"
            sent = []
            data = notify.projection(raw(), NOW)
            notify.write_json(sample, data, 0o640)
            self.assertTrue(notify.reconcile(state, sample, NOW, sent.append))
            for advance in (1, 2):
                data = notify.projection(raw(), NOW)
                data["phases"]["historical_byte_match"] += advance
                data["phases"]["census_required"] -= advance
                notify.write_json(sample, data, 0o640)
                self.assertFalse(notify.reconcile(state, sample, NOW + advance, sent.append, "verbose"))
            later = NOW + 900
            data["sampled_at"] = later
            for key in ("pve_observed_at", "pbs_observed_at"):
                data[key] = notify.dt.datetime.fromtimestamp(later, notify.dt.timezone.utc).isoformat()
            notify.write_json(sample, data, 0o640)
            self.assertTrue(notify.reconcile(state, sample, later, sent.append))
            self.assertIn("+2 since last delivered status", sent[-1]["message"])
            self.assertEqual(notify.read_json(state)["last_sent_at"], later)
            self.assertEqual(len(sent), 2)
            data["jobs"]["pve"]["hold"] = 1
            notify.write_json(sample, data, 0o640)
            self.assertTrue(notify.reconcile(state, sample, later + 1, sent.append, policy="quiet"))
            self.assertEqual(sent[-1]["priority"], 6)

    def test_capacity_and_generic_rendering(self):
        fixture = raw()
        fixture["capacity"] = {"observed_available_bytes": 157 * 2**30, "private": "secret"}
        fixture["admission_preview"].update(count=28, unreserved_above_buffer_bytes=2**30)
        data = notify.projection(fixture, NOW)
        value = notify.effective(data, NOW)
        event = notify.notification_event(value, data, current=NOW)
        self.assertIn("PBS free: 157.0 GiB", notify.render_event(event)["message"])
        self.assertNotIn("secret", json.dumps(event))
        self.assertEqual(event["source"], "quietmesh.recovery-observer")
        self.assertIsNotNone(event["event_id"])
        generic = {
            "service": "Android", "headline": "Battery low", "summary": "10% remaining",
            "severity": "warning", "observed_at": {},
            "action": "Connect charger",
        }
        self.assertIn("Connect charger", notify.render_event(generic)["message"])
        self.assertNotIn("recovery", notify.render_event(generic)["message"])
        next_value = copy.deepcopy(value)
        next_value["capacity"]["available_bytes"] += 1
        self.assertFalse(notify.meaningful_change(next_value, value))
        next_value["capacity"]["above_buffer_bytes"] = 0
        self.assertTrue(notify.important_transition(next_value, value))

    def test_error_diagnostics_are_redacted(self):
        self.assertEqual(notify.safe_failure(PermissionError(13, "secret", "/private/token")),
                         "filesystem permission denied")
        self.assertEqual(notify.safe_failure(OSError(5, "secret")), "I/O failure (errno=5)")
        self.assertEqual(notify.safe_failure(ValueError("secret")), "input or status validation failed")
        error = notify.urllib.error.HTTPError("https://secret", 401, "secret", {}, None)
        self.assertEqual(notify.safe_failure(error), "HTTP failure (status=401)")
        self.assertEqual(notify.safe_failure(TimeoutError("secret")), "operation timed out")

    def test_opaque_token_header(self):
        # Synthetic credential with punctuation; never use actual credentials.
        token = "A+example.token!~$%&=/-_"
        with patch.object(notify.urllib.request, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            notify.deliver("https://gotify.example", token, {"title": "fixture", "message": "body", "priority": 4})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("X-gotify-key"), token)
            self.assertEqual(request.full_url, "https://gotify.example/message")

    def test_token_rejects_header_injection(self):
        for value in ("", "a b", "a\t", "a\r\nX-Injected: yes", "a\n",
                      "a\x00", "a\x7f", "a\u00e9", "a" * 1025, None):
            with self.subTest(value=repr(value)), self.assertRaises(notify.TokenFormatError):
                notify.validate_token(value)
        self.assertEqual(notify.validate_token("A"), "A")
        self.assertEqual(notify.safe_failure(notify.TokenFormatError("private")),
                         "invalid Gotify application token format")

    def test_endpoint_policy(self):
        self.assertEqual(notify.endpoint("https://gotify.example"), "https://gotify.example/message")
        for value in ("http://gotify.example:8080", "http://127.0.0.1:80",
                      "https://user:secret@example", "https://example?token=secret"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                notify.endpoint(value)
        with patch.object(notify.subprocess, "run") as run:
            run.return_value.stdout = b'[{"type":"local"}]'
            self.assertEqual(notify.endpoint("http://10.0.0.50:8080"),
                             "http://10.0.0.50:8080/message")
            run.return_value.stdout = b'[{"type":"unicast"}]'
            with self.assertRaises(ValueError):
                notify.endpoint("http://10.0.0.51:8080")


if __name__ == "__main__":
    unittest.main()
