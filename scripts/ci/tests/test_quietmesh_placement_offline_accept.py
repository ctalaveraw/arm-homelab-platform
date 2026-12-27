"""Check the offline wrapper does not use dirty source or follow tracked links."""

import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2] / "quietmesh" / "placement-offline-accept.sh"
)
FILES = (
    "gateway/__init__.py",
    "gateway/asset_locations.py",
    "gateway/placement.py",
    "gateway/path_adapter.py",
    "tests/test_asset_locations.py",
    "tests/test_placement.py",
)


class PlacementOfflineAcceptTests(unittest.TestCase):
    def test_exact_commit_only(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            for name in FILES:
                path = repo / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(
                    "import unittest\nclass TestFixture(unittest.TestCase):\n    def test_ok(self): pass\n"
                    if name.startswith("tests/")
                    else "# fixture\n",
                    encoding="utf-8",
                )
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    temp,
                    "-c",
                    "user.name=fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "fixture",
                ],
                check=True,
            )
            sha = subprocess.check_output(
                ["git", "-C", temp, "rev-parse", "HEAD"], text=True
            ).strip()
            (repo / "tests/test_placement.py").write_text(
                "raise RuntimeError('dirty file')\n", encoding="utf-8"
            )
            result = subprocess.run(
                ["bash", str(SCRIPT), temp, sha],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS offline", result.stdout)
            (repo / "gateway/placement.py").unlink()
            (repo / "gateway/placement.py").symlink_to("asset_locations.py")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    temp,
                    "-c",
                    "user.name=fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "symlink",
                ],
                check=True,
            )
            sha = subprocess.check_output(
                ["git", "-C", temp, "rev-parse", "HEAD"], text=True
            ).strip()
            result = subprocess.run(
                ["bash", str(SCRIPT), temp, sha],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)

    def test_missing_pin(self):
        result = subprocess.run(
            ["bash", str(SCRIPT), "/nonexistent", "main"],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
