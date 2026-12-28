import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "quietmesh/controller-receipt-cohort.py"
spec = importlib.util.spec_from_file_location("receipt_cohort", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CohortTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            ("preflight-" + c * 64 + "-" + c * 16 + ".json", c * 64) for c in ("a", "b")
        ]

    def test_review_then_copy(self):
        with patch.object(module.base, "copy") as copy:
            result = module.cohort(self.items, "uuid", True)
            self.assertEqual(result["copied"], [name for name, _ in self.items])
            self.assertEqual(
                [c.kwargs for c in copy.call_args_list],
                [
                    {"review": True},
                    {"review": True},
                    {},
                    {},
                ],
            )

    def test_hold_before_any_copy(self):
        with patch.object(module.base, "copy", side_effect=[{}, ValueError()]) as copy:
            result = module.cohort(self.items, "uuid", True)
            self.assertEqual(result["state"], "review_hold")
            self.assertEqual(result["copied"], [])
            self.assertEqual(copy.call_count, 2)

    def test_partial_hold_and_duplicate(self):
        with patch.object(module.base, "copy", side_effect=[{}, {}, {}, ValueError()]):
            result = module.cohort(self.items, "uuid", True)
            self.assertEqual(result["state"], "copy_hold")
            self.assertEqual(result["copied"], [self.items[0][0]])
        with self.assertRaises(ValueError):
            module.cohort([self.items[0]] * 2, "uuid")
