"""Controller selection, admin grant and systemd-slot fixtures; no host or network."""
# ruff: noqa: I001
import errno
import hashlib
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_quietmesh_notification_adapters import PRESENTATION, snapshot
from test_quietmesh_notification_routing import config
from test_quietmesh_notify import NOW, admission_fixture, notify

import notification_route_authority as authority
import notification_route_control as control
import notification_route_host as host
import notification_route_provision as provision
import notification_routing as routing


class HostTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.state = self.root / "state.json"
        self.control_path = self.root / "control.json"
        self.token = b"synthetic-token\n"
        self.route = config()
        self.document = {"schema": control.SCHEMA, "authority_sha256": None, "credentials": [
            {**self.route["credential"], "slot": "token", "sha256": hashlib.sha256(self.token).hexdigest()}],
            "grant": None}
        self.reader = Mock(side_effect=lambda: self.document)
        self.slots = Mock(return_value=self.token)

    def session(self):
        return authority.locked_authority(self.state, notify.sender_lock)

    def bootstrap(self, session):
        review = host.request_for_review(session, self.route, snapshot(), 1000)
        self.document["grant"] = {"request": review["request"], "not_before": 1000, "expires": 1100}
        self.control_path.touch()
        result = host.apply_review(session, self.control_path, self.route, review, snapshot,
                                   lambda: 1001, reader=self.reader)
        return result["authority_sha256"]

    def select(self, session):
        return host.selection(session, self.control_path, lambda: 1001,
                              slot_reader=self.slots, reader=self.reader)

    def test_absence_bootstrap_gap_and_pin_promotion(self):
        with self.session() as session:
            self.assertIsNone(self.select(session))
            self.control_path.touch()
            with self.assertRaises(control.ControlHold):
                self.select(session)
            head = self.bootstrap(session)
            with self.assertRaises(control.ControlHold):
                self.select(session)
            self.document.update(authority_sha256=head, grant=None)
            with patch.object(routing.gotify, "BoundedGotifyProvider") as adapter:
                adapter.return_value.send.return_value = None
                provider = self.select(session)
                adapter.return_value.send.assert_not_called()
                provider.send(PRESENTATION)
                adapter.return_value.send.assert_called_once_with(PRESENTATION)
                self.assertEqual(self.slots.call_count, 2)
                self.control_path.unlink()
                with self.assertRaises(control.ControlHold):
                    self.select(session)
                with self.assertRaises(routing.RouteHold):
                    provider.send(PRESENTATION)

    def test_bad_slot_preflight_no_delivery_and_no_legacy(self):
        with self.session() as session:
            self.document.update(authority_sha256=self.bootstrap(session), grant=None)
            self.slots.return_value = b"wrong"
            with patch.object(routing.gotify, "BoundedGotifyProvider") as adapter:
                with self.assertRaises(routing.RouteHold):
                    self.select(session)
                adapter.assert_not_called()

    def test_paused_review_binds_exact_snapshot_and_transition(self):
        with self.session() as session:
            head = self.bootstrap(session)
            self.document.update(authority_sha256=head, grant=None)
            target = config("ntfy", 2)
            review = host.request_for_review(session, target, snapshot(), 1001)
            self.document["grant"] = {"request": review["request"], "not_before": 1000, "expires": 1100}
            changed = snapshot()
            changed["explicit_events"]["pending"] = 1
            with self.assertRaises(ValueError):
                host.apply_review(session, self.control_path, target, review, lambda: changed,
                                  lambda: 1002, reader=self.reader)
            result = host.apply_review(session, self.control_path, target, review, snapshot,
                                       lambda: 1002, reader=self.reader)
            self.assertTrue(result["root_pin_promotion_required"])
            self.assertNotEqual(result["authority_sha256"], head)
            with self.assertRaises(control.ControlHold):
                self.select(session)
            self.document.update(authority_sha256=result["authority_sha256"], grant=None)
            with patch.object(routing.adapters, "HTTPSProvider") as adapter:
                adapter.return_value.send.return_value = None
                provider = self.select(session)
                provider.send(PRESENTATION)
                adapter.return_value.send.assert_called_once_with(PRESENTATION)

    def test_service_slot_exact_bytes_symlink_permissions_and_traversal(self):
        slots = self.root / "slots"
        slots.mkdir(mode=0o700)
        token = slots / "token"
        token.write_bytes(self.token)
        token.chmod(0o400)
        self.assertEqual(host.read_slot(slots, "token"), self.token)
        (slots / "link").symlink_to(token)
        os.link(token, slots / "hard")
        for slot in ("link", "hard", "token", "../token", "missing"):
            with self.subTest(slot=slot), self.assertRaises(control.ControlHold):
                host.read_slot(slots, slot)
        (slots / "hard").unlink()
        token.chmod(0o644)
        with self.assertRaises(control.ControlHold):
            host.read_slot(slots, "token")
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(slots)}), \
                self.assertRaises(control.ControlHold):
            host.systemd_slot("token")

    def test_systemd_readonly_root_group_and_exact_named_user_acl(self):
        uid, gid = 1234, 2345
        for permission, kind in ((5, stat.S_IFDIR), (4, stat.S_IFREG)):
            with self.subTest(permission=permission):
                mode = kind | permission << 6 | permission << 3
                info = SimpleNamespace(st_uid=0, st_gid=gid, st_mode=mode)
                with patch.object(host.os, "getxattr", side_effect=OSError(errno.ENODATA, "fixture")):
                    self.assertTrue(host._systemd_readonly(7, info, uid, gid, permission))
                    info.st_gid = 0
                    self.assertFalse(host._systemd_readonly(7, info, uid, gid, permission))
                undefined = 0xFFFFFFFF
                entries = [(1, permission, undefined), (2, permission, uid),
                           (4, 0, undefined), (16, permission, undefined), (32, 0, undefined)]

                def acl(records):
                    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *row) for row in records)

                with patch.object(host.os, "getxattr", return_value=acl(entries)):
                    self.assertTrue(host._systemd_readonly(7, info, uid, gid, permission))
                    for unsafe in (mode | 0o002, mode | 0o020, mode | 0o200, mode | 0o004):
                        info.st_mode = unsafe
                        self.assertFalse(host._systemd_readonly(7, info, uid, gid, permission))
                    info.st_mode = mode
                    info.st_uid = uid
                    self.assertFalse(host._systemd_readonly(7, info, uid, gid, permission))
                    info.st_uid = 0
                    self.assertFalse(host._systemd_readonly(7, info, 0, gid, permission))
                invalid = [
                    entries[:1] + [(2, permission, uid + 1)] + entries[2:],
                    entries[:2] + [(4, permission, undefined)] + entries[3:],
                    entries[:2] + [(2, permission, uid + 1)] + entries[2:],
                    entries[:3] + [(8, permission, gid + 1)] + entries[3:],
                    entries[:-1] + [(32, permission, undefined)],
                ]
                for records in invalid:
                    with patch.object(host.os, "getxattr", return_value=acl(records)):
                        self.assertFalse(host._systemd_readonly(7, info, uid, gid, permission))

    def test_systemd_policy_only_for_exact_runtime_path(self):
        slots = self.root / "slots"
        slots.mkdir(mode=0o700)
        token = slots / "token"
        token.write_bytes(self.token)
        token.chmod(0o440)
        slots.chmod(0o550)
        self.addCleanup(slots.chmod, 0o700)
        with self.assertRaises(control.ControlHold):
            host.read_slot(slots, "token", uid=os.geteuid())
        # Metadata/ACL policy is independently tested above. Here verify both
        # open inodes use it only through the exact systemd runtime path.
        with (patch.object(host, "SERVICE_CREDENTIALS", slots),
              patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(slots)}),
              patch.object(host, "_systemd_readonly", return_value=True) as check):
            self.assertEqual(host.systemd_slot("token"), self.token)
            self.assertEqual([call.args[-1] for call in check.call_args_list], [5, 4])
            with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.root)}):
                with self.assertRaises(control.ControlHold):
                    host.systemd_slot("token")

    def test_root_grant_and_pin_helpers_bind_existing_gotify(self):
        with self.session() as session:
            review = host.request_for_review(session, self.route, snapshot(), 1000)
            target = {"target": self.route, "review": review, "slot": "token"}
            observed = {**session.inspect(), **session.last_record_receipt()}
            def slots(slot):
                return b"https://fixture.invalid\n" if slot == "origin" else self.token
            self.document = provision.grant_document(None, observed, target, 1001, slots)
            self.assertEqual(self.document["credentials"][0]["sha256"], hashlib.sha256(self.token).hexdigest())
            with self.assertRaises(ValueError):
                provision.grant_document(None, observed, target, 1001,
                                         lambda _: b"https://wrong.invalid")
            with self.assertRaises(ValueError):
                provision.grant_document(None, observed, target, 1300, slots)
            result = host.apply_review(session, self.control_path, self.route, review, snapshot,
                                       lambda: 1001, reader=self.reader)
            observed = {**session.inspect(), **session.last_record_receipt()}
            with self.assertRaises(ValueError):
                provision.promote_document(self.document, observed, "b" * 64)
            self.document = provision.promote_document(self.document, observed, result["authority_sha256"])
            self.assertIsNone(self.document["grant"])
            self.assertEqual(self.document["authority_sha256"], result["authority_sha256"])

    def test_actual_sender_managed_branch_no_legacy_or_replay(self):
        with self.session() as session:
            self.document.update(authority_sha256=self.bootstrap(session), grant=None)
        events = self.root / "events.sqlite3"
        notify.core.enqueue(events, admission_fixture(), NOW)
        select = host.selection
        with (
            patch.object(notify, "STATE", self.state),
            patch.object(notify, "EVENTS", events),
            patch.object(notify, "ACTIVATION_ROOT", self.root),
            patch.object(host, "CONTROL", self.control_path.name),
            patch.object(control, "read_control", self.reader),
            patch.object(host, "selection", side_effect=lambda session, path, clock, **kwargs:
                         select(session, path, clock, slot_reader=self.slots, reader=self.reader, **kwargs)),
            patch.object(notify, "poll_trusted_source", return_value=None),
            patch.object(notify, "load_provider_credentials") as legacy,
            patch.object(notify, "now", return_value=NOW),
            patch.object(routing.gotify, "BoundedGotifyProvider") as adapter,
            patch.object(notify, "reconcile", return_value=False),
        ):
            adapter.return_value.send.return_value = None
            self.assertEqual(notify.sender(), "explicit_accepted")
            notify.sender()
            adapter.return_value.send.assert_called_once()
            legacy.assert_not_called()
        self.assertEqual(notify.core.inspect(events)["accepted"], 1)
