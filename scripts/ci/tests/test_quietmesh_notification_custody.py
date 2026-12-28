"""Offline custody transfer verifies real pair/full archives without host access."""
# ruff: noqa: I001
import hashlib
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

import test_quietmesh_notification_checkpoint_review as fixtures
from test_quietmesh_notify import NOW, notify

import notification_custody as custody


class CustodyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        ledger = self.root / "ledger"
        notify.core.enqueue(ledger, notify.test_event(NOW), NOW)
        ledger.chmod(0o600)
        notify.core.dispatch_one(ledger, NOW, lambda _: None)
        result = notify.archive.export_pair(ledger, self.root / "progress", self.root / "pairs")
        self.pair = self.root / "pairs" / result["archive"]
        self.tar = self.root / "pair.tar"

    def pack(self, directory, extra=None):
        with tarfile.open(self.tar, "w", format=tarfile.USTAR_FORMAT) as tar:
            tar.add(directory, arcname=directory.name)
            if extra is not None:
                member, payload = extra
                tar.addfile(member, io.BytesIO(payload))
        self.tar.chmod(0o600)
        return self.digest()

    def digest(self):
        return hashlib.sha256(self.tar.read_bytes()).hexdigest()

    def test_pair_custody_rehearses_without_modifying_source(self):
        digest = self.pack(self.pair)
        result = custody.verify_pair_tar(self.tar, digest, self.pair.name)
        self.assertEqual(result["pair"]["ledger"]["counts"]["accepted"], 1)
        self.assertTrue(result["pair"]["restore_rehearsed"])
        self.assertFalse(result["producer_and_approvals_included"])
        self.assertFalse(result["production_restore_authorized"])
        self.assertEqual(self.digest(), digest)

    def test_wrong_digest_or_root_and_nonprivate_source_hold(self):
        digest = self.pack(self.pair)
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(self.tar, "0" * 64, self.pair.name)
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(self.tar, digest, "pair-12345678")
        self.tar.chmod(0o644)
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(self.tar, digest, self.pair.name)

    def test_traversal_link_extra_file_and_duplicate_hold(self):
        for name, kind in (
            ("../escape", tarfile.REGTYPE),
            ("manifest.json", tarfile.SYMTYPE),
            ("private-token", tarfile.REGTYPE),
            ("ledger.sqlite3", tarfile.REGTYPE),
        ):
            with self.subTest(name=name, kind=kind):
                member = tarfile.TarInfo(self.pair.name + "/" + name)
                member.type = kind
                if kind == tarfile.SYMTYPE:
                    member.linkname = "/etc/passwd"
                else:
                    member.size = 1
                digest = self.pack(self.pair, (member, b"x"))
                with self.assertRaises((ValueError, FileExistsError)):
                    custody.verify_pair_tar(self.tar, digest, self.pair.name)
        self.assertFalse((self.root / "escape").exists())

    def test_inner_manifest_tamper_holds_even_with_new_tar_digest(self):
        manifest = self.pair / "manifest.json"
        manifest.write_text(manifest.read_text().replace('"accepted":1', '"accepted":2'))
        digest = self.pack(self.pair)
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(self.tar, digest, self.pair.name)

    def test_full_v2_custody_rehearses_and_does_not_claim_pin_or_restore(self):
        fixture = fixtures.CheckpointReviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.add_route()
        bundle, manifest = fixture.bundle()
        digest = self.pack(bundle)
        result = custody.verify_full_tar(self.tar, digest, manifest)
        self.assertTrue(result["producer_and_approvals_included"])
        self.assertTrue(result["checkpoint"]["restore_rehearsed_here"])
        self.assertEqual(result["checkpoint"]["terminal_cursor"], 1)
        self.assertFalse(result["checkpoint"]["external_route_pin_verified"])
        self.assertFalse(result["production_restore_authorized"])
        self.assertFalse(result["delivery_attempted"])
        self.assertEqual(self.digest(), digest)
        with self.assertRaises(ValueError):
            custody.verify_full_tar(self.tar, digest, "0" * 64)

    def test_pack_pair_is_atomic_and_refuses_overwrite(self):
        output = self.root / "transfer.tar"
        result = custody.pack(self.pair, output)
        self.assertEqual(result["state"], "published_verified_transfer")
        self.assertFalse(result["independent_failure_domain_verified"])
        digest = result["tar_sha256"]
        self.assertEqual(custody.verify_pair_tar(output, digest, self.pair.name)["pair"],
                         result["pair"])
        original = output.read_bytes()
        with self.assertRaises(FileExistsError):
            custody.pack(self.pair, output)
        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(list(self.root.glob(".quietmesh-custody-*")), [])

    def test_pack_full_and_v1_compatibility(self):
        fixture = fixtures.CheckpointReviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        bundle, manifest = fixture.bundle()
        result = custody.pack(bundle, self.tar, manifest)
        self.assertIsNone(result["checkpoint"]["route_authority"])
        self.assertTrue(result["checkpoint"]["restore_rehearsed_here"])

    def test_trailing_payload_holds_even_with_matching_digest(self):
        self.pack(self.pair)
        with self.tar.open("ab") as stream:
            stream.write(b"unexpected data")
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(self.tar, self.digest(), self.pair.name)

    def test_source_symlink_and_hardlink_hold(self):
        digest = self.pack(self.pair)
        alias = self.root / "alias.tar"
        alias.symlink_to(self.tar)
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(alias, digest, self.pair.name)
        alias.unlink()
        os.link(self.tar, alias)
        with self.assertRaises(ValueError):
            custody.verify_pair_tar(self.tar, digest, self.pair.name)


if __name__ == "__main__":
    unittest.main()
