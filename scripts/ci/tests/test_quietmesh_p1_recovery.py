"""Offline replay fence and standalone publisher packaging."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

PLATFORM = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("recovery_wave", PLATFORM / "scripts/quietmesh/recovery-wave.py")
wave = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wave)


class P1RecoveryTests(unittest.TestCase):
    def test_worker_reentry_rejected_before_transport(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            row = {"work_id": "a" * 64}
            approval = {"work_ids": [row["work_id"]], "row_sha256": [wave.fingerprint(row)]}
            path = base / ("capture-" + wave.fingerprint(approval))
            path.mkdir(mode=0o700)
            for name, value in (("approval", approval), ("rows", [row]), ("predecessor", {"count":89})):
                wave.write(path / (name + ".json"), json.dumps(value).encode())
                (path / (name + ".json")).chmod(0o600)
            wave.write(path / "worker-started", b"started\n")
            with (patch.object(wave, "BASE", base),
                  patch.object(wave, "remote") as remote,
                  self.assertRaisesRegex(RuntimeError, "already started")):
                wave.capture_worker(path)
            remote.assert_not_called()

    def test_publisher_modules_follow_sealed_release(self):
        tasks = yaml.safe_load((PLATFORM / "ansible/tasks/quietmesh-terminal.yml").read_text())
        by_name = {task["name"]: task for task in tasks}
        inspect = by_name["Inspect sealed P1 terminal modules"]
        self.assertEqual(inspect["loop"], ["capture_reconcile.py", "journal_checkpoint.py"])
        install = by_name["Install P1 terminal modules when supplied by sealed release"]
        self.assertTrue(install["ansible.builtin.copy"]["remote_src"])
        self.assertEqual(install["when"], "item.stat.exists")
        rollback = by_name["Remove stale P1 terminal modules on rollback"]
        self.assertEqual(rollback["ansible.builtin.file"]["state"], "absent")
        self.assertEqual(rollback["when"], "not item.stat.exists")
        names = list(by_name)
        self.assertLess(names.index(install["name"]), names.index("Verify installed receipt producer imports"))
