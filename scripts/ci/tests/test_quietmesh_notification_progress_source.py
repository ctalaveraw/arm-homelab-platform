"""Authenticated progress publication fixture; no production writes or dispatch."""
import copy
import os
import tempfile
import unittest
from pathlib import Path

from test_quietmesh_notification_progress import observation
from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify

trusted = notify.trusted_source
source = notify.progress_source


class ProgressSourceTests(unittest.TestCase):
    def setUp(self):
        self.terminal = {"schema": trusted.SCHEMA, "source": "fixture.progress", "stream": "a" * 32,
                         "published_at": stamp(NOW), "rows": []}
        self.value = {"schema": source.SCHEMA, "source": self.terminal["source"], "stream": self.terminal["stream"],
                      "published_at": stamp(NOW), "terminal_cursor": 0,
                      "terminal_prefix_sha256": trusted.prefix(self.terminal, 0),
                      "observations": [observation(instant=NOW)]}

    def test_review_counts_fresh_stale_and_empty_without_authority(self):
        self.value["observations"].append(observation(instant=NOW - 301, phase="other"))
        report = source.validate_snapshot(self.value, self.terminal, NOW)
        self.assertEqual((report["fresh_observations"], report["stale_observations"]), (1, 1))
        self.assertTrue(report["producer_contract_eligible"])
        self.assertFalse(report["activation_authorized"])
        self.assertFalse(report["delivery_eligible"])
        self.value["observations"] = []
        self.assertEqual(source.validate_snapshot(self.value, self.terminal, NOW)["observations"], 0)

    def test_wrong_head_stream_stale_or_duplicate_hold(self):
        for key, bad in (("terminal_cursor", 1), ("terminal_prefix_sha256", "0" * 64),
                         ("stream", "b" * 32), ("published_at", stamp(NOW - 301)),
                         ("observations", [observation(), observation()]),
                         ("observations", [observation(instant=NOW + 1)])):
            with self.subTest(field=key), self.assertRaises(ValueError):
                source.validate_snapshot({**self.value, key: bad}, self.terminal, NOW)

    def test_terminal_attempt_never_progress_again(self):
        receipt = notify.receipt_test_batch(NOW)["receipts"][0]
        receipt.update(source=self.terminal["source"], operation_id="fixture-operation",
                       correlation_id="fixture-correlation")
        fence = {name: receipt[name] for name in
                 ("source", "receipt_id", "operation_id", "correlation_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        terminal = copy.deepcopy(self.terminal)
        terminal["rows"].append({"row": {"cursor": 1, "origin": "native", "delivery_eligible": True,
                                         "receipt": receipt}, "fence": fence})
        value = {**self.value, "terminal_cursor": 1, "terminal_prefix_sha256": trusted.prefix(terminal, 1)}
        with self.assertRaises(trusted.TrustHold):
            source.validate_snapshot(value, terminal, NOW)

    def test_os_authenticated_file_and_missing_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o755)
            stream = root / "stream-id"
            stream.write_text(self.terminal["stream"] + "\n")
            stream.chmod(0o444)
            public = root / "public"
            public.mkdir()
            public.chmod(0o2750)
            terminal_path = public / "eligible.json"
            terminal_path.write_text(notify.core.encode(self.terminal) + "\n")
            terminal_path.chmod(0o640)
            progress_path = public / "progress.json"

            def read():
                return source.review(root, os.geteuid(), os.getegid(), self.terminal["source"], NOW, os.geteuid())

            with self.assertRaisesRegex(trusted.TrustHold, "producer_snapshot_missing"):
                read()
            progress_path.write_text(notify.core.encode(self.value) + "\n")
            progress_path.chmod(0o640)
            self.assertEqual(read()["fresh_observations"], 1)
            progress_path.chmod(0o644)
            with self.assertRaisesRegex(trusted.TrustHold, "producer_snapshot_metadata"):
                read()
