"""Exercise real sender state persistence with no provider or host access."""
import tempfile
import unittest
from pathlib import Path

from test_quietmesh_notify import NOW, notify


class FocusedSenderTests(unittest.TestCase):
    def test_suppression_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status"
            state = {"last": None, "pending": None}
            sent = []
            for t in range(0, 601, 120):
                self.assertFalse(notify.reconcile_focused(
                    path, state, {"state": "observed", "phases": {"census": t}}, NOW + t, sent.append))
            low = {"state": "observed", "capacity": {"above_buffer_bytes": 0}}
            with self.assertRaises(OSError):
                notify.reconcile_focused(path, state, low, NOW + 601,
                                         lambda _: (_ for _ in ()).throw(OSError()))
            state = notify.read_json(path)
            attempts = state["pending"]["attempts"]
            self.assertFalse(notify.reconcile_focused(path, state, {"state": "unavailable"},
                                                      NOW + 602, sent.append))
            self.assertEqual(notify.read_json(path)["pending"]["attempts"], attempts)
            self.assertTrue(notify.reconcile_focused(path, state, low, NOW + 661, sent.append))
            self.assertEqual(len(sent), 1)
            self.assertFalse(notify.reconcile_focused(path, state, low, NOW + 662, sent.append))

    def test_legacy_pending_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status"
            state = {"last": None, "pending": {"value": {"state": "observed"}}}
            notify.write_json(path, state, 0o600)
            prior = path.read_bytes()
            with self.assertRaises(ValueError):
                notify.reconcile_focused(path, state, {"state": "unavailable"}, NOW, print)
            self.assertEqual(path.read_bytes(), prior)
