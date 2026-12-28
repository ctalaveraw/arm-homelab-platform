import importlib.util
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace

PATH = Path(__file__).resolve().parents[2] / "quietmesh/controller-placement-review.py"
spec = importlib.util.spec_from_file_location("placement", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PlacementReviewTests(unittest.TestCase):
    def test_metadata_only(self):
        def inspect(path):
            if str(path).endswith("quietmesh-recovery"):
                raise FileNotFoundError
            if str(path).endswith("quietmesh-notify"):
                raise PermissionError
            return SimpleNamespace(
                st_mode=stat.S_IFLNK | 0o777, st_dev=1, st_ino=4, st_uid=0
            )

        rows = module.inventory(Path("/home/runner"), inspect)
        self.assertEqual(len(rows), 6)
        self.assertTrue(
            all(
                not r["migration_authorized"] and not r["dependency_closure_verified"]
                for r in rows
            )
        )
        self.assertEqual(rows[1]["source"]["state"], "missing")
        self.assertEqual(rows[0]["destination"]["kind"], "symlink")
        self.assertEqual(rows[-1]["destination"]["state"], "not_visible")
