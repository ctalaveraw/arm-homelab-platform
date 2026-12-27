"""Controller validation fixtures: no SSH, sudo, storage or host actions."""
import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "recovery-wave.py"
SPEC = importlib.util.spec_from_file_location("quietmesh_wave_runner", SCRIPT)
WAVE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WAVE)


class SourceCheckTests(unittest.TestCase):
    def setUp(self):
        self.material = {
            "work_id": "a" * 64,
            "identity": {"lv_uuid": "fixture"},
            "source": {"bytes": 4194304, "sha256": "b" * 64},
            "max_bound_bytes": 10,
        }
        self.approval = {"proposal_id": "c" * 64, "expires": 1000}
        self.preflight = {"qm_config_text_sha256": "d" * 64}
        self.result = {
            "ok": True,
            "host": "phy-home-srv-deb-proxmox-01",
            "proposal_id": self.approval["proposal_id"],
            "source_run_id": WAVE.fingerprint(self.approval),
            "fresh_source": self.material["source"],
            "source_identity": self.material["identity"],
            "source_rehashed": True,
            "alias_removed": True,
            "qm_config_text_sha256": self.preflight["qm_config_text_sha256"],
            "checked_at": 900,
            "capture_authorized": False,
            "release_authorized": False,
        }

    def test_fresh_check(self):
        WAVE.validate_fresh_receipt(self.result, self.approval, self.material, self.preflight)
        for key, value in (
            ("source_rehashed", False), ("alias_removed", False),
            ("checked_at", 1001), ("source_run_id", "e" * 64),
            ("capture_authorized", True), ("release_authorized", True),
            ("qm_config_text_sha256", "f" * 64),
        ):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                WAVE.validate_fresh_receipt(
                    {**self.result, key: value}, self.approval, self.material, self.preflight
                )

    def test_admission(self):
        admission = {
            **{k: self.material[k] for k in ("work_id", "identity", "source")},
            "fits_at_observation": True, "bound_bytes": 10,
            "reservation_state": "not_reserved",
            "execution_authorized": False, "release_authorized": False,
        }
        value = {
            "ok": True, "host": "proxmox-backup-server-01",
            "proposal_id": self.approval["proposal_id"], "admission": admission,
            "capture_authorized": False, "release_authorized": False,
        }
        WAVE.validate_pbs_preflight(value, self.approval["proposal_id"], self.material)
        for key, invalid in (
            ("bound_bytes", 11), ("fits_at_observation", False),
            ("reservation_state", "reserved"), ("execution_authorized", True),
        ):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                WAVE.validate_pbs_preflight(
                    {**value, "admission": {**admission, key: invalid}},
                    self.approval["proposal_id"], self.material,
                )


if __name__ == "__main__":
    unittest.main()
