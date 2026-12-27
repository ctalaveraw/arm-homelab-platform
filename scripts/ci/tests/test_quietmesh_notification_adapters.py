"""Offline adapter, portable packaging and cutover tests; never access network."""
# ruff: noqa: I001
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from test_quietmesh_notify import NOW, notify

import notification_adapters as adapters
import notification_portable as portable


PRESENTATION = {"title": "Fixture", "body": "Synthetic ✓", "severity": "warning"}


def snapshot():
    return {"explicit_events": {"initialized": True, "pending": 0, "exhausted": 0},
            "status_state": "initialized", "status_pending": False,
            "status_pending_format": None, "status_exhausted": False, "status_retry_attempts": 0,
            "progress_state_inventory": {"state": "ready", "pending_scopes": 0, "exhausted_scopes": 0,
                                         "fenced_pending_scopes": 0, "retired_pending_scopes": 0}}


class AdapterTests(unittest.TestCase):
    def test_wire_mappings_and_priority(self):
        self.assertEqual(adapters.payload("webhook", PRESENTATION), adapters.envelope(PRESENTATION))
        for severity, priority in adapters.PRIORITIES.items():
            self.assertEqual(adapters.payload("ntfy", {**PRESENTATION, "severity": severity}, "fixture"),
                             {"topic": "fixture", "title": "Fixture", "message": "Synthetic ✓",
                              "priority": priority})

    def test_endpoint_credential_and_topic_guards(self):
        for endpoint in ("http://example.invalid", "https://a:b@example.invalid/",
                         "https://example.invalid/?secret=1", "https://example.invalid/#x",
                         "https://example.invalid:0", "https://example.invalid:99999",
                         "https://example.invalid/\n", "https://ex%61mple.invalid/",
                         "https://example.invalid\\@bad.invalid/"):
            with self.subTest(endpoint=endpoint), self.assertRaises(adapters.AdapterHold):
                adapters.HTTPSProvider("webhook", endpoint, "private")
        for token in ("", "a\rb", "a b", "a\nb", "x" * 1025):
            with self.assertRaises(adapters.AdapterHold):
                adapters.HTTPSProvider("webhook", "https://example.invalid", token)
        for topic in ("", "a/b", "a?b", "a b"):
            with self.assertRaises(adapters.AdapterHold):
                adapters.HTTPSProvider("ntfy", "https://example.invalid", "private", topic=topic)
        with self.assertRaises(adapters.AdapterHold):
            adapters.HTTPSProvider("ntfy", "https://example.invalid/topic", "private", topic="fixture")

    def test_https_request_uses_verified_default_tls_no_proxy_or_redirect(self):
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status = 200
        with patch.object(adapters.urllib.request, "build_opener", return_value=opener) as build:
            adapters.https_send("ntfy", "https://example.invalid", "fixture-token", PRESENTATION, "fixture")
        proxy, redirect = build.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirect.redirect_request(None, None, 302, None, None, None))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-token")
        self.assertEqual(json.loads(request.data), adapters.payload("ntfy", PRESENTATION, "fixture"))
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 10)
        response.status = 204
        with patch.object(adapters.urllib.request, "build_opener", return_value=opener):
            adapters.https_send("webhook", "https://example.invalid/hooks/one", "fixture-token", PRESENTATION)
            with self.assertRaises(adapters.AdapterHold):
                adapters.https_send("ntfy", "https://example.invalid", "fixture-token", PRESENTATION, "fixture")
        response.status = 302
        with patch.object(adapters.urllib.request, "build_opener", return_value=opener), \
                self.assertRaises(adapters.AdapterHold):
            adapters.https_send("webhook", "https://example.invalid/hooks/one", "fixture-token", PRESENTATION)

    def test_bounded_worker_secret_only_stdin_and_unknown_outcome(self):
        provider = adapters.HTTPSProvider("webhook", "https://example.invalid/hook", "fixture-secret")
        with patch.object(adapters.subprocess, "run", return_value=MagicMock(returncode=0)) as run:
            self.assertIsNone(provider.send(PRESENTATION))
        args, kwargs = run.call_args
        self.assertNotIn("fixture-secret", str(args))
        self.assertNotIn("example.invalid", str(args))
        self.assertEqual(json.loads(kwargs["input"])["token"], "fixture-secret")
        self.assertEqual(kwargs["timeout"], 15)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        with patch.object(adapters.subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 15)) as run:
            with self.assertRaisesRegex(adapters.OutcomeUnknown, "outcome unknown"):
                provider.send(PRESENTATION)
            self.assertEqual(run.call_count, 1)
        with patch.object(adapters.subprocess, "run", return_value=MagicMock(returncode=1)), \
                self.assertRaises(adapters.OutcomeUnknown):
            provider.send(PRESENTATION)
        with patch.object(adapters.subprocess, "run") as run, self.assertRaises(adapters.AdapterHold):
            provider.send({**PRESENTATION, "body": "x" * adapters.MAX_BYTES})
        run.assert_not_called()

    def test_real_ledger_owns_retry_with_new_provider(self):
        with tempfile.TemporaryDirectory() as name:
            ledger = Path(name) / "ledger.sqlite3"
            event = portable.fixture()
            self.assertTrue(notify.core.enqueue(ledger, event, NOW, "json"))
            provider = adapters.HTTPSProvider("ntfy", "https://example.invalid", "private", topic="fixture")
            with patch.object(adapters, "worker_run", side_effect=adapters.OutcomeUnknown("fixture")), \
                    self.assertRaises(adapters.OutcomeUnknown):
                notify.core.dispatch_one(ledger, NOW, provider.send)
            self.assertEqual(notify.core.inspect(ledger)["pending"], 1)
            with patch.object(adapters, "worker_run") as worker:
                self.assertEqual(notify.core.dispatch_one(ledger, NOW + 59, provider.send), "waiting")
                worker.assert_not_called()
                self.assertEqual(notify.core.dispatch_one(ledger, NOW + 60, provider.send), "accepted")
                worker.assert_called_once()
            self.assertEqual(notify.core.inspect(ledger)["accepted"], 1)

    @unittest.skipUnless(os.name == "posix", "POSIX private log")
    def test_local_log_real_worker_capacity_and_private_files(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            provider = adapters.LocalLogProvider(root)
            self.assertIsNone(provider.send(PRESENTATION))
            paths = list(root.iterdir())
            self.assertEqual(len(paths), 1)
            self.assertEqual(paths[0].stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(paths[0].read_bytes()), adapters.envelope(PRESENTATION))
            # A separate attempt is not an exactly-once event-ID guarantee.
            provider.send(PRESENTATION)
            self.assertEqual(len(list(root.iterdir())), 2)
            with patch.object(adapters, "MAX_LOCAL_RECORDS", 2), self.assertRaises(adapters.AdapterHold):
                adapters.local_send(root, PRESENTATION)
            self.assertEqual(len(list(root.iterdir())), 2)

    @unittest.skipUnless(os.name == "posix", "POSIX private log")
    def test_local_log_rejects_unsafe_directory_or_entries(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            target = root / "private"
            target.mkdir(mode=0o700)
            (root / "alias").symlink_to(target, target_is_directory=True)
            with self.assertRaises(adapters.AdapterHold):
                adapters.local_send(root / "alias", PRESENTATION)
            target.chmod(0o755)
            with self.assertRaises(adapters.AdapterHold):
                adapters.local_send(target, PRESENTATION)
            target.chmod(0o700)
            (target / "unexpected").write_text("do not prune")
            with self.assertRaises(adapters.AdapterHold):
                adapters.local_send(target, PRESENTATION)
            self.assertEqual([p.name for p in target.iterdir()], ["unexpected"])

    def test_cutover_snapshot_holds_legacy_and_unsettled_records(self):
        data = snapshot()
        data["private"] = "never-echo"
        result = portable.cutover_review(data, "ntfy")
        self.assertEqual(result["state"], "offline_snapshot_clear")
        self.assertFalse(result["activation_authorized"])
        self.assertFalse(result["live_quiescence_verified"])
        self.assertNotIn("never-echo", json.dumps(result))
        self.assertEqual(result, portable.cutover_review(snapshot(), "ntfy"))
        for mutate, reason in (
            (lambda d: d["explicit_events"].update(pending=1), "unsettled_explicit_events"),
            (lambda d: d["explicit_events"].update(exhausted=1), "unsettled_explicit_events"),
            (lambda d: d.update(status_pending=True, status_pending_format="legacy_payload"), "legacy_gotify_payload"),
            (lambda d: d.update(status_exhausted=True), "unsettled_sampled_status"),
            (lambda d: d["progress_state_inventory"].update(pending_scopes=1), "unsettled_progress"),
            (lambda d: d["progress_state_inventory"].update(state="hold"), "progress_state_requires_review"),
        ):
            changed = copy.deepcopy(data)
            mutate(changed)
            result = portable.cutover_review(changed, "ntfy")
            self.assertEqual(result["state"], "hold")
            self.assertIn(reason, result["reasons"])

    def test_cutover_invalid_or_partial_snapshot_fails(self):
        for change in (
            lambda d: d["explicit_events"].update(pending=False),
            lambda d: d.update(status_pending=True),
            lambda d: d["progress_state_inventory"].update(exhausted_scopes=1),
            lambda d: d["explicit_events"].update(initialized=False),
        ):
            data = snapshot()
            change(data)
            with self.assertRaises(ValueError):
                portable.cutover_review(data, "webhook")

    @unittest.skipUnless(os.name == "posix", "POSIX rehearsal")
    def test_standalone_portable_subset_without_controller_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = Path(portable.__file__).parent
            for name in ("notification_portable.py", "notification_provider.py", "notification_core.py",
                         "notification_adapters.py"):
                shutil.copyfile(src / name, root / name)
            command = [sys.executable, "-IB", str(root / "notification_portable.py")]
            result = subprocess.run(command + ["rehearse"], capture_output=True, check=True, timeout=20)
            self.assertTrue(json.loads(result.stdout)["duplicate_admission_suppressed"])
            result = subprocess.run(command + ["preview", "--profile", "json"],
                                    input=adapters.encode(portable.fixture()), capture_output=True,
                                    check=True, timeout=5)
            self.assertEqual(json.loads(json.loads(result.stdout)["body"]), portable.fixture())
            data = snapshot()
            data["explicit_events"]["pending"] = 1
            result = subprocess.run(command + ["review-cutover", "webhook"], input=adapters.encode(data),
                                    capture_output=True, check=False, timeout=5)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["state"], "hold")

    def test_non_none_callback_never_settles_explicit_or_sampled_event(self):
        from test_quietmesh_notify import raw

        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            ledger, sample, state = root / "ledger", root / "sample", root / "state"
            notify.core.enqueue(ledger, portable.fixture(), NOW, "concise")
            with self.assertRaises(ValueError):
                notify.core.dispatch_one(ledger, NOW, lambda _: False)
            self.assertEqual(notify.core.inspect(ledger)["pending"], 1)
            notify.write_json(sample, notify.projection(raw(), NOW), 0o640)
            with self.assertRaises(ValueError):
                notify.reconcile(state, sample, NOW, lambda _: {"status": "unknown"})
            self.assertIsNone(notify.read_json(state)["last"])
            self.assertEqual(notify.read_json(state)["pending"]["attempts"], 1)

    @unittest.skipUnless(os.name == "posix", "POSIX private log")
    def test_local_log_commit_failure_and_interrupted_file_hold(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            with patch.object(adapters.os, "fsync", side_effect=OSError("fixture fsync")), \
                    self.assertRaises(OSError):
                adapters.local_send(root, PRESENTATION)
            self.assertEqual(list(root.iterdir()), [])
            (root / ".pending-fixture").write_bytes(b"interrupted")
            with self.assertRaises(adapters.AdapterHold):
                adapters.local_send(root, PRESENTATION)
            self.assertTrue((root / ".pending-fixture").exists())

    def test_wire_schema_matches_adapter(self):
        root = Path(__file__).resolve().parents[3]
        schema = json.loads((root / "schemas/notification-presentation-v1.json").read_bytes())
        value = adapters.envelope(PRESENTATION)
        self.assertEqual(set(schema["required"]), set(value))
        self.assertEqual(schema["properties"]["schema"]["const"], value["schema"])
        fields = schema["properties"]["presentation"]
        self.assertEqual(set(fields["required"]), set(value["presentation"]))
        self.assertEqual(tuple(fields["properties"]["severity"]["enum"]), notify.core.SEVERITIES)
