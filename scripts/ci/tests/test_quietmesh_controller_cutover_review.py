import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "cutover_review",
    Path(__file__).resolve().parents[2] / "quietmesh/controller-cutover-review.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class DependencyReviewTests(unittest.TestCase):
    def test_literal_and_installed_match(self):
        rows = module.module_rows(
            Path("/release"), read=lambda path: module.ROOTS["recovery-work"].encode()
        )
        self.assertTrue(all(row["installed_matches"] for row in rows))
        self.assertTrue(
            all(row["literal_root_references"] == ["recovery-work"] for row in rows)
        )

    def test_missing_and_drift(self):
        def read(path):
            if path.name == "eligible_publish.py":
                raise FileNotFoundError()
            return str(path).encode()

        rows = module.module_rows(Path("/release"), read=read)
        self.assertEqual(rows[1]["state"], "missing_release_module")
        self.assertFalse(rows[0]["installed_matches"])

    def test_access_denial_distinct_from_missing(self):
        def read(path):
            if path.name == "eligible_publish.py":
                raise PermissionError()
            return b"content"

        rows = module.module_rows(Path("/release"), read=read)
        self.assertEqual(rows[1]["state"], "release_access_denied")
