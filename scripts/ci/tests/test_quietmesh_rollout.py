"""Exercise the operator wrapper with synthetic Git and SSH endpoints."""

import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "quietmesh" / "stage-release.sh"


class StageReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.git = shutil.which("git")
        self.env = os.environ.copy()
        self.env.update(
            PATH=f"{self.bin}:{self.env['PATH']}",
            TRACE=str(self.root / "trace"),
            COPY=str(self.root / "archive"),
            REAL_GIT=self.git,
        )
        subprocess.run([self.git, "init", "-q", str(self.repo)], check=True)
        (self.repo / "tracked.txt").write_text("fixture\n")
        self.run_git("add", "tracked.txt")
        self.run_git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "commit", "-qm", "fixture")
        self.sha = self.run_git("rev-parse", "HEAD").strip()
        self.fake("git", '''#!/bin/bash
case "$3" in
    remote) echo "${FIXTURE_REMOTE:-git@github:ctalaveraw/mcp-control-plane-infra.git}"; exit 0;;
    fetch) exec "$REAL_GIT" -C "$2" fetch --no-tags . HEAD;;
esac
exec "$REAL_GIT" "$@"
''')
        self.fake("scp", '''#!/bin/bash
printf 'scp %s\n' "$*" >> "$TRACE"
if [[ ${FAIL_COPY:-no} == yes ]]; then exit 2; fi
cp -- "$3" "$COPY"
''')
        self.fake("ssh", '''#!/bin/bash
if [[ $1 == -G ]]; then
    printf 'hostname %s\n' "${FIXTURE_HOSTNAME:-github.com}"
    exit 0
fi
printf 'ssh %s\n' "$*" >> "$TRACE"
exit "${FAIL_SSH:-0}"
''')

    def run_git(self, *args):
        return subprocess.check_output([self.git, "-C", str(self.repo), *args], text=True)

    def fake(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o700)

    def invoke(self, *args, tty=False):
        command = ["bash", str(SCRIPT), *args]
        if tty:
            command = ["script", "-q", "-e", "-c", shlex.join(command), "/dev/null"]
        return subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=20, check=False)

    def test_stage_only(self):
        result = self.invoke(str(self.repo), self.sha)
        self.assertEqual(result.returncode, 0, result.stdout)
        trace = (self.root / "trace").read_text()
        self.assertNotIn("ssh ", trace)
        self.assertIn(self.sha, trace)

    def test_rollout_uses_fetched_commit_and_source_digest(self):
        result = self.invoke("--rollout", str(self.repo), tty=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        trace = (self.root / "trace").read_text()
        digest = hashlib.sha256((self.root / "archive").read_bytes()).hexdigest()
        self.assertIn("ssh -t -o StrictHostKeyChecking=yes runner@10.0.0.50", trace)
        self.assertIn(f"'{self.sha}' '/home/runner/quietmesh-{self.sha}-", trace)
        self.assertIn(f"'{digest}'", trace)
        self.assertIn("git pull --ff-only github main", trace)

    def test_gateway_only_explicit_mode(self):
        result = self.invoke("--gateway-only", str(self.repo), tty=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        trace = (self.root / "trace").read_text()
        self.assertIn("QUIETMESH_GATEWAY_ONLY=yes", trace)
        self.assertIn("QUIETMESH_PROVISION_PBS_AUDIT=no", trace)
        self.assertIn(self.sha, trace)

    def test_rollout_transfer_failure_stops(self):
        self.env["FAIL_COPY"] = "yes"
        result = self.invoke("--rollout", str(self.repo), tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("ssh ", (self.root / "trace").read_text())

    def test_rollout_remote_failure_propagates(self):
        self.env["FAIL_SSH"] = "7"
        result = self.invoke("--rollout", str(self.repo), tty=True)
        self.assertEqual(result.returncode, 7, result.stdout)

    def test_rollout_requires_tty(self):
        result = self.invoke("--rollout", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("foreground terminal", result.stdout)
        self.assertFalse((self.root / "trace").exists())

    def test_invalid_revision_stops(self):
        result = self.invoke("--rollout", str(self.repo), "invalid", tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "trace").exists())

    def test_unmerged_commit_stops(self):
        self.run_git("checkout", "-qb", "feature")
        (self.repo / "tracked.txt").write_text("unmerged\n")
        self.run_git("add", "tracked.txt")
        self.run_git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "commit", "-qm", "unmerged")
        unmerged = self.run_git("rev-parse", "HEAD").strip()
        self.run_git("checkout", "--detach", self.sha)
        result = self.invoke("--rollout", str(self.repo), unmerged, tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not on fetched main", result.stdout)
        self.assertFalse((self.root / "trace").exists())

    def test_rollout_accepts_configured_github_aliases(self):
        for url in (
            "git@github-tooling:ctalaveraw/mcp-control-plane-infra",
            "ssh://git@github-personal:443/ctalaveraw/mcp-control-plane-infra.git",
            "https://github.com/ctalaveraw/mcp-control-plane-infra.git",
        ):
            with self.subTest(url=url):
                self.env["FIXTURE_REMOTE"] = url
                result = self.invoke("--rollout", str(self.repo), tty=True)
                self.assertEqual(result.returncode, 0, result.stdout)

    def test_rollout_rejects_wrong_repository(self):
        self.env["FIXTURE_REMOTE"] = "git@github:ctalaveraw/wrong-repo.git"
        result = self.invoke("--rollout", str(self.repo), tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "trace").exists())

    def test_rollout_rejects_non_github_alias(self):
        self.env["FIXTURE_REMOTE"] = "git@github-tooling:ctalaveraw/mcp-control-plane-infra.git"
        self.env["FIXTURE_HOSTNAME"] = "example.invalid"
        result = self.invoke("--rollout", str(self.repo), tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not resolve to GitHub", result.stdout)
        self.assertFalse((self.root / "trace").exists())


class NativeRolloutContractTests(unittest.TestCase):
    def test_private_per_role_control_socket_and_cleanup(self):
        script = (SCRIPT.parent / "rollout-storage.sh").read_text()
        self.assertIn('work=$(mktemp -d)', script)
        self.assertIn('trap cleanup EXIT', script)
        self.assertIn('-o ForwardAgent=no -o ForwardX11=no', script)
        self.assertIn('-o ControlMaster=auto -o ControlPersist=300', script)
        self.assertIn('-o "ControlPath=$work/$role.sock"', script)
        self.assertIn('ssh "${ssh_options[@]}" -O exit "$ssh_target"', script)
        self.assertIn('UserKnownHostsFile=$work/$role.known_hosts', script)
        self.assertIn('HostKeyAlgorithms=ssh-ed25519', script)

    def test_four_operator_phases(self):
        script = (SCRIPT.parent / "rollout-storage.sh").read_text()
        stages = [
            "1/4 BUILD SEALED RELEASE",
            "2/4 ACTIVATE CONTROLLER",
            "3/4 NATIVE HOST ROLLOUT",
            "4/4 LOCAL LIVE MCP ACCEPTANCE",
        ]
        self.assertEqual(sorted(script.index(stage) for stage in stages),
                         [script.index(stage) for stage in stages])
        self.assertEqual(script.count("ansible-playbook -K"), 2)
