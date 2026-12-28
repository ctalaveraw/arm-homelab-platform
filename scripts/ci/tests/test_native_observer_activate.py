import importlib.util
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "quietmesh/native-observer-activate.py"
spec = importlib.util.spec_from_file_location("activate", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ActivationTests(unittest.TestCase):
    def sample(self, time, ok=True):
        return json.dumps(
            {
                "version": 1,
                "target": "pve",
                "hostname": "node",
                "observed_at": time.isoformat(),
                "sections": {
                    "block": {"ok": ok},
                    "kernel_storage_events": {"ok": True},
                    "hba_links": {"ok": True},
                },
            }
        ).encode()

    def test_execstart_policy_real_systemd_record(self):
        prior = (
            "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I "
            "/usr/local/libexec/quietmesh-observe.py pve --lvm ; ignore_errors=no ; "
            "start_time=[Mon 2026-12-28 04:37:19 EST] ; "
            "stop_time=[Mon 2026-12-28 04:37:20 EST] ; pid=981000 ; code=exited ; status=0 }"
        )
        current = (
            prior.replace("04:37:19", "04:39:51")
            .replace("04:37:20", "04:39:52")
            .replace("981000", "982617")
        )
        self.assertNotEqual(prior, current)
        self.assertEqual(
            module.execstart_policy(prior, "pve"),
            module.execstart_policy(current, "pve"),
        )
        with patch.object(
            module,
            "system",
            side_effect=["active", "enabled", prior, "active", "enabled", current],
        ):
            self.assertEqual(module.state(), module.state())
        without_lvm = current.replace(" pve --lvm", " pve")
        self.assertNotEqual(
            module.execstart_policy(current, "pve"),
            module.execstart_policy(without_lvm, "pve"),
        )
        for bad in (
            current.replace("ignore_errors=no", "ignore_errors=yes"),
            current.replace(" pve --lvm", " pve --lvm --extra"),
            current.replace("path=/usr/bin/python3", "path=/bin/sh"),
            current + " " + current,
            current.replace(" pve --lvm", " pbs --lvm"),
        ):
            with self.assertRaises(ValueError):
                module.execstart_policy(bad, "pve")
        self.assertIn(
            " pbs --lvm",
            module.execstart_policy(current.replace(" pve --lvm", " pbs --lvm"), "pbs"),
        )

    def test_failure_label_omits_subprocess_payload(self):
        import subprocess

        exc = subprocess.CalledProcessError(1, ["secret"], stderr="secret")
        self.assertEqual(module.failure_label(exc), "CalledProcessError(exit=1)")
        self.assertEqual(
            module.failure_label(ValueError("unit policy drift")),
            "ValueError(unit policy drift)",
        )
        self.assertEqual(module.failure_label(ValueError("secret")), "ValueError")

    def test_parity(self):
        now = datetime.now(UTC)
        prior = self.sample(now - timedelta(seconds=60))
        module.parity(prior, self.sample(now), "node", now)
        for current in (
            self.sample(now, False),
            prior,
            self.sample(now - timedelta(seconds=121)),
        ):
            with self.assertRaises(ValueError):
                module.parity(prior, current, "node", now)
        with self.assertRaises(ValueError):
            module.parity(prior, self.sample(now), "other", now)

    def test_existing_lock_no_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lock"
            path.touch(mode=0o600)
            info = path.stat()
            if os.geteuid() == 0:
                with (
                    module.locked(path, info.st_dev, info.st_ino),
                    self.assertRaises(BlockingIOError),
                    module.locked(path, info.st_dev, info.st_ino),
                ):
                    pass
            with (
                self.assertRaises(ValueError),
                module.locked(path, info.st_dev, info.st_ino + 1),
            ):
                pass
            with (
                self.assertRaises(FileNotFoundError),
                module.locked(path.with_name("missing"), info.st_dev, info.st_ino),
            ):
                pass
            self.assertFalse(path.with_name("missing").exists())
            self.assertEqual(path.stat().st_ino, info.st_ino)

    def test_stage_path(self):
        self.assertEqual(
            module.receipt_path("a" * 40),
            module.ROOT + "/quietmesh-release-" + "a" * 40,
        )

    def test_pbs_parity(self):
        now = datetime.now(UTC)

        def sample(t, ok=True):
            return json.dumps(
                {
                    "version": 1,
                    "target": "pbs",
                    "hostname": "node",
                    "observed_at": t.isoformat(),
                    "sections": {
                        k: {"ok": ok}
                        for k in (
                            "pbs_datastores",
                            "pbs_snapshot_inventory",
                            "pbs_api_inventory",
                            "pbs_tasks",
                        )
                    },
                }
            ).encode()

        previous = sample(now - timedelta(seconds=30))
        module.parity(previous, sample(now), "node", now, "pbs")
        with self.assertRaises(ValueError):
            module.parity(previous, sample(now, False), "node", now, "pbs")

    def test_pbs_quiescence(self):
        from types import SimpleNamespace

        info = SimpleNamespace(st_mode=0o100755, st_uid=0)
        config = b'{"name":"vault-01","path":"/srv/backup/pbs/consolidation/store","maintenance-mode":"read-only"}'
        with (
            patch.object(module.Path, "lstat", return_value=info),
            patch.object(module.subprocess, "run"),
            patch.object(
                module.subprocess, "check_output", side_effect=[config, b"[]"]
            ),
        ):
            module.pbs_quiescence()
        with (
            patch.object(module.Path, "lstat", return_value=info),
            patch.object(module.subprocess, "run"),
            patch.object(
                module.subprocess, "check_output", side_effect=[config, b"[{}]"]
            ),
            self.assertRaises(ValueError),
        ):
            module.pbs_quiescence()
