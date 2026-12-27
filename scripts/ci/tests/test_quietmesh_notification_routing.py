"""Generation binding, transition review and portable source bundle fixtures."""
# ruff: noqa: I001
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_quietmesh_notification_adapters import PRESENTATION, snapshot
from test_quietmesh_notify import NOW, notify

import notification_adapters as adapters
import notification_bundle as bundle
import notification_gotify as gotify
import notification_portable as portable
import notification_routing as routing


def config(kind="gotify", generation=1):
    dest = {"url": "https://fixture.invalid"}
    if kind == "webhook":
        dest["url"] += "/receive"
    elif kind == "ntfy":
        dest["topic"] = "fixture"
    elif kind == "local_log":
        dest = {"directory": "/fixture/private"}
    return {"schema": routing.CONFIG_SCHEMA, "generation": generation, "provider": kind,
            "destination": dest, "credential": None if kind == "local_log" else {
                "ref": "fixture", "revision": "v1"}}


class RoutingTests(unittest.TestCase):
    def test_identity_and_normalization_no_io(self):
        for kind in routing.KINDS:
            current = config(kind)
            with patch.object(adapters, "worker_run") as send, patch.object(gotify, "endpoint") as endpoint:
                info = routing.route_identity(current)
                self.assertEqual(info["provider"], kind)
                self.assertNotIn("fixture", json.dumps(info))
                send.assert_not_called()
                endpoint.assert_not_called()
        got = config()
        got["destination"]["url"] = "http://192.0.2.2:8080"
        self.assertEqual(routing.validate_config(got)["destination"]["url"], "http://192.0.2.2:8080/")
        got["destination"]["url"] += "/"
        self.assertEqual(routing.route_identity(got), routing.route_identity(routing.validate_config(got)))

    def test_bad_config_fails_without_echo(self):
        changes = [
            lambda v: v.update(generation=True),
            lambda v: v.update(generation=0),
            lambda v: v.update(token="private-token"),
            lambda v: v["credential"].update(ref="/etc/private"),
            lambda v: v["credential"].update(revision=""),
            lambda v: v["destination"].update(url="https://user:private-token@fixture.invalid"),
            lambda v: v["destination"].update(url="http://fixture.invalid:8080"),
            lambda v: v["destination"].update(url="http://192.0.2.2:8081"),
        ]
        for change in changes:
            value = config()
            change(value)
            with self.assertRaisesRegex(routing.RouteHold, "^notification route held$"):
                routing.validate_config(value)
        for path in ("/", "//example", "/a/../b", "/a//b", "relative", "/a/./b"):
            value = config("local_log")
            value["destination"]["directory"] = path
            with self.assertRaises(routing.RouteHold):
                routing.validate_config(value)

    def test_provider_selection_all_four_and_no_fallback(self):
        for kind in routing.KINDS:
            value = config(kind)
            sha = routing.route_identity(value)["configuration_sha256"]
            resolver = Mock(return_value="fixture-token")
            route = routing.BoundRoute(value, sha, Mock(return_value=sha), resolver)
            with patch.object(gotify, "BoundedGotifyProvider") as g, \
                    patch.object(adapters, "HTTPSProvider") as h, patch.object(adapters, "LocalLogProvider") as l:
                active = g if kind == "gotify" else l if kind == "local_log" else h
                active.return_value.send.return_value = None
                route.send(PRESENTATION)
                active.return_value.send.assert_called_once_with(PRESENTATION)
                for other in (g, h, l):
                    if other is not active:
                        other.assert_not_called()
                if kind == "local_log":
                    resolver.assert_not_called()
                else:
                    resolver.assert_called_once_with("fixture", "v1")
                active.return_value.send.side_effect = TimeoutError("unknown")
                with self.assertRaises(TimeoutError):
                    route.send(PRESENTATION)
                self.assertEqual(active.return_value.send.call_count, 2)
                for other in (g, h, l):
                    if other is not active:
                        other.assert_not_called()

    def test_guard_drift_and_resolver_failure_before_send(self):
        value = config("ntfy")
        sha = routing.route_identity(value)["configuration_sha256"]
        with self.assertRaises(routing.RouteHold):
            routing.BoundRoute(value, "0" * 64, lambda: sha, Mock())
        for guard, resolver in (
                (Mock(return_value=None), Mock(return_value="fixture-token")),
                (Mock(side_effect=[sha, None]), Mock(return_value="fixture-token")),
                (Mock(return_value=sha), Mock(side_effect=OSError("private-token")))):
            route = routing.BoundRoute(value, sha, guard, resolver)
            with patch.object(adapters, "worker_run") as send, self.assertRaises(routing.RouteHold) as held:
                route.send(PRESENTATION)
            self.assertNotIn("private-token", str(held.exception))
            send.assert_not_called()
        # Input mutation cannot silently change a bound route.
        route = routing.BoundRoute(value, sha, lambda: sha, Mock(return_value="fixture-token"))
        value["destination"]["topic"] = "changed"
        with patch.object(adapters, "worker_run") as send:
            route.send(PRESENTATION)
        self.assertEqual(send.call_args.args[0]["topic"], "fixture")

    def test_exact_plan_and_expiry(self):
        old, new, status = config(), config("ntfy", 2), snapshot()
        plan = routing.transition_plan(old, new, status, 1000, 1100)
        self.assertEqual(plan["state"], "offline_review_ready")
        self.assertFalse(plan["activation_authorized"])
        self.assertFalse(plan["capture_provenance_verified"])
        self.assertNotIn("fixture", json.dumps(plan))
        self.assertEqual(routing.verify_transition(plan, old, new, status, 1300)["state"],
                         "offline_plan_verified")
        for now in (1099, 1301):
            with self.assertRaises(routing.RouteHold):
                routing.verify_transition(plan, old, new, status, now)
        for change in (lambda p: p.update(activation_authorized=True),
                       lambda p: p["target"].update(generation=3),
                       lambda p: p.update(reviewed_at=1200)):
            changed = copy.deepcopy(plan)
            change(changed)
            with self.assertRaises(routing.RouteHold):
                routing.verify_transition(changed, old, new, status, 1200)
        status["another_observation"] = "different"
        with self.assertRaises(routing.RouteHold):
            routing.verify_transition(plan, old, new, status, 1200)

    def test_queue_holds_stale_future_and_generation_skip(self):
        old, new = config(), config("webhook", 2)
        status = snapshot()
        status["explicit_events"]["pending"] = 1
        result = routing.transition_plan(old, new, status, 1000, 1301)
        self.assertEqual(result["state"], "hold")
        self.assertIn("unsettled_explicit_events", result["reasons"])
        self.assertIn("snapshot_timestamp_outside_review_window", result["reasons"])
        with self.assertRaises(routing.RouteHold):
            routing.verify_transition(result, old, new, status, 1301)
        self.assertEqual(routing.transition_plan(old, new, snapshot(), 1001, 1000)["state"], "hold")
        for bad in (config("webhook", 1), config("webhook", 3), config("gotify", 2)):
            with self.assertRaises(routing.RouteHold):
                routing.transition_plan(old, bad, snapshot(), 1000, 1000)

    def test_rollback_is_forward_generation_not_replay(self):
        old, new = config(), config("ntfy", 2)
        restored = config("gotify", 3)
        result = routing.transition_plan(new, restored, snapshot(), 1000, 1010,
                                         intent="rollback", prior_config=old)
        self.assertEqual(result["rollback_reference_sha256"], routing.route_identity(old)["configuration_sha256"])
        self.assertFalse(result["activation_authorized"])
        routing.verify_transition(result, new, restored, snapshot(), 1020, prior_config=old)
        with self.assertRaises(routing.RouteHold):
            routing.transition_plan(new, old, snapshot(), 1000, 1010, intent="rollback", prior_config=old)
        restored["credential"]["revision"] = "v2"
        with self.assertRaises(routing.RouteHold):
            routing.transition_plan(new, restored, snapshot(), 1000, 1010, intent="rollback", prior_config=old)

    def test_ledger_retry_and_prospective_transition_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.sqlite3"
            old, new = config(), config("ntfy", 2)
            old_sha = routing.route_identity(old)["configuration_sha256"]
            new_sha = routing.route_identity(new)["configuration_sha256"]
            guard = Mock(return_value=old_sha)
            route = routing.BoundRoute(old, old_sha, guard, Mock(return_value="fixture-token"))
            event = portable.fixture()
            notify.core.enqueue(ledger, event, NOW, "json")
            with patch.object(gotify, "_run_worker", side_effect=gotify.ProviderOutcomeUnknown("fixture")), \
                    self.assertRaises(gotify.ProviderOutcomeUnknown):
                notify.core.dispatch_one(ledger, NOW, route.send)
            status = snapshot()
            status["explicit_events"] = notify.core.inspect(ledger)
            self.assertEqual(routing.transition_plan(old, new, status, 1000, 1000)["state"], "hold")
            with patch.object(gotify, "_run_worker") as send:
                self.assertEqual(notify.core.dispatch_one(ledger, NOW + 60, route.send), "accepted")
                send.assert_called_once()
            status["explicit_events"] = notify.core.inspect(ledger)
            result = routing.transition_plan(old, new, status, 1000, 1000)
            routing.verify_transition(result, old, new, status, 1000)
            guard.return_value = new_sha  # synthetic host-owned generation switch
            with patch.object(gotify, "_run_worker") as send, self.assertRaises(routing.RouteHold):
                route.send(PRESENTATION)
            send.assert_not_called()
            route = routing.BoundRoute(new, new_sha, guard, Mock(return_value="fixture-token"))
            self.assertFalse(notify.core.enqueue(ledger, event, NOW + 61, "json"))
            with patch.object(adapters, "worker_run") as send:
                self.assertEqual(notify.core.dispatch_one(ledger, NOW + 61, route.send), "empty")
                send.assert_not_called()
                event = {**event, "event_id": "a0cdbaf1-fa9e-4ab9-b924-05f114be44e7"}
                self.assertTrue(notify.core.enqueue(ledger, event, NOW + 62, "json"))
                self.assertEqual(notify.core.dispatch_one(ledger, NOW + 62, route.send), "accepted")
                send.assert_called_once()
            self.assertEqual(notify.core.inspect(ledger)["accepted"], 2)


