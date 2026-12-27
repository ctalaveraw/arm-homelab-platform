"""Offline boot evidence and target review boundaries; no service or provider calls."""
# ruff: noqa: I001
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notify import notify

import notification_operational_evidence as ops


def checkpoint():
    return {"schema": ops.SCHEMA, "host": "home-phy-srv-deb-gitops-controller-01", "boot_id": "old",
            "captured_at": 1, "state_mount_uuid": "fixture-uuid", "authorization_sha256": "auth", "source": "fixture", "stream": "stream",
            "terminal_cursor": 1, "row_digests": ["row1"], "units": ops.expected_units(),
            "data": {"events": {"event1": ["digest", "accepted", 1, 1]},
                     "sources": {"fixture": ["stream", 0, "cutoff", 1, 0, "last"]},
                     "fences": {"attempt": "receipt"}, "retirements": {},
                     "baselines": {"scope": ["attempt", 1, "sample", 1]}}}


class OperationalEvidenceTests(unittest.TestCase):
    def test_boot_continuity_allows_new_legitimate_events(self):
        before = checkpoint()
        after = copy.deepcopy(before)
        after.update(boot_id="new", captured_at=2, terminal_cursor=2, row_digests=["row1", "row2"])
        after["data"]["events"]["event2"] = ["new", "pending", 0, None]
        after["data"]["sources"]["fixture"][3:] = [2, 1, "next"]
        result = ops.compare(before, after)
        self.assertEqual(result["new_events"], 1)
        self.assertEqual(result["fences_preserved"], 1)
        self.assertFalse(result["exactly_once_proven"])

    def test_boot_holds_on_missing_or_changed_evidence(self):
        before = checkpoint()
        for change in (
            lambda x: x.update(boot_id="old"),
            lambda x: x.update(authorization_sha256="different"),
            lambda x: x.update(state_mount_uuid="different"),
            lambda x: x.update(row_digests=["different"]),
            lambda x: x["data"]["events"].clear(),
            lambda x: x["data"]["events"]["event1"].__setitem__(3, 2),
            lambda x: x["data"]["sources"]["fixture"].__setitem__(3, 0),
            lambda x: x["data"]["fences"].clear(),
            lambda x: x["data"]["baselines"]["scope"].__setitem__(1, 2),
            lambda x: x["units"].clear(),
        ):
            after = copy.deepcopy(before)
            after.update(boot_id="new", captured_at=2)
            change(after)
            with self.assertRaises(ValueError):
                ops.compare(before, after)

    def test_private_target_review_does_not_create_directory(self):
        with tempfile.TemporaryDirectory() as path:
            mount = Path(path)
            destination = mount / "quietmesh-notify"
            with patch.object(ops.backup, "target_root", return_value=destination) as target:
                report = ops.target_review(mount, "fixture")
            target.assert_called_once_with(mount, "fixture", create=False)
            self.assertEqual(report["existing_bundles"], 0)
            self.assertFalse(destination.exists())

    def test_unit_readiness_requires_actual_service_execution(self):
        def show(args):
            if args[2].endswith(".timer"):
                return "LoadState=loaded\nActiveState=active\nUnitFileState=enabled"
            return ("LoadState=loaded\nResult=success\nExecMainStatus=0\n"
                    "ExecMainStartTimestampMonotonic=42\nExecMainExitTimestampMonotonic=43")

        with patch.object(ops.backup, "command", side_effect=show):
            result = ops.unit_health()
        self.assertTrue(result["quietmesh-notify-send.service"]["ran_this_boot"])
        with patch.object(ops.backup, "command", side_effect=lambda args: show(args).replace("=42", "=0")), \
                self.assertRaises(ValueError):
            ops.unit_health()

    def test_readonly_projection_from_verified_fixture(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            events, prog = root / "events", root / "progress"
            source = "fixture.source"
            snapshot = {"schema": notify.trusted_source.SCHEMA, "source": source,
                        "stream": "a" * 32, "published_at": notify.dt.datetime.fromtimestamp(
                            1798271000, notify.dt.timezone.utc).isoformat(), "rows": []}
            approval = {**notify.trusted_source.candidate(snapshot, 1798271000), "activation_authorized": True}
            notify.sources.activate(events, source, snapshot["stream"], 0, approval["cutoff"], 1798271000)
            events.chmod(0o600)
            receipt = notify.receipt_test_batch(1798271000)["receipts"][0]
            receipt.update(source=source, receipt_id="b" * 64)
            fence = {key: receipt[key] for key in ("source", "receipt_id", "operation_id", "correlation_id",
                                                  "occurred_at")}
            fence.update(attempt=1, outcome="completed")
            snapshot["rows"].append({"row": {"cursor": 1, "origin": "native", "delivery_eligible": True,
                                             "receipt": receipt}, "fence": fence})
            notify.trusted_source.admit_verified_snapshot(events, prog, snapshot, approval, 1798271000)
            before = (events.read_bytes(), prog.read_bytes())
            data = ops.validated_databases(events, prog)
            self.assertEqual(data["receipts"][0]["receipt_id"], "b" * 64)
            self.assertEqual(len(data["fences"]), 1)
            self.assertEqual(data["sources"][source][3], 1)
            self.assertEqual(before, (events.read_bytes(), prog.read_bytes()))

            # Exercise the actual independent manifest and paired verifier together.
            pair_root = root / "pairs"
            saved = notify.archive.export_pair(events, prog, pair_root)
            pair = pair_root / saved["archive"]
            self.assertTrue(notify.archive.verify_pair(pair, rehearse=True)["restore_rehearsed"])
            destination = root / "independent"
            destination.mkdir(mode=0o700)
            stage = destination / ".staging-fixture"
            stage.mkdir(mode=0o700)
            files = {}
            for file in pair.iterdir():
                name = "pair/" + file.name
                files[name] = ops.backup.write_item(stage, name, file.read_bytes())
            for index in range(3):
                name = f"evidence/fixture-{index}"
                files[name] = ops.backup.write_item(stage, name, b"fixture")
            report = ops.backup.finalize(stage, destination, files,
                                         {"pair_restore_rehearsed": True, "terminal_cursor": 1}, os.geteuid())
            actual_verify = ops.backup.verify_bundle
            with patch.object(ops.backup, "target_root", return_value=destination), \
                    patch.object(ops.backup, "verify_bundle",
                                 side_effect=lambda path, sha: actual_verify(path, sha, os.geteuid())):
                checked = ops.verify_checkpoint(root, "fixture", report["manifest_sha256"])
                self.assertEqual(checked["paired_terminal_events"], 1)
                self.assertEqual(checked["verified_files"], 6)
                (destination / report["checkpoint"] / "evidence/fixture-0").write_bytes(b"damaged")
                with self.assertRaises(ValueError):
                    ops.verify_checkpoint(root, "fixture", report["manifest_sha256"])
