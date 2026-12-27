"""Offline native progress hooks: no network or controller changes."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("recovery_wave", ROOT / "scripts/quietmesh/recovery-wave.py")
wave = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wave)


class NativeProgressTests(unittest.TestCase):
    def pair(self, verified=True):
        work = "a" * 64
        approval = {"action": "capture02-canary"}
        row = {"work_id": work, "source_receipt": {"bytes": 4194304, "sha256": "b" * 64}}
        prior = {"count": 89}
        request = {"approval": approval, "row": row, "predecessor": prior}
        run = wave.fingerprint({"approval": approval, "work_id": work})
        export = {"run_id": run, "receipt": {"source": row["source_receipt"]}}
        pbs = {"run_id": run, "work_id": work, "request_sha256": wave.fingerprint(request),
               "source": row["source_receipt"], "predecessor": prior, "successor": {"count": 90},
               "restored": {"disk.img": row["source_receipt"]}, "verified": verified,
               "protected": True, "writer_revoked": True, "vault_read_only": True, "scratch_removed": True,
               "release_authorized": False}
        pve = {"run_id": run, "work_id": work, "source": row["source_receipt"], "source_retained": True,
               "alias_removed": True, "release_authorized": False}
        process = MagicMock()
        process.__enter__.return_value = process
        process.stdout.readline.side_effect = [json.dumps(export).encode(), json.dumps(pve).encode()]
        process.wait.return_value = 0
        process.poll.return_value = 0
        seen = []
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(wave, "ssh_base", return_value=["ssh"]),
              patch.object(wave, "capture_command", return_value="fixed"),
              patch.object(wave.subprocess, "Popen", return_value=process),
              patch.object(wave, "remote", return_value=json.dumps(pbs).encode()),
              patch.object(wave, "progress_checkpoint", side_effect=lambda w, r, stage, digest: seen.append((w, r, stage, digest))),
              patch.object(wave, "write", side_effect=lambda path, raw: seen.append(("receipt", path.name)))):
            if verified:
                self.assertEqual(wave.capture_pair(Path(temp), approval, row, prior), {"count": 90})
                self.assertEqual([value[2] for value in seen if len(value) == 4], [0, 1, 2, 3])
                self.assertEqual(seen[-2], ("receipt", work + ".json"))
                for value in seen:
                    if len(value) == 4:
                        self.assertEqual(value[:2], (work, run))
                        self.assertRegex(value[3], r"^[a-f0-9]{64}$")
            else:
                with self.assertRaisesRegex(RuntimeError, "PBS capture evidence"):
                    wave.capture_pair(Path(temp), approval, row, prior)
                self.assertEqual([value[2] for value in seen], [0, 1])

    def test_positive_real_checkpoint_order(self):
        self.pair()

    def test_rejected_pbs_never_advances_progress(self):
        self.pair(verified=False)

    def test_clear_on_terminal_import_hold(self):
        row = {"work_id": "a" * 64}
        approval = {"work_ids": [row["work_id"]], "row_sha256": [wave.fingerprint(row)], "expires": 9999999999, "release": "c" * 40}
        values = {"approval.json": approval, "rows.json": [row], "predecessor.json": {"count": 89}}
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            path = base / ("capture-" + wave.fingerprint(approval))
            path.mkdir()
            with (patch.object(wave, "BASE", base), patch.object(wave, "private_read", side_effect=lambda p, _: json.dumps(values[p.name]).encode()),
                  patch.object(wave, "remote"), patch.object(wave, "note"), patch.object(wave, "capture_pair", return_value={"count": 90}) as pair,
                  patch.object(wave, "ssh_base", return_value=["ssh"]), patch.object(wave.subprocess, "run", return_value=SimpleNamespace(returncode=1)),
                  patch.object(wave, "progress_clear") as clear, self.assertRaisesRegex(RuntimeError, "terminal publication held")):
                wave.capture_worker(path)
            pair.assert_called_once()
            clear.assert_called_once_with(row["work_id"], wave.fingerprint({"approval": approval, "work_id": row["work_id"]}))
            self.assertFalse((path / "complete").exists())

    def test_source_playbook_private_and_sealed_rollback(self):
        tasks = yaml.safe_load((ROOT / "ansible/playbooks/quietmesh-eligible-source.yml").read_text())[0]["tasks"]
        by_name = {task["name"]: task for task in tasks}
        directories = by_name["Prepare strictly separated local source directories"]["loop"]
        self.assertIn({"path": "{{ eligible_root }}/progress-private", "owner": "runner", "group": "runner", "mode": "0700"}, directories)
        names = list(by_name)
        self.assertLess(names.index("Install progress publisher from the same sealed release when present"), names.index("Install separate source publisher from reviewed sealed release"))
        self.assertEqual(by_name["Remove stale progress module on deliberate rollback"]["when"], "not quietmesh_progress_module.stat.exists")
        self.assertEqual(by_name["Remove stale progress projection on deliberate rollback"]["ansible.builtin.file"]["state"], "absent")


if __name__ == "__main__":
    unittest.main()
