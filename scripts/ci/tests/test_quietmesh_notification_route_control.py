"""Disposable root-control and credential binding tests; no real credentials or network."""
# ruff: noqa: I001
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_quietmesh_notification_adapters import PRESENTATION
from test_quietmesh_notification_routing import config
from test_quietmesh_notify import notify

import notification_adapters as adapters
import notification_route_authority as authority
import notification_route_control as control
import notification_routing as routing


class RouteControlTests(unittest.TestCase):
    def setUp(self):
        self.token = b"synthetic-token"
        self.route = config()
        self.approval = "a" * 64
        self.request = {"intent": "initialize", "route": routing.route_identity(self.route),
                        "approval_sha256": self.approval}
        self.document = {"schema": control.SCHEMA, "authority_sha256": None,
                         "credentials": [{**self.route["credential"], "slot": "fixture-slot",
                                          "sha256": hashlib.sha256(self.token).hexdigest()}],
                         "grant": {"request": self.request, "not_before": 1000, "expires": 1100}}
        self.reader = lambda: self.document
        self.slots = Mock(return_value=self.token)
        self.clock = Mock(return_value=1001)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name).resolve() / "state.json"

    def host(self):
        return control.Control(self.reader, self.slots, self.clock)

    def test_explicit_grant_then_independent_pin_and_route(self):
        bootstrap = self.host()
        with authority.locked_authority(self.state, notify.sender_lock) as session:
            head = session.initialize(self.route, self.approval, bootstrap.authorize)["authority_sha256"]
            with self.assertRaises(control.ControlHold):
                session.bind(head, bootstrap.resolve, control_guard=bootstrap.guard)
            self.document.update(authority_sha256=head, grant=None)
            host = self.host()
            bound = session.bind(head, host.resolve, control_guard=host.guard)
            with patch.object(routing.gotify, "BoundedGotifyProvider") as provider:
                provider.return_value.send.return_value = None
                bound.send(PRESENTATION)
                provider.return_value.send.assert_called_once_with(PRESENTATION)
                self.slots.assert_called_once_with("fixture-slot")
                self.document["authority_sha256"] = "b" * 64
                with self.assertRaises(routing.RouteHold):
                    bound.send(PRESENTATION)
                provider.return_value.send.assert_called_once()

    def test_grant_exact_and_time_bounded(self):
        host = self.host()
        for request in ({**self.request, "approval_sha256": "b" * 64},
                        {**self.request, "extra": True}):
            with self.assertRaises(control.ControlHold):
                host.authorize(request)
        for now in (999, 1100, True):
            self.clock.return_value = now
            with self.assertRaises(control.ControlHold):
                host.authorize(self.request)
        self.clock.return_value = 1001
        self.assertTrue(host.authorize(self.request))
        self.document["grant"]["expires"] = 1400
        with self.assertRaises(control.ControlHold):
            self.host()

    def test_wrong_revision_bytes_and_control_drift(self):
        host = self.host()
        ref, revision = self.route["credential"].values()
        with self.assertRaises(control.ControlHold):
            host.resolve(ref, "wrong")
        self.slots.assert_not_called()
        self.slots.return_value = b"wrong-secret"
        with self.assertRaises(control.ControlHold) as error:
            host.resolve(ref, revision)
        self.assertNotIn("secret", str(error.exception))
        def changed(_):
            self.document["grant"] = None
            return self.token
        self.slots.side_effect = changed
        with self.assertRaises(control.ControlHold):
            host.resolve(ref, revision)

    def test_untrusted_path_and_duplicate_slot_hold(self):
        file = self.state.parent / "control.json"
        file.write_bytes(adapters.encode(self.document))
        file.chmod(0o666)
        with self.assertRaises(control.ControlHold):
            control.read_control(file)
        self.document["credentials"].append({**self.document["credentials"][0], "revision": "next"})
        with self.assertRaises(control.ControlHold):
            self.host()
