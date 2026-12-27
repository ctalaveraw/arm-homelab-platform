"""Exercise only the invalid-input boundaries of the opt-in acceptance script."""

import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh/portable-wave-accept.sh"


class PortableWaveAcceptTests(unittest.TestCase):
    def test_syntax_and_invalid_revision(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        for arguments in ([], ["main", "fixture"], ["a" * 40, "../fixture"]):
            outcome = subprocess.run(
                ["bash", str(SCRIPT), *arguments],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(outcome.returncode, 1)
            self.assertIn("HOLD:", outcome.stderr)
            self.assertNotIn("PORTABLE SOURCE CONTRACT", outcome.stdout)
