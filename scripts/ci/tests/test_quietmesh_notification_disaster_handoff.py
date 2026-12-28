"""Isolated transfer, encrypted-material and PBS package tests; no live hosts."""
# ruff: noqa: I001
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_quietmesh_notification_checkpoint_review as fixtures

import notification_credential_custody as credentials
import notification_custody as custody
import notification_pbs_custody as pbs
import notification_recovery_backup as backup
import notification_route_control as control


class DisasterHandoffTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CheckpointReviewTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.add_route()
        self.bundle, self.manifest = self.fixture.bundle()
        self.root = self.fixture.root
        self.route = credentials.route_for(self.bundle, self.manifest)
        self.token = b"synthetic-token-for-tests-only"
        self.document = {"schema": control.SCHEMA, "authority_sha256": self.route["authority_sha256"],
                         "grant": None, "credentials": [{"ref": "fixture", "revision": "v1", "slot": "token",
                                                         "sha256": hashlib.sha256(self.token).hexdigest()}]}
        self.material, self.report = credentials.material(self.manifest, self.route, self.document,
                                                          lambda _: self.token)
        self.identity = self.root / "fixture-identity"
        self.identity.write_text("AGE-SECRET-KEY-1" + "A" * 58 + "\n")
        self.identity.chmod(0o600)
        # Fake ciphertext is only for isolated parser/transport tests, not crypto acceptance.
        self.capsule = self.root / "fixture.age"
        self.capsule.write_bytes(b"age-encryption.org/v1\nfixture-only")
        self.capsule.chmod(0o600)
        self.capsule_sha = hashlib.sha256(self.capsule.read_bytes()).hexdigest()

    def test_material_bound_to_current_control_and_all_slots(self):
        self.assertEqual(self.report["slots_verified"], 1)
        self.assertNotIn(self.token.decode(), json.dumps(self.report))
        for change in ("manifest", "authority", "slot", "credential", "grant"):
            value = json.loads(self.material)
            if change == "manifest":
                value["manifest_sha256"] = "a" * 64
            elif change == "authority":
                value["control"]["authority_sha256"] = "b" * 64
            elif change == "slot":
                value["slots"]["unexpected"] = value["slots"]["token"]
            elif change == "credential":
                value["slots"]["token"] = "YQ=="
            else:
                value["control"]["grant"] = {}
            with self.subTest(change=change), self.assertRaises(ValueError):
                credentials.validate_material(value, self.manifest, self.route)

    def test_ciphertext_only_publish_no_overwrite(self):
        output = self.root / "new.age"
        ciphertext = self.capsule.read_bytes()
        self.assertEqual(credentials.publish_ciphertext(output, ciphertext), self.capsule_sha)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            credentials.publish_ciphertext(output, ciphertext)
        self.assertEqual(output.read_bytes(), ciphertext)
        with self.assertRaises(ValueError):
            credentials.publish_ciphertext(self.root / "plaintext.age", self.material)

    def test_verification_pinned_and_no_diagnostics_secret(self):
        with patch.object(credentials, "age_run", return_value=self.material) as decrypt:
            result = credentials.verify(self.capsule, self.capsule_sha, self.identity,
                                        self.manifest, self.route)
            self.assertTrue(result["decryption_rehearsed"])
            self.assertFalse(result["provider_contacted"])
            self.assertNotIn(self.token.decode(), json.dumps(result))
            with self.assertRaises(ValueError):
                credentials.verify(self.capsule, "0" * 64, self.identity, self.manifest, self.route)
            self.assertEqual(decrypt.call_count, 1)
        self.identity.chmod(0o644)
        with patch.object(credentials, "age_run") as decrypt, self.assertRaises(ValueError):
            credentials.verify(self.capsule, self.capsule_sha, self.identity, self.manifest, self.route)
        decrypt.assert_not_called()

    def test_native_age_roundtrip_if_installed(self):
        if not (Path(credentials.AGE).is_file() and shutil.which("age-keygen")):
            if os.environ.get("QUIETMESH_REQUIRE_NATIVE_AGE") == "1":
                self.fail("native age binaries required by custody CI")
            self.skipTest("native age binaries not available; no crypto acceptance claimed")
        key = self.root / "real-fixture-key"
        subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
        key.chmod(0o600)
        recipient = subprocess.run(["age-keygen", "-y", str(key)], check=True,
                                   capture_output=True, text=True).stdout.strip()
        ciphertext = credentials.age_run(["--encrypt", "--recipient", recipient], self.material)
        output = self.root / "real-fixture.age"
        digest = credentials.publish_ciphertext(output, ciphertext)
        result = credentials.verify(output, digest, key, self.manifest, self.route)
        self.assertTrue(result["decryption_rehearsed"])
        # Reuse real ciphertext in a full private package and disposable readback.
        tar = self.root / "native-transfer.tar"
        packed = custody.pack(self.bundle, tar, self.manifest)
        package = self.root / "native-pbs-input"
        report = pbs.prepare(tar, packed["tar_sha256"], self.manifest, output,
                             digest, key, package)
        restored = self.root / "native-readback"
        shutil.copytree(package, restored)
        verified = pbs.verify(restored, report["receipt_sha256"], key)
        self.assertEqual(verified["state"], "pbs_package_rehearsed")
        self.assertFalse(verified["pbs_contacted"])
        self.assertFalse(verified["production_restore_authorized"])
        self.assertEqual({item.name for item in restored.iterdir()},
                         {"checkpoint.tar", "credentials.age", "receipt.json"})
        wrong_key = self.root / "wrong-native-key"
        subprocess.run(["age-keygen", "-o", str(wrong_key)], check=True, capture_output=True)
        wrong_key.chmod(0o600)
        with self.assertRaises(subprocess.CalledProcessError):
            pbs.verify(restored, report["receipt_sha256"], wrong_key)
        self.assertNotIn(self.token, (restored / "credentials.age").read_bytes())

    def test_pbs_package_prepare_and_restored_verification(self):
        tar = self.root / "transfer.tar"
        output = self.root / "pbs-input"
        packed = custody.pack(self.bundle, tar, self.manifest)
        with patch.object(credentials, "age_run", return_value=self.material):
            result = pbs.prepare(tar, packed["tar_sha256"], self.manifest, self.capsule,
                                 self.capsule_sha, self.identity, output)
            self.assertFalse(result["pbs_contacted"])
            restored = self.root / "restored"
            shutil.copytree(output, restored)
            verified = pbs.verify(restored, result["receipt_sha256"], self.identity)
            self.assertEqual(verified["terminal_cursor"], 1)
            self.assertFalse(verified["pbs_snapshot_verified"])
            self.assertEqual({item.name for item in restored.iterdir()}, {"checkpoint.tar", "credentials.age", "receipt.json"})
            with self.assertRaises(FileExistsError):
                pbs.prepare(tar, packed["tar_sha256"], self.manifest, self.capsule,
                            self.capsule_sha, self.identity, output)
            (restored / "credentials.age").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                pbs.verify(restored, result["receipt_sha256"], self.identity)

    def test_recovery_identity_requires_distinct_filesystem_and_two_rehearsals(self):
        package = self.root / "package"
        package.mkdir(mode=0o700)
        recovery = self.root / "recovery-key"
        recovery.write_bytes(self.identity.read_bytes())
        recovery.chmod(0o600)
        with patch.object(pbs, "verify") as verify, self.assertRaises(ValueError):
            pbs.verify_recovery_identity(package, "a" * 64, self.identity, recovery)
        verify.assert_not_called()
        # Simulate device separation; real crypto remains covered by native CI.
        original = Path.stat

        def separate_device(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == recovery:
                return Mock(st_dev=result.st_dev + 1)
            return result

        receipt = {"state": "pbs_package_rehearsed", "receipt_sha256": "a" * 64,
                   "pbs_contacted": False, "production_restore_authorized": False}
        with (patch.object(Path, "stat", separate_device),
              patch.object(pbs, "verify", return_value=receipt) as verify):
            report = pbs.verify_recovery_identity(package, "a" * 64, self.identity, recovery)
            self.assertEqual(verify.call_count, 2)
            self.assertTrue(report["separate_recovery_filesystem"])
            self.assertFalse(report["physical_independence_verified"])
            self.assertFalse(report["pbs_key_recovery_verified"])
            verify.side_effect = [receipt, ValueError("wrong key")]
            with self.assertRaises(ValueError):
                pbs.verify_recovery_identity(package, "a" * 64, self.identity, recovery)

    def test_pbs_partial_package_never_gets_receipt(self):
        tar = self.root / "transfer.tar"
        packed = custody.pack(self.bundle, tar, self.manifest)
        output = self.root / "incomplete"
        with self.assertRaises(ValueError):
            pbs.prepare(tar, packed["tar_sha256"], self.manifest, self.capsule,
                        "0" * 64, self.identity, output)
        self.assertFalse((output / "receipt.json").exists())
        with self.assertRaises(ValueError):
            pbs.verify(output, "0" * 64, self.identity)


class TransferStageTests(unittest.TestCase):
    def test_wrong_uuid_holds_before_stage_creation(self):
        with tempfile.TemporaryDirectory() as name:
            destination = Path(name) / "stage"
            with (patch.object(backup, "TRANSFER", destination),
                  patch.object(backup.os, "geteuid", return_value=0),
                  patch.object(backup.os, "uname", return_value=Mock(nodename=backup.storage_layout.CONTROLLER)),
                  patch.object(backup, "notify_module", return_value=Mock()),
                  patch.object(backup, "command", return_value="00000000-0000-0000-0000-000000000000")):
                with self.assertRaises(ValueError):
                    backup.transfer_target("11111111-1111-1111-1111-111111111111", create=True)
                self.assertFalse(destination.exists())

    def test_mounted_backup_preserves_independent_target_guard(self):
        destination = Path("/fixture/independent")
        mount = Path("/fixture")
        with (patch.object(backup, "notify_module", return_value=Mock()),
              patch.object(backup.os, "geteuid", return_value=0),
              patch.object(backup.os, "uname", return_value=Mock(nodename=backup.storage_layout.CONTROLLER)),
              patch.object(backup, "target_root", return_value=destination) as target,
              patch.object(backup, "destination_lock", return_value=MockContext()),
              patch.object(backup.pwd, "getpwnam", return_value=Mock()),
              patch.object(backup.grp, "getgrnam", return_value=Mock(gr_gid=1)),
              patch.object(backup, "backup_locked", return_value={"checkpoint": "fixture"}) as capture):
            backup.backup(mount, "fixture")
            target.assert_called_once_with(mount, "fixture")
            self.assertEqual(capture.call_args.args[-1](), destination)
            target.assert_called_with(mount, "fixture", create=False)

    def test_single_stage_guard_and_no_independent_claim(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            destination = root / "stage"
            destination.mkdir()
            with (patch.object(backup, "transfer_target", return_value=destination),
                  patch.object(backup, "destination_lock", return_value=MockContext()),
                  patch.object(backup.pwd, "getpwnam", return_value=Mock()),
                  patch.object(backup.grp, "getgrnam", return_value=Mock(gr_gid=1)),
                  patch.object(backup, "backup_locked", return_value={"checkpoint": "fixture"}) as capture):
                report = backup.stage_transfer("fixture")
                self.assertFalse(report["independent_backup"])
                self.assertFalse(report["delivery_attempted"])
                self.assertEqual(capture.call_args.args[-1](), destination)
                (destination / "existing").touch()
                with self.assertRaises(ValueError):
                    backup.stage_transfer("fixture")
                self.assertEqual(capture.call_count, 1)


class MockContext:
    def __enter__(self):
        return None

    def __exit__(self, *_):
        return False


if __name__ == "__main__":
    unittest.main()
