"""Offline operator capture workflow checks."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("recovery_wave", Path(__file__).resolve().parents[2] / "quietmesh/recovery-wave.py")
wave = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wave)


class CaptureWriterTests(unittest.TestCase):
    def test_exact_rows_and_history_gate(self):
        rows = [{"work_id": f"{i:064x}", "volume": f"vmdata-bulk:vm-100-disk-{i}", "source_receipt": {"bytes": 4194304, "sha256": "a" * 64}, "logical_bytes": 4194304, "vmid": 100, "operator_phase": "admission_observed_recheck_required", "candidates": []} for i in range(30)]
        scope = {"plan_id": "p", "rows": [{"work_id": r["work_id"], "volume": r["volume"], "source": r["source_receipt"]} for r in rows]}
        plan = {"ok": True, "inventory_complete": True, "release_authorized": False, "plan_id": "p", "queue": rows}
        self.assertEqual(wave.capture_rows(plan, scope), rows)
        rows[9]["candidates"] = [{"comparison": "match"}]
        with self.assertRaisesRegex(RuntimeError, "historical candidate"):
            wave.capture_rows(plan, scope)

    def test_no_replay_after_publication_hold(self):
        rows = [{"work_id": "a" * 64}, {"work_id": "b" * 64}]
        approval = {"work_ids": [r["work_id"] for r in rows], "row_sha256": [wave.fingerprint(r) for r in rows], "expires": 9999999999, "release": "c" * 40}
        values = {"approval.json": approval, "rows.json": rows, "predecessor.json": {"count": 90}}
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path = base / ("capture-" + wave.fingerprint(approval))
            path.mkdir()
            with (
                patch.object(wave, "BASE", base),
                patch.object(wave, "private_read", side_effect=lambda p, _: json.dumps(values[p.name]).encode()),
                patch.object(wave, "remote"),
                patch.object(wave, "note"),
                patch.object(wave, "capture_pair", return_value={"count": 91}) as pair,
                patch.object(wave, "ssh_base", return_value=["ssh"]),
                patch.object(wave.subprocess, "run", return_value=SimpleNamespace(returncode=1)),
                self.assertRaisesRegex(RuntimeError, "terminal publication held"),
            ):
                wave.capture_worker(path)
            pair.assert_called_once()
            self.assertFalse((path / "complete").exists())
