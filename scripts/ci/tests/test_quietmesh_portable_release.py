"""Offline sealed-release gate tests; no sudo, services, network or real host access."""

import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh/build-release.sh"
ARTIFACTS = (
    "gateway/portable.py",
    "gateway/portable_linux.py",
    "gateway/portable_entry.py",
    "config/portable-contract.schema.json",
)


class PortableReleaseTests(unittest.TestCase):
    def run_gate(self, root):
        source = SCRIPT.read_text()
        function = source.split("portable_check() {", 1)[1].split("\n}\n", 1)[0]
        # Stub timeout at the invocation seam, not the guards or decision logic.
        shell = (
            "set -euo pipefail\n"
            'die() { echo "FAIL: $*" >&2; exit 1; }\n'
            'timeout() { printf "SMOKE %s\\n" "$*"; }\n'
            "release=$1\nportable_check() {" + function + "\n}\nportable_check\n"
        )
        return subprocess.run(
            ["/bin/bash", "-c", shell, "_", str(root)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_backward_compatible_and_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_gate(root)
            self.assertEqual(result.returncode, 0)
            self.assertIn("pre-P2 release", result.stdout)
            for item in ARTIFACTS:
                path = root / item
                path.parent.mkdir(exist_ok=True)
                path.touch()
            result = self.run_gate(root)
            self.assertEqual(result.returncode, 0)
            self.assertIn(
                "SMOKE --kill-after=5s 30s runuser -u quietmesh-mcp", result.stdout
            )
            self.assertIn("ulimit -v 262144", result.stdout)
            self.assertIn("gateway.portable_entry smoke", result.stdout)

    def test_partial_and_symlink_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / ARTIFACTS[0]
            path.parent.mkdir()
            path.touch()
            result = self.run_gate(root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Incomplete portable runtime", result.stderr)
            path.unlink()
            path.symlink_to("missing")
            result = self.run_gate(root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Invalid portable artifact", result.stderr)

    def test_gate_precedes_receipt_and_reuse(self):
        source = SCRIPT.read_text()
        self.assertIn('portable_check\n    echo "PASS already sealed:', source)
        self.assertIn(
            "portable_check\n# Receipt is created only after runtime verification.",
            source,
        )


if __name__ == "__main__":
    unittest.main()
