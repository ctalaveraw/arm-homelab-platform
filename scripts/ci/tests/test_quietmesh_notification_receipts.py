"""Offline tests of trusted normalized receipt admission and replay."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notify import NOW, SCRIPT, notify

bridge = notify.receipts
core = notify.core


def batch_at(current=NOW):
    return notify.receipt_test_batch(current)


def stamp(current):
    return notify.dt.datetime.fromtimestamp(current, notify.dt.timezone.utc).isoformat()


class ReceiptBridgeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / "events.sqlite3"

    def test_stable_identity_and_immutable_projection(self):
        batch = batch_at()
        event = bridge.project(batch["receipts"][0])
        again = bridge.project(copy.deepcopy(batch["receipts"][0]))
        self.assertEqual(event, again)
        self.assertEqual(event["state"], "completed")
        self.assertEqual(event["verification"], "reported")
        self.assertIn("Synthetic", event["summary"])
        self.assertEqual(bridge.admit(self.ledger, batch, NOW, stamp(NOW))["created"], 1)
        self.assertEqual(bridge.admit(self.ledger, batch, NOW + 3600, stamp(NOW), "json")["duplicates"], 1)
        sent = []
        core.dispatch_one(self.ledger, NOW + 3600, sent.append)
        self.assertIn("Synthetic", sent[0]["body"])
        self.assertEqual(bridge.admit(self.ledger, batch, NOW + 7200, stamp(NOW))["duplicates"], 1)
        self.assertEqual(core.dispatch_one(self.ledger, NOW + 7200, sent.append), "empty")
        self.assertEqual(len(sent), 1)

    def test_postcondition_unknown_or_failed_never_completed(self):
        for postcondition in ("unknown", "failed"):
            with self.subTest(postcondition=postcondition):
                receipt = batch_at()["receipts"][0]
                receipt["postcondition"] = postcondition
                receipt["verification"] = "independently_verified"
                event = bridge.project(receipt)
                self.assertEqual((event["kind"], event["state"]), ("hold", "held"))
                self.assertTrue(event["action_required"])
                self.assertIn("Completion is not accepted", event["summary"])
                self.assertEqual(event["extensions"]["quietmesh.receipt"]["postcondition"], postcondition)

    def test_verified_required_postcondition_and_severity(self):
        receipt = batch_at()["receipts"][0]
        receipt.update(postcondition="verified", verification="independently_verified",
                       service="CI", type="build.result", subject="build-123")
        event = bridge.project(receipt)
        self.assertEqual((event["state"], event["verification"]), ("completed", "independently_verified"))
        self.assertIn("postcondition verified", event["summary"])
        receipt.update(outcome="failed", severity="critical")
        event = bridge.project(receipt)
        self.assertEqual((event["state"], event["severity"]), ("failed", "critical"))
        self.assertTrue(event["action_required"])

    def test_uncertain_and_operator_action_are_distinct(self):
        receipt = batch_at()["receipts"][0]
        receipt.update(outcome="uncertain", postcondition="unknown")
        event = bridge.project(receipt)
        self.assertEqual((event["kind"], event["state"], event["headline"]),
                         ("hold", "held", "Outcome uncertain"))
        receipt.update(outcome="action_required")
        with self.assertRaises(ValueError):
            bridge.project(receipt)
        receipt["action"] = "Review the supplied evidence"
        event = bridge.project(receipt)
        self.assertEqual((event["kind"], event["state"]), ("action", "action_required"))

    def test_replay_cutoff_is_fixed_and_explicit(self):
        old, new = batch_at(NOW - 100), batch_at(NOW)
        batch = {"schema": bridge.SCHEMA, "receipts": old["receipts"] + new["receipts"]}
        result = bridge.admit(self.ledger, batch, NOW, stamp(NOW - 50))
        self.assertEqual(result, {"created": 1, "duplicates": 0, "historical_skipped": 1})
        replay = bridge.admit(self.ledger, batch, NOW + 7200, stamp(NOW - 50))
        self.assertEqual(replay, {"created": 0, "duplicates": 1, "historical_skipped": 1})
        explicit = bridge.admit(self.ledger, batch, NOW + 7200, "--allow-historical")
        self.assertEqual(explicit, {"created": 1, "duplicates": 1, "historical_skipped": 0})
        with self.assertRaises(ValueError):
            bridge.prepare(batch, NOW, stamp(NOW + 10))

    def test_historical_cutoff_does_not_drop_outbox(self):
        batch = batch_at(NOW - 120)
        bridge.admit(self.ledger, batch, NOW, "--allow-historical")
        self.assertEqual(bridge.admit(self.ledger, batch, NOW, stamp(NOW))["historical_skipped"], 1)
        sent = []
        self.assertEqual(core.dispatch_one(self.ledger, NOW, sent.append), "accepted")
        self.assertEqual(len(sent), 1)

    def test_conflicting_receipt_rolls_back_entire_batch(self):
        first = batch_at()
        bridge.admit(self.ledger, first, NOW, stamp(NOW))
        altered = copy.deepcopy(first["receipts"][0])
        altered["summary"] = "Conflicting immutable content"
        new = batch_at()["receipts"][0]
        with self.assertRaises(core.EventConflict):
            bridge.admit(self.ledger, {"schema": bridge.SCHEMA, "receipts": [new, altered]},
                         NOW, stamp(NOW))
        self.assertEqual(core.inspect(self.ledger)["pending"], 1)
        self.assertEqual(bridge.admit(self.ledger, {"schema": bridge.SCHEMA, "receipts": [new]},
                                      NOW, stamp(NOW))["created"], 1)

    def test_capacity_rollback_and_noop_does_not_create_database(self):
        empty = {"schema": bridge.SCHEMA, "receipts": []}
        self.assertEqual(bridge.admit(self.ledger, empty, NOW, stamp(NOW))["created"], 0)
        self.assertFalse(self.ledger.exists())
        batch = batch_at()
        batch["receipts"].extend(batch_at()["receipts"])
        with patch.object(core, "MAX_EVENTS", 1), self.assertRaises(core.LedgerFull):
            bridge.admit(self.ledger, batch, NOW, stamp(NOW))
        self.assertEqual(core.inspect(self.ledger)["pending"], 0)

    def test_all_receipts_validated_before_any_write(self):
        batch = batch_at()
        invalid = batch_at(NOW - 200)["receipts"][0]
        invalid["outcome"] = "progress"
        batch["receipts"].append(invalid)
        with self.assertRaises(ValueError):
            bridge.admit(self.ledger, batch, NOW, stamp(NOW))
        self.assertFalse(self.ledger.exists())
        with self.assertRaises(ValueError):
            bridge.admit(self.ledger, batch_at(NOW + 10), NOW, "--allow-historical")
        self.assertFalse(self.ledger.exists())

    def test_schema_rejects_counter_only_missing_proof_and_bad_json(self):
        for key, value in (
            ("receipt_id", ""), ("outcome", "observed"), ("evidence", []),
            ("verification", "inferred"), ("source", "Bad Source"),
            ("postcondition", None), ("summary", "private\nlog"),
            ("severity", "unknown"),
        ):
            with self.subTest(key=key):
                batch = batch_at()
                batch["receipts"][0][key] = value
                with self.assertRaises(ValueError):
                    bridge.prepare(batch, NOW, stamp(NOW))
        with self.assertRaises(ValueError):
            bridge.load_batch(b'{"schema":1,"schema":2}')
        with self.assertRaises(ValueError):
            bridge.load_batch(b" " * (bridge.MAX_BATCH_BYTES + 1))
        with self.assertRaises(ValueError):
            bridge.prepare({"schema": bridge.SCHEMA, "receipts": batch_at()["receipts"] * 33},
                           NOW, stamp(NOW))

    def test_different_receipts_same_operation_not_deduplicated(self):
        first, second = batch_at()["receipts"][0], batch_at()["receipts"][0]
        self.assertEqual(first["operation_id"], second["operation_id"])
        self.assertNotEqual(bridge.project(first)["event_id"], bridge.project(second)["event_id"])
        self.assertEqual(bridge.admit(self.ledger, {"schema": bridge.SCHEMA, "receipts": [first, second]},
                                      NOW, stamp(NOW))["created"], 2)

    def test_preview_is_redacted_and_works_in_isolated_mode(self):
        batch = batch_at(NOW)
        batch["receipts"][0]["summary"] = "DO_NOT_PRINT"
        result = subprocess.run(
            [sys.executable, "-IB", str(SCRIPT), "preview-receipts", "--allow-historical"],
            input=json.dumps(batch), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=True, timeout=10,
        )
        self.assertEqual(json.loads(result.stdout), {"eligible": 1, "historical_skipped": 0,
                                                     "states": {"completed": 1}})
        self.assertNotIn("DO_NOT_PRINT", result.stdout)

    def test_synthetic_bridge_uses_real_ledger_and_replay(self):
        with (patch.object(notify, "EVENTS", self.ledger),
              patch.object(notify, "require_state_mount"),
              patch.object(notify, "now", return_value=NOW),
              patch.object(notify.os, "umask"),
              patch("builtins.print") as printed):
            notify.receipt_self_test("concise")
        output = " ".join(str(call) for call in printed.call_args_list)
        self.assertIn('"created": 1', output)
        self.assertIn('"duplicates": 1', output)
        self.assertEqual(core.inspect(self.ledger)["pending"], 1)


if __name__ == "__main__":
    unittest.main()
