"""Validate the archive boundary with synthetic inputs; no host access."""

import importlib.util
import io
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "extract-release.py"
spec = importlib.util.spec_from_file_location("extract_release", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
REVISION = "a" * 40


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root / "source.tar.gz"
        self.dest = self.root / "release"
        self.dest.mkdir()

    def fixture(self, extra=None, revision=REVISION):
        with tarfile.open(
            self.archive, "w:gz", format=tarfile.PAX_FORMAT,
            pax_headers={"comment": revision},
        ) as archive:
            for name in ("Makefile", "pyproject.toml", "uv.lock"):
                info = tarfile.TarInfo(name)
                info.size = 3
                archive.addfile(info, io.BytesIO(b"abc"))
            if extra is not None:
                archive.addfile(extra)

    def extract(self):
        module.extract_release(self.archive, self.dest, REVISION)

    def test_actual_git_archive(self):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args], text=True)

        git("init", "-q")
        for name in ("Makefile", "pyproject.toml", "uv.lock"):
            (repo / name).write_text("test\n")
        git("add", ".")
        git("-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
            "commit", "-qm", "fixture")
        revision = git("rev-parse", "HEAD").strip()
        git("archive", "--format=tar.gz", f"--output={self.archive}", revision)
        module.extract_release(self.archive, self.dest, revision)
        self.assertEqual((self.dest / "Makefile").read_text(), "test\n")

    def test_wrong_commit(self):
        self.fixture(revision="b" * 40)
        with self.assertRaisesRegex(ValueError, "revision mismatch"):
            self.extract()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_traversal(self):
        self.fixture(tarfile.TarInfo("../escape"))
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.extract()
        self.assertFalse((self.root / "escape").exists())

    def test_symlink(self):
        member = tarfile.TarInfo("link")
        member.type = tarfile.SYMTYPE
        member.linkname = "/etc/passwd"
        self.fixture(member)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.extract()

    def test_hardlink(self):
        member = tarfile.TarInfo("link")
        member.type = tarfile.LNKTYPE
        member.linkname = "Makefile"
        self.fixture(member)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.extract()

    def test_preexisting_destination(self):
        self.fixture()
        (self.dest / "existing").touch()
        with self.assertRaisesRegex(ValueError, "empty directory"):
            self.extract()

    def test_duplicate_name(self):
        self.fixture(tarfile.TarInfo("Makefile"))
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.extract()

    def test_virtualenv_in_archive(self):
        self.fixture(tarfile.TarInfo(".venv/bin/python"))
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.extract()
