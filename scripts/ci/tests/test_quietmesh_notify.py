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
            self.assertFalse(notify.reconcile(state, sample, NOW + 59, sent.append))
            notify.reconcile(state, sample, NOW + 60, sent.append)
            self.assertEqual(len(sent), 1)
            self.assertFalse(notify.reconcile(state, sample, NOW + 60, sent.append))
            next_data = copy.deepcopy(data)
            next_data["phases"]["census_required"] = 0
            next_data["phases"]["capture_admission_required"] = 22
            notify.write_json(sample, next_data, 0o640)
            self.assertTrue(notify.reconcile(state, sample, NOW + 61, sent.append))
            self.assertIn("Census needed: 0", sent[-1]["body"])
            self.assertIn("No capture or release authorized", sent[-1]["body"])
            self.assertTrue(notify.reconcile(state, sample, NOW + 301, sent.append))
            self.assertIn("unavailable", sent[-1]["body"])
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
            notify.reconcile(state, sample, NOW, sent.append, legacy_send=sent.append)
            self.assertEqual(sent[0]["message"], "legacy pending")
            self.assertEqual(len(sent), 1)
            data["phases"]["historical_byte_match"] += 1
            data["phases"]["census_required"] -= 1
            notify.write_json(sample, data, 0o640)
            with self.assertRaises(OSError):
                notify.reconcile(state, sample, NOW, lambda _: (_ for _ in ()).throw(OSError()), policy="debug")
            pending = notify.read_json(state)["pending"]["presentation"]
            notify.reconcile(state, sample, NOW + 60, sent.append, "verbose")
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
            self.assertIn("+2 since last delivered status", sent[-1]["body"])
            self.assertEqual(notify.read_json(state)["last_sent_at"], later)
            self.assertEqual(len(sent), 2)
            data["jobs"]["pve"]["hold"] = 1
            notify.write_json(sample, data, 0o640)
            self.assertTrue(notify.reconcile(state, sample, later + 1, sent.append, policy="quiet"))
            self.assertEqual(sent[-1]["severity"], "warning")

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
        error = notify.gotify.urllib.error.HTTPError("https://secret", 401, "secret", {}, None)
        self.assertEqual(notify.safe_failure(error), "HTTP failure (status=401)")
        self.assertEqual(notify.safe_failure(TimeoutError("secret")), "operation timed out")

    def test_opaque_token_header(self):
        # Synthetic credential with punctuation; never use actual credentials.
        token = "A+example.token!~$%&=/-_"
        with patch.object(notify.gotify.urllib.request, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            notify.gotify.deliver("https://gotify.example", token, {"title": "fixture", "message": "body", "priority": 4})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("X-gotify-key"), token)
            self.assertEqual(request.full_url, "https://gotify.example/message")

    def test_token_rejects_header_injection(self):
        for value in ("", "a b", "a\t", "a\r\nX-Injected: yes", "a\n",
                      "a\x00", "a\x7f", "a\u00e9", "a" * 1025, None):
            with self.subTest(value=repr(value)), self.assertRaises(notify.gotify.TokenFormatError):
                notify.gotify.validate_token(value)
        self.assertEqual(notify.gotify.validate_token("A"), "A")
        self.assertEqual(notify.safe_failure(notify.gotify.TokenFormatError("private")),
                         "invalid Gotify application token format")

    def test_endpoint_policy(self):
        self.assertEqual(notify.gotify.endpoint("https://gotify.example"), "https://gotify.example/message")
        for value in ("http://gotify.example:8080", "http://127.0.0.1:80",
                      "https://user:secret@example", "https://example?token=secret"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                notify.gotify.endpoint(value)
        with patch.object(notify.gotify.subprocess, "run") as run:
            run.return_value.stdout = b'[{"type":"local"}]'
            self.assertEqual(notify.gotify.endpoint("http://10.0.0.50:8080"),
                             "http://10.0.0.50:8080/message")
            run.return_value.stdout = b'[{"type":"unicast"}]'
            with self.assertRaises(ValueError):
                notify.gotify.endpoint("http://10.0.0.51:8080")

    def test_gotify_provider_wire_mapping_and_legacy_compatibility(self):
        provider = notify.gotify.GotifyProvider("https://fixture.invalid", "synthetic")
        with patch.object(notify.gotify, "deliver") as deliver:
            for severity, priority in (("debug", 1), ("info", 4), ("warning", 6),
                                       ("error", 8), ("critical", 10)):
                provider.send({"title": "Title", "body": "Body", "severity": severity})
                self.assertEqual(deliver.call_args.args[2],
                                 {"title": "Title", "message": "Body", "priority": priority})
            legacy = {"title": "QuietMesh recovery", "message": "legacy pending", "priority": 5}
            provider.send_legacy_sample(legacy)
            self.assertEqual(deliver.call_args.args[2], legacy)
            self.assertEqual(deliver.call_count, 6)

    def test_gotify_rejects_non_200_and_disables_redirect_proxy(self):
        provider = notify.gotify.GotifyProvider("https://fixture.invalid", "synthetic")
        with patch.object(notify.gotify.urllib.request, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 202
            with self.assertRaises(ValueError):
                provider.send({"title": "Title", "body": "Body", "severity": "info"})
            proxy, redirect = opener.call_args.args
            self.assertEqual(proxy.proxies, {})
            self.assertIsInstance(redirect, notify.gotify.NoRedirect)
            self.assertIsNone(redirect.redirect_request(None, None, 302, None, {}, "https://other.invalid"))
            self.assertEqual(opener.return_value.open.call_count, 1)
            self.assertEqual(opener.return_value.open.call_args.kwargs["timeout"], 10)



def admission_fixture():
    """Synthetic contract fixture based on the reported batch, never live evidence."""
    event = notify.test_event(NOW)
    event.update(
        source="fixture.recovery", type="recovery.admission", service="Recovery fixture",
        operation_id="fixture-ADMISSION04", correlation_id="fixture-recovery",
        headline="Admission complete (fixture)", summary="7 of 7 admissions accepted (synthetic).",
        verification="independently_verified",
        evidence=[{"source": "fixture.recovery", "reference": "synthetic-terminal-receipt"}],
    )
    return event


class ExplicitEventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue = self.root / "events.sqlite3"
        self.core = notify.core

    def test_explicit_terminal_requires_identity_evidence_and_valid_chronology(self):
        event = admission_fixture()
        self.assertEqual(self.core.load_event(self.core.validate(event).encode()), event)
        for key, value in (
            ("operation_id", ""), ("evidence", []), ("evidence", [{"source": "fixture", "reference": ""}]),
            ("state", "observed"), ("verification", "inferred"), ("kind", "progress"),
            ("occurred_at", "2099-01-01T00:00:00Z"), ("summary", "bad\nline"),
            ("action_required", True), ("event_id", "invalid"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.core.validate(dict(event, **{key: value}))
        with self.assertRaises(ValueError):
            self.core.load_event(b'{"schema":1,"schema":2}')
        with self.assertRaises(ValueError):
            self.core.load_event(b" " * (self.core.MAX_EVENT_BYTES + 1))

    def test_terminal_dedup_and_identity_conflict(self):
        event = admission_fixture()
        self.assertTrue(self.core.enqueue(self.queue, event, NOW))
        self.assertFalse(self.core.enqueue(self.queue, event, NOW, "json"))
        with self.assertRaises(self.core.EventConflict):
            self.core.enqueue(self.queue, dict(event, summary="different"), NOW)
        sent = []
        self.assertEqual(self.core.dispatch_one(self.queue, NOW, sent.append), "accepted")
        self.assertIn("7 of 7", sent[0]["body"])
        self.assertNotIn("synthetic-terminal-receipt", sent[0]["body"])
        self.assertFalse(self.core.enqueue(self.queue, event, NOW))
        self.assertEqual(self.core.dispatch_one(self.queue, NOW, sent.append), "empty")
        self.assertEqual(self.core.inspect(self.queue)["accepted"], 1)

    def test_same_operation_different_events_and_priority(self):
        import uuid
        first = admission_fixture()
        second = dict(first, event_id=str(uuid.uuid4()), kind="hold", state="held",
                      severity="critical", headline="Hold", action_required=True, action="Review")
        self.core.enqueue(self.queue, first, NOW)
        self.core.enqueue(self.queue, second, NOW)
        sent = []
        self.core.dispatch_one(self.queue, NOW, sent.append)
        self.core.dispatch_one(self.queue, NOW, sent.append)
        self.assertEqual([item["severity"] for item in sent], ["critical", "info"])

    def test_backoff_exhaustion_and_operator_retry(self):
        event = admission_fixture()
        self.core.enqueue(self.queue, event, NOW, "json")
        def fail(_):
            raise OSError("synthetic provider failure")
        current = NOW
        for attempt in range(self.core.MAX_ATTEMPTS):
            with self.assertRaises(OSError):
                self.core.dispatch_one(self.queue, current, fail)
            if attempt < self.core.MAX_ATTEMPTS - 1:
                self.assertEqual(self.core.dispatch_one(self.queue, current + 1, fail), "waiting")
            current += min(900, 60 * 2 ** attempt)
        self.assertEqual(self.core.inspect(self.queue)["exhausted"], 1)
        self.assertEqual(self.core.inspect(self.queue)["exhausted_event_ids"], [event["event_id"]])
        self.assertFalse(self.core.enqueue(self.queue, event, current))
        self.core.retry_exhausted(self.queue, event["event_id"], current)
        sent = []
        self.core.dispatch_one(self.queue, current, sent.append)
        self.assertEqual(json.loads(sent[0]["body"]), event)
        self.assertEqual(self.core.inspect(self.queue)["exhausted"], 0)

    def test_failed_event_does_not_block_another_after_restart(self):
        import uuid
        first = admission_fixture()
        self.core.enqueue(self.queue, first, NOW, "json")
        with self.assertRaises(OSError):
            self.core.dispatch_one(self.queue, NOW, lambda _: (_ for _ in ()).throw(OSError()))
        second = dict(first, event_id=str(uuid.uuid4()), operation_id="other-operation")
        self.core.enqueue(self.queue, second, NOW + 1)
        sent = []
        self.core.dispatch_one(self.queue, NOW + 1, sent.append)
        self.assertIn("other-operation", sent[0]["body"])
        self.core.dispatch_one(self.queue, NOW + 60, sent.append)
        self.assertEqual(json.loads(sent[1]["body"]), first)

    def test_urgent_before_legacy_even_in_quiet_mode(self):
        sample, state, creds = self.root / "sample", self.root / "state", self.root / "creds"
        creds.mkdir()
        (creds / "origin").write_text("https://example.invalid")
        (creds / "token").write_text("synthetic")
        self.core.enqueue(self.queue, admission_fixture(), NOW)
        with (
            patch.object(notify, "EVENTS", self.queue),
            patch.object(notify, "STATE", state),
            patch.object(notify, "SAMPLE", sample),
            patch.object(notify, "now", return_value=NOW),
            patch.dict(notify.os.environ, {"CREDENTIALS_DIRECTORY": str(creds)}),
            patch.object(notify.gotify, "deliver") as deliver,
            patch.object(notify, "reconcile") as reconcile,
        ):
            notify.sender(policy="quiet")
            self.assertIn("7 of 7", deliver.call_args.args[2]["message"])
            reconcile.assert_not_called()

    def test_alternate_provider_cycle_needs_no_gotify_credentials(self):
        state, sample = self.root / "state", self.root / "sample"
        self.core.enqueue(self.queue, admission_fixture(), NOW)
        class MemoryProvider:
            def __init__(self):
                self.accepted = []

            def send(self, presentation):
                self.accepted.append(presentation)

        provider = MemoryProvider()
        with (
            patch.object(notify, "EVENTS", self.queue),
            patch.object(notify, "STATE", state),
            patch.object(notify, "SAMPLE", sample),
            patch.object(notify, "now", return_value=NOW),
            patch.dict(notify.os.environ, {}, clear=True),
            patch.object(notify.gotify, "deliver") as deliver,
            patch.object(notify, "reconcile") as reconcile,
        ):
            notify.delivery_cycle(provider, lambda _: self.fail("legacy path reached"), policy="quiet")
            self.assertEqual(len(provider.accepted), 1)
            self.assertIn("7 of 7", provider.accepted[0]["body"])
            self.assertEqual(set(provider.accepted[0]), {"title", "body", "severity"})
            deliver.assert_not_called()
            reconcile.assert_not_called()
        self.assertEqual(self.core.inspect(self.queue)["accepted"], 1)

    def test_alternate_provider_cycle_delivers_sample_without_legacy_callback(self):
        state, sample = self.root / "state", self.root / "sample"
        notify.write_json(sample, notify.projection(raw(), NOW), 0o640)
        class MemoryProvider:
            def __init__(self):
                self.accepted = []

            def send(self, presentation):
                self.accepted.append(presentation)

        provider = MemoryProvider()
        with (
            patch.object(notify, "EVENTS", self.queue),
            patch.object(notify, "STATE", state),
            patch.object(notify, "SAMPLE", sample),
            patch.object(notify, "now", return_value=NOW),
            patch.dict(notify.os.environ, {}, clear=True),
            patch.object(notify.gotify, "deliver") as deliver,
        ):
            notify.delivery_cycle(provider)
            self.assertEqual(len(provider.accepted), 1)
            self.assertIn("Census needed", provider.accepted[0]["body"])
            self.assertEqual(set(provider.accepted[0]), {"title", "body", "severity"})
            self.assertIsNone(notify.read_json(state)["pending"])
            self.assertFalse(self.queue.exists())
            deliver.assert_not_called()

    def test_rollback_requires_inactive_timer_and_sender(self):
        with patch.object(notify.subprocess, "run") as run:
            run.return_value.stdout = "active\n"
            with self.assertRaises(ValueError):
                notify.require_sender_paused()
            self.assertEqual(run.call_count, 1)
            run.reset_mock()
            run.side_effect = [type("Result", (), {"stdout": "inactive\n"})(),
                               type("Result", (), {"stdout": "activating\n"})()]
            with self.assertRaises(ValueError):
                notify.require_sender_paused()
            self.assertEqual(run.call_count, 2)
            run.side_effect = None
            run.return_value.stdout = "inactive\n"
            notify.require_sender_paused()

    def test_gotify_failed_acceptance_preserves_explicit_retry_budget(self):
        self.core.enqueue(self.queue, admission_fixture(), NOW)
        provider = notify.gotify.GotifyProvider("https://fixture.invalid", "synthetic")
        with patch.object(notify.gotify.urllib.request, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 202
            with self.assertRaises(ValueError):
                self.core.dispatch_one(self.queue, NOW, provider.send)
            self.assertEqual(self.core.inspect(self.queue, NOW)["waiting"], 1)
            self.assertEqual(self.core.inspect(self.queue)["accepted"], 0)
            self.assertEqual(self.core.dispatch_one(self.queue, NOW + 59, provider.send), "waiting")
            response.status = 200
            self.assertEqual(self.core.dispatch_one(self.queue, NOW + 60, provider.send), "accepted")
            self.assertEqual(opener.return_value.open.call_count, 2)
            self.assertEqual(self.core.inspect(self.queue)["accepted"], 1)

    def test_stale_routine_superseded_and_diagnosis_readonly(self):
        sample, state = self.root / "sample", self.root / "state"
        data = notify.projection(raw(), NOW)
        notify.write_json(sample, data, 0o640)
        sent = []
        notify.reconcile(state, sample, NOW, sent.append)
        data["phases"]["admission_observed_recheck_required"] += 1
        data["phases"]["census_required"] -= 1
        notify.write_json(sample, data, 0o640)
        with self.assertRaises(OSError):
            notify.reconcile(state, sample, NOW + 1, lambda _: (_ for _ in ()).throw(OSError()), policy="debug")
        before = state.read_bytes()
        report = notify.diagnose(state, sample, self.queue, NOW + 400)
        self.assertEqual(report["feed"], "unavailable")
        self.assertEqual(report["status_decision"], "immediate")
        self.assertTrue(report["status_pending"])
        self.assertEqual(state.read_bytes(), before)
        self.assertFalse(self.queue.exists())
        notify.reconcile(state, sample, NOW + 400, sent.append)
        self.assertEqual(len(sent), 2)
        self.assertIn("unavailable", sent[-1]["body"])

    def test_aggregate_admission_change_is_not_terminal(self):
        data = notify.projection(raw(), NOW)
        before = notify.effective(data, NOW)
        data["phases"]["admission_observed_recheck_required"] += 7
        data["phases"]["census_required"] -= 7
        after = notify.effective(data, NOW)
        event = notify.notification_event(after, data, before, NOW)
        self.assertEqual(event["state"], "observed")
        self.assertFalse(event["extensions"]["quietmesh.recovery"]["job_completion_proven"])
        self.assertIn("admission receipts +7 observed", event["summary"])
        self.assertFalse(notify.should_notify(True, notify.important_transition(after, before), NOW, NOW, "normal"))

    def test_ledger_bound_and_emission_freshness(self):
        import uuid
        event = admission_fixture()
        with patch.object(self.core, "MAX_EVENTS", 1):
            self.core.enqueue(self.queue, event, NOW)
            with self.assertRaises(self.core.LedgerFull):
                self.core.enqueue(self.queue, dict(event, event_id=str(uuid.uuid4())), NOW)
        with self.assertRaises(ValueError):
            self.core.enqueue(self.queue, notify.test_event(NOW + 10), NOW)


if __name__ == "__main__":
    unittest.main()
