"""Authenticated progress runtime acceptance, entirely local."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "quietmesh"))
import notification_progress_runtime as runtime


class RuntimeTests(unittest.TestCase):
    def test_owner_gate_and_current_snapshot_dispatch(self):
        runtime.self_test()
