"""Disposable route persistence, crash windows and shared sender arbitration."""
# ruff: noqa: I001
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_quietmesh_notification_adapters import PRESENTATION, snapshot
from test_quietmesh_notification_routing import config
from test_quietmesh_notify import NOW, notify, raw

import notification_adapters as adapters
import notification_portable as portable
import notification_route_authority as authority
import notification_routing as routing

APPROVAL = "a" * 64


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state.json"
        self.file = self.root / authority.FILENAME
        self.owner = Mock(return_value=True)
        self.old = config()
        self.new = config("ntfy", 2)

    def session(self):
        return authority.locked_authority(self.state, notify.sender_lock)

    def initialize(self, session, value=None):
        return session.initialize(value or self.old, APPROVAL, self.owner)["authority_sha256"]

    def plan(self, old=None, target=None, status=None, **kwargs):
        return routing.transition_plan(old or self.old, target or self.new, status or snapshot(),
                                       1000, 1000, **kwargs)

    def switch(self, session, head, plan=None, **kwargs):
        return session.transition(head, self.new, plan or self.plan(), snapshot, lambda: 1001,
                                  APPROVAL, self.owner, **kwargs)

    def test_bootstrap_restart_and_redacted_inspect(self):
        with self.session() as session:
            self.assertEqual(session.inspect()["state"], "not_initialized")
            self.assertFalse(self.file.exists())
            head = self.initialize(session)
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("fixture", json.dumps(session.inspect()))
            with self.assertRaises(authority.AuthorityHold):
                self.initialize(session)
        with self.session() as session:
            self.assertEqual(session.inspect()["authority_sha256"], head)
            self.assertEqual(session.inspect()["generations"], 1)
        with self.assertRaises(authority.AuthorityHold):
            session.inspect()

    def test_denial_and_stale_transition_leaves_exact_bytes(self):
        with self.session() as session:
            with self.assertRaises(authority.AuthorityHold):
                session.initialize(self.old, APPROVAL, Mock(return_value=False))
            self.assertFalse(self.file.exists())
            head = self.initialize(session)
            before = self.file.read_bytes()
            for expected, clock, authorizer in (
                    ("b" * 64, lambda: 1001, self.owner),
                    (head, lambda: 1301, self.owner),
                    (head, lambda: 1001, Mock(return_value=1))):
                with self.assertRaises(authority.AuthorityHold):
                    session.transition(expected, self.new, self.plan(), snapshot, clock, APPROVAL, authorizer)
                self.assertEqual(self.file.read_bytes(), before)
            changed = snapshot()
            changed["explicit_events"]["pending"] = 1
            capture = Mock(side_effect=[snapshot(), changed])
            with self.assertRaises(authority.AuthorityHold):
                session.transition(head, self.new, self.plan(), capture, lambda: 1001, APPROVAL, self.owner)
            self.assertEqual(self.file.read_bytes(), before)

    def test_switch_rollback_lineage_and_stale_guard(self):
        with self.session() as session:
            old_head = self.initialize(session)
            old_route = session.bind(old_head, Mock(return_value="fixture-token"))
            new_head = self.switch(session, old_head)["authority_sha256"]
            with patch.object(adapters, "worker_run") as send, self.assertRaises(routing.RouteHold):
                old_route.send(PRESENTATION)
            send.assert_not_called()
            with self.assertRaises(authority.AuthorityHold):
                self.switch(session, old_head)
            restored = config("gotify", 3)
            prior = config("webhook", 1)
            bad = config("webhook", 3)
            bad_plan = self.plan(self.new, bad, intent="rollback", prior_config=prior)
            with self.assertRaises(authority.AuthorityHold):
                session.transition(new_head, bad, bad_plan, snapshot, lambda: 1001, APPROVAL,
                                   self.owner, prior_config=prior)
            plan = self.plan(self.new, restored, intent="rollback", prior_config=self.old)
            result = session.transition(new_head, restored, plan, snapshot, lambda: 1001, APPROVAL,
                                        self.owner, prior_config=self.old)
            self.assertEqual(result["generations"], 3)
            self.assertEqual(result["route"]["provider"], "gotify")
            self.assertNotEqual(result["authority_sha256"], old_head)

    def test_before_and_after_publication_faults(self):
        with self.session() as session:
            head = self.initialize(session)
            before = self.file.read_bytes()
            with patch.object(authority.os, "fsync", side_effect=OSError("fixture")), \
                    self.assertRaises(authority.AuthorityHold) as held:
                self.switch(session, head)
            self.assertNotIsInstance(held.exception, authority.AuthorityOutcomeUnknown)
            self.assertEqual(self.file.read_bytes(), before)
            # A directory fsync failure after replace cannot establish outcome.
            real_fsync = os.fsync

            def interrupted(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("fixture")
                real_fsync(fd)

            with patch.object(authority.os, "fsync", side_effect=interrupted), \
                    self.assertRaises(authority.AuthorityOutcomeUnknown):
                self.switch(session, head)
            self.assertEqual(session.inspect()["generations"], 2)
            with self.assertRaises(authority.AuthorityHold):
                self.switch(session, head)
        with self.session() as session:
            self.assertEqual(session.inspect()["route"]["provider"], "ntfy")
            self.assertEqual(session.inspect()["generations"], 2)

    def test_interrupted_stage_blocks_dispatch_and_transition_without_pruning(self):
        with self.session() as session:
            head = self.initialize(session)
            staged = self.root / ".provider-authority-interrupted"
            staged.write_bytes(b"private partial")
            with self.assertRaises(authority.AuthorityHold):
                session.bind(head, Mock())
            with self.assertRaises(authority.AuthorityHold):
                self.switch(session, head)
            self.assertEqual(staged.read_bytes(), b"private partial")
            self.assertEqual(session.inspect()["authority_sha256"], head)

    def test_same_existing_sender_lock_and_session_lifetime(self):
        with self.session() as session:
            head = self.initialize(session)
            route = session.bind(head, Mock(return_value="fixture-token"))
            with self.assertRaises(notify.SenderBusy), notify.sender_lock(self.state):
                self.fail("shared lock bypassed")
        with self.assertRaises(routing.RouteHold):
            route.send(PRESENTATION)
        self.assertTrue(self.state.with_name(self.state.name + ".lock").exists())

    def test_corruption_permission_symlink_and_capacity_hold(self):
        with self.session() as session:
            head = self.initialize(session)
            good = self.file.read_bytes()
            self.file.chmod(0o644)
            with self.assertRaises(authority.AuthorityHold):
                session.inspect()
            self.file.chmod(0o600)
            value = json.loads(good)
            value["records"][0]["approval_sha256"] = "b" * 64
            self.file.write_text(json.dumps(value))
            with self.assertRaises(authority.AuthorityHold):
                session.inspect()
            self.file.write_bytes(good)
            with patch.object(authority, "MAX_RECORDS", 1), self.assertRaises(authority.AuthorityHold):
                self.switch(session, head)
            self.file.unlink()
            target = self.root / "other"
            target.write_bytes(good)
            self.file.symlink_to(target)
            with self.assertRaises(authority.AuthorityHold):
                session.inspect()

    def test_routed_sender_real_arbitration_reuses_lock_and_route(self):
        sample, ledger = self.root / "sample", self.root / "ledger"
        notify.write_json(sample, notify.projection(raw(), NOW), 0o640)
        with self.session() as session:
            head = self.initialize(session, config("ntfy"))
        event = portable.fixture()
        notify.core.enqueue(ledger, event, NOW, "json")
        resolver = Mock(return_value="fixture-token")
        received = []

        def worker(item):
            with self.assertRaises(notify.SenderBusy), notify.sender_lock(self.state):
                self.fail("sender lock released during delivery")
            received.append(item["kind"])

        def invoke(progress=None):
            return notify.routed_delivery_cycle(head, resolver, "concise", "normal", 15, 0,
                                                self.state, sample, ledger, lambda: NOW, lambda: 100,
                                                trusted_progress_dispatch=progress)

        def progress(result, started, send):
            send(PRESENTATION)
            return "accepted"

        with patch.object(adapters, "worker_run", side_effect=worker):
            self.assertEqual(invoke(progress), "explicit_accepted")
            self.assertEqual(invoke(progress), "sampled_accepted")
            self.assertEqual(invoke(progress), "accepted")
        self.assertEqual(received, ["ntfy"] * 3)
        self.assertFalse(notify.core.enqueue(ledger, event, NOW + 1, "json"))
        self.assertEqual(notify.core.inspect(ledger)["accepted"], 1)

    def test_legacy_status_held_before_explicit_or_producer(self):
        sample, ledger = self.root / "sample", self.root / "ledger"
        with self.session() as session:
            head = self.initialize(session, config("ntfy"))
        notify.write_json(self.state, {"pending": {"payload": {"message": "legacy"}}}, 0o600)
        notify.core.enqueue(ledger, portable.fixture(), NOW, "json")
        ingest = Mock()
        with patch.object(adapters, "worker_run") as send, self.assertRaises(ValueError):
            notify.routed_delivery_cycle(head, Mock(), "concise", "normal", 15, 0,
                                         self.state, sample, ledger, lambda: NOW, lambda: 100, ingest=ingest)
        ingest.assert_not_called()
        send.assert_not_called()
        self.assertEqual(notify.core.inspect(ledger)["pending"], 1)


if __name__ == "__main__":
    unittest.main()
