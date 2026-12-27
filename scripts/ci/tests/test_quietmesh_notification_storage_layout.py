"""Synthetic sysfs graph only; no device scans, mounts or production data."""
# ruff: noqa: I001
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_quietmesh_notify import notify  # noqa: F401 - establishes notification module path

import notification_storage_layout as layout


class StorageLayoutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "dev/block").mkdir(parents=True)
        (self.root / "devices").mkdir()

    def device(self, name, number, physical=False, parent=None):
        node = (parent or self.root / "devices") / name
        node.mkdir()
        (node / "dev").write_text(number)
        (node / "slaves").mkdir()
        if physical:
            (node / "device").mkdir()
        if parent is not None:
            (node / "partition").write_text("1")
        (self.root / "dev/block" / number).symlink_to(node)
        return node

    def test_two_lvs_on_one_pv_are_not_independent(self):
        disk = self.device("nvme0", "259:0", physical=True)
        part = self.device("nvme0p1", "259:1", parent=disk)
        root = self.device("dm0", "253:0")
        fast = self.device("dm1", "253:1")
        (root / "slaves/pv").symlink_to(part)
        (fast / "slaves/pv").symlink_to(part)
        self.assertEqual(layout.block_tokens("253:0", self.root), layout.block_tokens("253:1", self.root))
        target = Path("/mnt/backup")
        protected = Path("/")
        mounts = {target: {"uuid": "target", "maj:min": "253:1"},
                  protected: {"uuid": "root", "maj:min": "253:0"}}
        with patch.object(layout, "controller"), patch.object(layout, "binding", side_effect=lambda p, **_: mounts[p]), \
                self.assertRaisesRegex(ValueError, "shared_block_ancestry"):
            layout.review_target(target, "target", (protected,), self.root)

    def test_all_slaves_and_wwid_aliases_are_checked(self):
        one = self.device("sda", "8:0", physical=True)
        two = self.device("sdb", "8:16", physical=True)
        alias = self.device("sdc", "8:32", physical=True)
        (one / "wwid").write_text("naa.same")
        (alias / "wwid").write_text("naa.same")
        stripe = self.device("dm0", "253:0")
        (stripe / "slaves/one").symlink_to(one)
        (stripe / "slaves/two").symlink_to(two)
        tokens = layout.block_tokens("253:0", self.root)
        self.assertIn(("block", "8:16"), tokens)
        self.assertFalse(tokens.isdisjoint(layout.block_tokens("8:32", self.root)))

    def test_distinct_visible_block_ancestry_not_physical_attestation(self):
        self.device("sda", "8:0", physical=True)
        self.device("sdb", "8:16", physical=True)
        mounts = {Path("/"): {"uuid": "root", "maj:min": "8:0"},
                  Path("/mnt/backup"): {"uuid": "target", "maj:min": "8:16"}}
        with patch.object(layout, "controller"), patch.object(layout, "binding", side_effect=lambda p, **_: mounts[p]):
            result = layout.review_target(Path("/mnt/backup"), "target", (Path("/"),), self.root)
        self.assertEqual(result["state"], "disjoint_visible_block_ancestry")
        self.assertFalse(result["physical_failure_domain_proven"])

    def test_virtual_leaf_and_cycle_hold(self):
        self.device("loop0", "7:0")
        with self.assertRaises(OSError):
            layout.block_tokens("7:0", self.root)
        node = self.device("dm0", "253:0")
        (node / "slaves/self").symlink_to(node)
        with self.assertRaisesRegex(ValueError, "block_cycle"):
            layout.block_tokens("253:0", self.root)

    def test_path_review_does_not_invent_relocation_or_resolve_unknown(self):
        with patch.object(layout, "controller"), patch.object(layout, "binding", side_effect=ValueError("unknown")):
            result = layout.classify_paths((("legacy", Path("/var/lib/fixture")),))
        self.assertEqual(result["paths"][0]["state"], "hold_unresolved")
        self.assertFalse(result["migration_authorized"])
        self.assertFalse(result["source_writes"])
