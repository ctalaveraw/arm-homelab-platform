"""Local eligible producer contract and future-only cutover; no live source."""
import copy
import os
import tempfile
import unittest
from pathlib import Path

from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify

trusted = notify.trusted_source
core = notify.core
sources = notify.sources


class TrustedSourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = "fixture.eligible"
        self.value = {"schema": trusted.SCHEMA, "source": self.source, "stream": "a" * 32,
                      "published_at": stamp(NOW), "rows": []}
        self.events, self.progress, self.state = (self.root / name for name in ("events", "progress", "state"))

    def row(self, cursor, current=NOW, outcome="accepted"):
        receipt = notify.receipt_test_batch(current)["receipts"][0]
        receipt.update(source=self.source, outcome=outcome)
        fence = {name: receipt[name] for name in
                 ("source", "operation_id", "correlation_id", "receipt_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed" if outcome == "accepted" else "failed")
        return {"row": {"cursor": cursor, "origin": "native", "delivery_eligible": True, "receipt": receipt},
                "fence": fence if outcome in ("accepted", "failed") else None}

    def activate(self):
        candidate = trusted.candidate(self.value, NOW)
        self.assertFalse(candidate["activation_authorized"])
        approval = {**candidate, "activation_authorized": True}
        sources.activate(self.events, self.source, self.value["stream"], approval["initial_cursor"],
                         approval["cutoff"], NOW)
        self.events.chmod(0o600)
        return approval

    def admit(self, approval, current=NOW):
        with notify.sender_lock(self.state):
            return trusted.admit_verified_snapshot(self.events, self.progress, self.value, approval, current)

    def test_cutoff_historical_head_and_late_earlier_receipt(self):
        self.value["rows"] = [self.row(1, NOW - 30)]
        approval = self.activate()
        self.value["rows"].extend([self.row(2, NOW - 1), self.row(3), self.row(4, outcome="uncertain")])
        report = self.admit(approval)
        self.assertEqual((report["created"], report["historical_skipped"], report["cursor"]), (2, 1, 4))
        self.assertEqual(notify.progress_state.inspect(self.progress)["terminal_fences"], 1)
        self.assertEqual(self.admit(approval)["created"], 0)
        self.assertEqual(core.inspect(self.events)["pending"], 2)

    def test_full_prefix_drift_after_multiple_pages(self):
        approval = self.activate()
        self.value["rows"] = [self.row(1)]
        self.admit(approval)
        self.value["rows"].append(self.row(2))
        self.admit(approval)
        self.value["rows"][0]["row"]["receipt"]["summary"] = "Changed earlier row"
        self.value["rows"].append(self.row(3))
        with self.assertRaises(trusted.TrustHold):
            self.admit(approval)
        self.assertEqual(sources.inspect_source(self.events, self.source)["cursor"], 2)

    def test_candidate_is_not_activation_and_old_prefix_change_holds(self):
        self.value["rows"] = [self.row(1)]
        candidate = trusted.candidate(self.value, NOW)
        with self.assertRaises(trusted.TrustHold):
            self.admit(candidate)
        self.assertFalse(self.events.exists())
        approval = self.activate()
        self.value["rows"][0]["row"]["receipt"]["summary"] = "changed before activation"
        with self.assertRaises(trusted.TrustHold):
            self.admit(approval)
        self.assertEqual(core.inspect(self.events)["pending"], 0)

    def test_wrong_stream_stale_and_audit_v1_rejected(self):
        approval = self.activate()
        self.value["stream"] = "b" * 32
        with self.assertRaises(trusted.TrustHold):
            self.admit(approval)
        self.value["stream"] = "a" * 32
        with self.assertRaises(trusted.TrustHold):
            self.admit(approval, NOW + 301)
        with self.assertRaises(trusted.TrustHold):
            trusted.candidate({"schema": "quietmesh.terminal-snapshot.v1", "delivery_eligible": False}, NOW)

    def test_ineligible_and_missing_fence_rejected(self):
        self.value["rows"] = [self.row(1)]
        for mutation in ("ineligible", "no_fence", "wrong_source", "wrong_cursor"):
            value = copy.deepcopy(self.value)
            item = value["rows"][0]
            if mutation == "ineligible":
                item["row"]["delivery_eligible"] = False
            elif mutation == "no_fence":
                item["fence"] = None
            elif mutation == "wrong_source":
                item["row"]["receipt"]["source"] = "other"
            else:
                item["row"]["cursor"] = 2
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                trusted.candidate(value, NOW)

    def test_os_owned_publication_and_symlink_rejection(self):
        root = self.root / "publisher"
        root.mkdir(mode=0o755)
        stream = root / "stream-id"
        stream.write_text("a" * 32 + "\n")
        stream.chmod(0o444)
        public = root / "public"
        public.mkdir()
        public.chmod(0o2750)
        path = public / "eligible.json"
        path.write_text(core.encode(self.value) + "\n")
        path.chmod(0o640)
        def read():
            return trusted.read_snapshot(root, os.geteuid(), os.getegid(), self.source, NOW,
                                         trusted_uid=os.geteuid())
        self.assertEqual(read(), self.value)
        path.chmod(0o644)
        with self.assertRaises(trusted.TrustHold):
            read()
        path.chmod(0o640)
        public.chmod(0o2770)
        with self.assertRaises(trusted.TrustHold):
            read()
        public.chmod(0o2750)
        target = self.root / "other"
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaises(OSError):
            read()
