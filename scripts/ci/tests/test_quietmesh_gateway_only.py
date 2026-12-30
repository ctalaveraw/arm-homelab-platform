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
                patch.object(module, "command") as command:
            self.assertEqual(module.run(self.args()), "candidate_admitted_no_change")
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
                patch.object(module, "selected", side_effect=[True, False]), \
                patch.object(module, "install_drop") as install, \
                patch.object(module, "remove_drop") as remove, \
                patch.object(module, "command"), \
                patch.object(module, "restart") as restart:
            with self.assertRaisesRegex(ValueError, "baseline restored"):
                module.run(self.args("apply", "GATEWAY-ONLY-MAINTENANCE"))
            install.assert_called_once_with(b"unit")
            remove.assert_called_once_with(b"unit")
            restart.assert_called_once_with(OLD)
