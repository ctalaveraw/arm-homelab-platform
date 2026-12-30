"""Isolated tests; never execute systemctl or access controller files."""

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "gateway-only.py"
spec = importlib.util.spec_from_file_location("gateway_only", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
OLD, NEW = "a" * 40, "b" * 40


class GatewayOnlyTests(unittest.TestCase):
    def args(self, mode="plan", confirm=None):
        return SimpleNamespace(mode=mode, previous=OLD, candidate=NEW, confirm=confirm)

    def test_exact_line_only(self):
        unit = f"[Service]\nEnvironment=QUIETMESH_RELEASE={module.BASE / OLD}\n".encode()
        raw = module.override(unit, OLD, NEW)
        self.assertEqual(
            raw, f"[Service]\nEnvironment=QUIETMESH_RELEASE={module.BASE / NEW}\n".encode()
        )
        with self.assertRaises(ValueError):
            module.override(unit + unit, OLD, NEW)

    def test_plan_never_writes_or_restarts(self):
        with patch.object(module, "admit", return_value=(b"unit", False)), \
                patch.object(module, "selected", return_value=True), \
                patch.object(module, "install_drop") as install, \
                patch.object(module, "preflight") as preflight, \
                patch.object(module, "command") as command:
            self.assertEqual(module.run(self.args()), "candidate_admitted_no_change")
            preflight.assert_called_once_with()
            install.assert_not_called()
            command.assert_not_called()

    def test_unapproved_apply_refused(self):
        with patch.object(module, "admit", return_value=(b"unit", False)), \
                patch.object(module, "selected", return_value=True), \
                patch.object(module, "install_drop") as install:
            with self.assertRaisesRegex(ValueError, "approval"):
                module.run(self.args("apply"))
            install.assert_not_called()

    def test_existing_candidate_no_restart(self):
        with patch.object(module, "admit", return_value=(b"unit", True)), \
                patch.object(module, "selected", return_value=True), \
                patch.object(module, "command") as command:
            self.assertEqual(module.run(self.args("apply")), "candidate_already_selected")
            command.assert_not_called()

    def test_failed_candidate_restores_only_override(self):
        with patch.object(module, "admit", return_value=(b"unit", False)), \
                patch.object(module, "selected", side_effect=[True, False, False, True]), \
                patch.object(module, "preflight"), \
                patch.object(module, "install_drop") as install, \
                patch.object(module, "remove_drop") as remove, \
                patch.object(module, "command"), \
                patch.object(module, "restart") as restart:
            with self.assertRaisesRegex(ValueError, "baseline restored"):
                module.run(self.args("apply", "GATEWAY-ONLY-MAINTENANCE"))
            install.assert_called_once_with(b"unit")
            remove.assert_called_once_with(b"unit")
            restart.assert_called_once_with(OLD)

    def test_failed_preflight_never_mutates(self):
        for mode in ("plan", "apply"):
            with (
                patch.object(module, "admit", return_value=(b"unit", False)),
                patch.object(module, "selected", return_value=True),
                patch.object(module, "preflight", side_effect=ValueError("mount")),
                patch.object(module, "install_drop") as install,
                patch.object(module, "command") as command,
            ):
                with self.assertRaisesRegex(ValueError, "mount"):
                    module.run(self.args(mode, "GATEWAY-ONLY-MAINTENANCE"))
                install.assert_not_called()
                command.assert_not_called()

    def test_failed_restart_preserves_running_baseline(self):
        with (
            patch.object(module, "admit", return_value=(b"unit", False)),
            patch.object(module, "selected", side_effect=[True, True, True]),
            patch.object(module, "preflight"),
            patch.object(module, "install_drop"),
            patch.object(module, "remove_drop") as remove,
            patch.object(module, "command", side_effect=[None, OSError("start"), None]),
            patch.object(module, "restart") as restart,
        ):
            with self.assertRaisesRegex(ValueError, "baseline restored"):
                module.run(self.args("apply", "GATEWAY-ONLY-MAINTENANCE"))
            remove.assert_called_once_with(b"unit")
            restart.assert_not_called()

    def test_preflight_checks_live_mount_then_unit(self):
        with (
            patch.object(
                module,
                "command",
                side_effect=[
                    "storage_sdcard",
                    "loaded",
                    "active",
                    str(module.MOUNT_FRAGMENT),
                    "/etc/fstab",
                    "",
                ],
            ) as command,
            patch.object(module, "safe_file") as safe_file,
        ):
            module.preflight()
            self.assertEqual(command.call_count, 6)
            safe_file.assert_called_once_with(module.MOUNT_FRAGMENT)
            command.assert_called_with(
                "systemd-analyze", "verify", str(module.UNIT), str(module.MOUNT_FRAGMENT)
            )
        with (
            patch.object(module, "command", side_effect=["storage_sdcard", "not-found"]),
            self.assertRaisesRegex(ValueError, "LoadState"),
        ):
            module.preflight()

    def test_preflight_refuses_foreign_fragment(self):
        with (
            patch.object(
                module,
                "command",
                side_effect=[
                    "storage_sdcard", "loaded", "active", "/tmp/srv-storage-state.mount"
                ],
            ) as command,
            patch.object(module, "safe_file") as safe_file,
            self.assertRaisesRegex(ValueError, "fragment"),
        ):
            module.preflight()
        self.assertEqual(command.call_count, 4)
        safe_file.assert_not_called()
