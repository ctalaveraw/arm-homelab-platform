"""Controller capture preflight transports only the private receipt between hosts."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "recovery-wave.py"
if not SCRIPT.exists():
    SCRIPT = Path(__file__).with_name("recovery-wave.py")
SPEC = importlib.util.spec_from_file_location("capture_preflight", SCRIPT)
wave = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wave)


class CapturePreflightTests(unittest.TestCase):
    def test_private_receipt_transport_and_no_authority(self):
        material = {"work_id": "a" * 64, "volume": "vmdata-bulk:vm-100-disk-2", "identity": {"lv_uuid": "fixture"}, "source": {"bytes": 4194304, "sha256": "b" * 64}, "max_bound_bytes": 10}
        key = wave.fingerprint(material)
        plan = {
            "ok": True,
            "release_authorized": False,
            "capture_canary": {
                "state": "preflight_required", "material": material, "proposal_id": key
            },
            "queue": [{"work_id": material["work_id"]}],
        }
        source = {"chunks": ["private-chunk-marker"]}
        base_result = {"ok": True, "proposal_id": key, "capture_authorized": False, "release_authorized": False}
        pve = {**base_result, "host": "phy-home-srv-deb-proxmox-01", "source_receipt": source}
        pbs = {**base_result, "host": "proxmox-backup-server-01", "admission": {**{k: material[k] for k in ("work_id", "identity", "source")}, "fits_at_observation": True, "bound_bytes": 10, "reservation_state": "not_reserved", "execution_authorized": False, "release_authorized": False}}
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with (
                patch.object(wave, "BASE", base),
                patch.object(wave, "run", return_value=SimpleNamespace(stdout=json.dumps(plan).encode())),
                patch.object(wave, "release_path", return_value=Path("/srv/apps/quietmesh-mcp/releases/" + "b" * 40)),
                patch.object(wave, "connect"),
                patch.object(wave, "remote", side_effect=[json.dumps(pve).encode(), json.dumps(pbs).encode()]) as remote,
                patch("builtins.input", return_value="PREFLIGHT"),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                wave.capture_preflight()
            self.assertNotIn("source", json.loads(remote.call_args_list[0].args[3]))
            self.assertEqual(json.loads(remote.call_args_list[1].args[3])["source"], source)
            receipt = next(base.glob("preflight-*.json"))
            self.assertNotIn("private-chunk-marker", receipt.read_text())
            self.assertNotIn("private-chunk-marker", output.getvalue())
            self.assertFalse(json.loads(receipt.read_text())["capture_authorized"])
            self.assertEqual(json.loads(receipt.read_text())["reservation_state"], "not_reserved")

