"""Placement staging contract fixtures only; no root filesystem writes."""

import hashlib
import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "quietmesh" / "native-release-stage.py"
SPEC = importlib.util.spec_from_file_location("native_stage", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class NativeStageTests(unittest.TestCase):
    def test_role_specific_capacity(self):
        pbs = "/srv/recovery/pbs01/engineering"
        pve = "/srv/recovery/pve01/engineering"

        def sample(gib, inodes=1024):
            return SimpleNamespace(
                f_bavail=gib * 1024**2, f_frsize=1024, f_favail=inodes
            )

        MODULE.capacity_floor(pbs, sample(21))
        MODULE.capacity_floor(pbs, sample(8))
        MODULE.capacity_floor(pve, sample(40))
        for role, free, inodes in (
            (pbs, 7, 1024),
            (pbs, 21, 1023),
            (pve, 21, 1024),
            ("/srv/backup", 99, 1024),
        ):
            with self.assertRaises(ValueError):
                MODULE.capacity_floor(role, sample(free, inodes))

    def test_prepare_refuses_other_role_and_wrong_host(self):
        with (
            patch.object(MODULE.os, "geteuid", return_value=0),
            patch.object(
                MODULE.os, "uname", return_value=SimpleNamespace(nodename="pbs")
            ),
            patch.object(MODULE.os, "mkdir") as mkdir,
        ):
            for path, host, role in (
                ("/srv/recovery/pve01/engineering", "pbs", "pve01"),
                ("/srv/recovery/pbs01/control", "pbs", "pbs01"),
                ("/srv/recovery/pbs01/engineering", "other", "pbs01"),
            ):
                with self.assertRaises(ValueError):
                    MODULE.prepare_engineering(path, "uuid", host, role)
            mkdir.assert_not_called()

    def test_prepare_checks_mount_before_creation_and_never_creates_lock(self):
        from contextlib import nullcontext

        root = "/srv/recovery/pbs01/engineering"
        with (
            patch.object(MODULE.os, "geteuid", return_value=0),
            patch.object(
                MODULE.os, "uname", return_value=SimpleNamespace(nodename="pbs")
            ),
            patch.object(MODULE, "directory", return_value=nullcontext(10)),
            patch.object(MODULE, "admit", side_effect=ValueError("wrong mount")),
            patch.object(MODULE.os, "mkdir") as mkdir,
        ):
            with self.assertRaises(ValueError):
                MODULE.prepare_engineering(root, "uuid", "pbs", "pbs01")
            mkdir.assert_not_called()
        with (
            patch.object(MODULE.os, "geteuid", return_value=0),
            patch.object(
                MODULE.os, "uname", return_value=SimpleNamespace(nodename="pbs")
            ),
            patch.object(MODULE, "directory", return_value=nullcontext(10)),
            patch.object(MODULE, "admit") as admit,
            patch.object(
                MODULE.os,
                "open",
                side_effect=[
                    FileNotFoundError,
                    11,
                    FileNotFoundError,
                    12,
                    FileNotFoundError,
                    13,
                ],
            ),
            patch.object(
                MODULE.os,
                "fstat",
                return_value=SimpleNamespace(st_uid=0, st_mode=0o700),
            ),
            patch.object(MODULE.os, "mkdir") as mkdir,
            patch.object(MODULE.os, "close"),
            patch.object(MODULE.os, "fsync"),
        ):
            result = MODULE.prepare_engineering(root, "uuid", "pbs", "pbs01")
            self.assertEqual(
                [c.args[0] for c in mkdir.call_args_list],
                ["recovery", "pbs01", "engineering"],
            )
            self.assertEqual(admit.call_count, 4)
            self.assertFalse(result["lock_created"])
            self.assertFalse(result["activated"])
            self.assertFalse(result["execution_authorized"])

    def test_manifest(self):
        good = {
            "revision": "a" * 40,
            "files": {"host_observe.py": "b" * 64, "upgrade-host-observer": "c" * 64},
        }
        raw = json.dumps(good).encode()
        pin = hashlib.sha256(raw).hexdigest()
        self.assertEqual(MODULE.manifest(raw, pin), good)
        with self.assertRaises(ValueError):
            MODULE.manifest(raw, "0" * 64)
        good["files"]["../../etc/passwd"] = "a" * 64
        raw = json.dumps(good).encode()
        with self.assertRaises(ValueError):
            MODULE.manifest(raw, hashlib.sha256(raw).hexdigest())

    def test_no_unreviewed_path(self):
        for path in ("/", "/srv/../root", "/srv//recovery", "relative"):
            with self.assertRaises(ValueError), MODULE.directory(path):
                pass

    def test_full_stage_recheck(self):
        payload = {name: name.encode() for name in MODULE.FILES}
        raw = json.dumps(
            {
                "revision": "a" * 40,
                "files": {
                    name: hashlib.sha256(data).hexdigest()
                    for name, data in payload.items()
                },
            }
        ).encode()
        pin = hashlib.sha256(raw).hexdigest()
        files = {**payload, "manifest.json": raw, "STAGED": (pin + "\n").encode()}
        with (
            patch.object(MODULE, "read_file", side_effect=lambda fd, name: files[name]),
            patch.object(MODULE.os, "listdir", side_effect=lambda fd: list(files)),
        ):
            self.assertEqual(MODULE.verify_contents(1, pin, "a" * 40), len(payload))
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "b" * 40)
            files["STAGED"] = b"wrong"
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "a" * 40)
            files["STAGED"] = (pin + "\n").encode()
            files["host_observe.py"] = b"changed"
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "a" * 40)
            files["host_observe.py"] = payload["host_observe.py"]
            files["unexpected"] = b"unexpected"
            with self.assertRaises(ValueError):
                MODULE.verify_contents(1, pin, "a" * 40)