class BundleTests(unittest.TestCase):
    def test_copy_verify_tamper_and_cli(self):
        root = Path(portable.__file__).parent
        expected = bundle.manifest(root)
        self.assertEqual(expected, bundle.manifest(root))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            for name in bundle.FILES:
                shutil.copyfile(root / name, target / name)
            self.assertEqual(bundle.verify(target, expected)["files_verified"], 7)
            cmd = [sys.executable, "-IB", str(target / "notification_portable.py"), "verify-bundle"]
            output = subprocess.run(cmd, input=json.dumps(expected), text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(output.stdout)["state"], "source_bundle_verified")
            (target / "notification_provider.py").write_text("changed")
            with self.assertRaises(ValueError):
                bundle.verify(target, expected)

    def test_symlink_missing_oversize(self):
        root = Path(portable.__file__).parent
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            for name in bundle.FILES:
                shutil.copyfile(root / name, target / name)
            path = target / bundle.FILES[0]
            path.unlink()
            with self.assertRaises(OSError):
                bundle.manifest(target)
            path.write_bytes(b"x" * (bundle.MAX_FILE_BYTES + 1))
            with self.assertRaises(ValueError):
                bundle.manifest(target)
            path.unlink()
            path.symlink_to(root / bundle.FILES[0])
            with self.assertRaises(ValueError):
                bundle.manifest(target)

    def test_cli_plan_verify_no_secret_echo(self):
        cli = [sys.executable, "-IB", portable.__file__]
        data = {"current": config(), "target": config("ntfy", 2), "status": snapshot(),
                "captured_at": 1000, "reviewed_at": 1000, "intent": "switch", "prior_config": None}
        plan = subprocess.run(cli + ["plan-transition"], input=json.dumps(data), text=True,
                              capture_output=True, check=True)
        self.assertNotIn("fixture", plan.stdout)
        for key in ("captured_at", "reviewed_at", "intent"):
            data.pop(key)
        data.update(plan=json.loads(plan.stdout), now=1001)
        verified = subprocess.run(cli + ["verify-transition"], input=json.dumps(data), text=True,
                                  capture_output=True, check=True)
        self.assertEqual(json.loads(verified.stdout)["state"], "offline_plan_verified")
        data["target"]["credential"]["revision"] = "private-other"
        held = subprocess.run(cli + ["verify-transition"], input=json.dumps(data), text=True,
                              capture_output=True, check=False)
        self.assertEqual(held.returncode, 1)
        self.assertNotIn("private-other", held.stderr)


if __name__ == "__main__":
    unittest.main()
