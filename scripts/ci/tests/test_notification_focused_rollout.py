import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "notify-focused-rollout.py"
SPEC = importlib.util.spec_from_file_location("focused_rollout", SCRIPT)
rollout = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rollout)


class RolloutTests(unittest.TestCase):
    def test_review_digest_mismatch_does_not_stop_timer(self):
        with (
            patch.object(
                rollout, "inspect", return_value=({"review_sha256": "right"}, {}, {})
            ),
            patch.object(rollout, "system") as system,
        ):
            with self.assertRaises(ValueError):
                rollout.apply(Path("/not-used"), "wrong")
            system.assert_not_called()

    def test_failed_recheck_resumes_timer_without_writing(self):
        plan = {"review_sha256": "right"}
        with (
            patch.object(
                rollout, "inspect", side_effect=[(plan, {}, {}), ValueError("drift")]
            ),
            patch.object(rollout, "system") as system,
            patch.object(rollout, "prop", return_value="inactive"),
            patch.object(rollout, "replace") as replace,
        ):
            with self.assertRaises(ValueError):
                rollout.apply(Path("/not-used"), "right")
            replace.assert_not_called()
            self.assertEqual(system.call_args_list[0].args, ("stop", rollout.TIMER))
            self.assertEqual(system.call_args_list[-1].args, ("start", rollout.TIMER))

    def test_replace_is_atomic_with_exact_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "module"
            path.write_bytes(b"old")
            with patch.object(os, "fchown"):
                rollout.replace(path, (b"new", 0o644, os.getgid()))
            self.assertEqual(path.read_bytes(), b"new")
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            rollout.replace(path, None)
            self.assertFalse(path.exists())
