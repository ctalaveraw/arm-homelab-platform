"""Owner cutover and live polling boundaries, entirely disposable."""
import copy
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify

activation = notify.activation
trusted = notify.trusted_source


class ActivationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config, self.events, self.progress, self.state = (
            self.root / name for name in ("config", "events", "progress", "state"))
        self.value = {"schema": trusted.SCHEMA, "source": "fixture.source", "stream": "a" * 32,
                      "published_at": stamp(NOW), "rows": []}
        self.uid = os.geteuid()
        with closing(notify.core.connect(self.events)):
            pass
        self.events.chmod(0o600)

    def snapshot(self, _):
        return copy.deepcopy(self.value)

    def initialize(self, mode):
        with notify.sender_lock(self.state):
            return activation.initialize_source(self.config, mode, self.events, self.progress,
                                                self.snapshot, NOW, self.uid)

    def control(self, action, expected=None, initialize=None, current=NOW):
        return activation.control(self.config, action, self.snapshot, current, initialize or self.initialize,
                                  expected, self.uid)

    def poll(self, current=NOW):
        with notify.sender_lock(self.state):
            return activation.poll(self.config, self.events, self.progress, self.snapshot, current, uid=self.uid)

    def activate(self):
        candidate = self.control("prepare")
        self.control("activate", candidate["candidate_sha256"])
        return candidate

    def test_missing_producer_and_invalid_candidate_have_distinct_safe_holds(self):
        with self.assertRaises(trusted.TrustHold) as missing:
            self.control("activate", "0" * 64)
        self.assertIn("no prepared activation candidate", notify.safe_failure(missing.exception))
        with self.assertRaises(trusted.TrustHold) as invalid:
            self.control("activate", "CANDIDATE_SHA256")
        self.assertIn("exact 64-character", notify.safe_failure(invalid.exception))
        with self.assertRaises(trusted.TrustHold) as absent:
            trusted.read_snapshot(self.root / "absent", self.uid, os.getegid(),
                                  self.value["source"], NOW, self.uid)
        self.assertIn("not provisioned", notify.safe_failure(absent.exception))
        self.assertNotIn("secret", notify.safe_failure(trusted.TrustHold("secret")))
        self.assertFalse(self.config.exists())

    def test_real_isolated_cycle(self):
        notify.activation_self_test()

    def test_unauthorized_and_wrong_digest_do_not_initialize(self):
        self.assertEqual(self.poll()["state"], "not_authorized")
        candidate = self.control("prepare")
        self.assertFalse(candidate["candidate"]["activation_authorized"])
        with self.assertRaises(trusted.TrustHold):
            self.control("activate", "0" * 64)
        self.assertEqual(notify.sources.inspect_all(self.events)["count"], 0)
        self.assertFalse(self.progress.exists())

    def test_interrupted_pending_resumes_without_cursor_recreation(self):
        candidate = self.control("prepare")
        def interrupted(mode):
            self.initialize(mode)
            raise RuntimeError("simulated operator interruption")
        with self.assertRaises(RuntimeError):
            self.control("activate", candidate["candidate_sha256"], interrupted)
        self.assertEqual(self.poll()["state"], "pending")
        self.assertEqual(notify.sources.inspect_all(self.events)["count"], 1)
        self.control("activate", candidate["candidate_sha256"])
        self.assertEqual(self.poll()["cursor"], 0)
        with self.assertRaises(trusted.TrustHold):
            self.control("activate", candidate["candidate_sha256"])

    def test_stale_review_and_wrong_stream_hold(self):
        candidate = self.control("prepare")
        self.value["published_at"] = stamp(NOW + 901)
        with self.assertRaises(trusted.TrustHold):
            self.control("activate", candidate["candidate_sha256"], current=NOW + 901)
        self.value["published_at"] = stamp(NOW)
        self.value["stream"] = "b" * 32
        with self.assertRaises(trusted.TrustHold):
            self.control("activate", candidate["candidate_sha256"])
        self.assertEqual(notify.sources.inspect_all(self.events)["count"], 0)

    def test_missing_cursor_or_progress_never_reinitialized(self):
        self.activate()
        self.events.unlink()
        with self.assertRaises((ValueError, OSError)):
            self.poll()
        self.assertFalse(self.events.exists())
        self.assertEqual(activation.inventory(self.config, self.events, self.progress, self.uid)["state"], "held")

    def test_untrusted_approval_permissions_and_symlink_hold(self):
        self.activate()
        active = self.config / activation.ACTIVE
        active.chmod(0o666)
        with self.assertRaises(trusted.TrustHold):
            self.poll()
        active.rename(self.config / "other")
        active.symlink_to(self.config / "other")
        with self.assertRaises(OSError):
            self.poll()

    def test_alternate_cutover_marker_holds(self):
        with patch.object(notify, "ELIGIBLE_ROOT", self.root), patch.object(notify, "eligible_snapshot") as read:
            (self.root / "approval.json").write_text("{}")
            with self.assertRaises(trusted.TrustHold):
                notify.cutover_snapshot(NOW)
            read.assert_not_called()

    def test_live_poll_failure_does_not_block_existing_delivery(self):
        with (patch.object(notify.activation, "poll", side_effect=trusted.TrustHold("fixture")),
              patch.object(notify.core, "dispatch_burst", return_value={"accepted": 1, "stop": "empty"}) as dispatch):
            class Provider:
                def send(self, _):
                    raise AssertionError("unexpected real delivery")
            result = notify._delivery_cycle(Provider(), None, "concise", "normal", 15, 0, self.state,
                                            self.root / "sample", self.events, lambda: NOW, lambda: 0,
                                            ingest=lambda: notify.poll_trusted_source("concise"))
        self.assertEqual(result, "explicit_accepted")
        dispatch.assert_called_once()
