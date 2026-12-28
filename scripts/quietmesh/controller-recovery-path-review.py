"""Read-only dependency inventory for the active recovery writer/lock migration."""

import argparse
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_copy", Path(__file__).with_name("controller-evidence-copy.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
LEGACY = Path("/home/runner/.local/state/quietmesh-recovery")
DEST = "/srv/storage/state/services/quietmesh-operator/recovery-work"
RUN = re.compile(r"(?:capture-)?[a-f0-9]{64}")
PIN = re.compile(r"[a-f0-9]{40}")


def lock_identity(fd, uid, locks):
    try:
        lock = os.open("lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return {"state": "missing", "observed_holders": None}
    try:
        info = os.fstat(lock)
        base.need(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == uid
            and info.st_nlink == 1
            and not info.st_mode & 0o022,
            "lock identity",
        )
        identity = (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
        matches = 0
        for line in locks.splitlines():
            for field in line.split():
                match = re.fullmatch(r"([a-fA-F0-9]+):([a-fA-F0-9]+):([0-9]+)", field)
                if (
                    match
                    and (int(match[1], 16), int(match[2], 16), int(match[3]))
                    == identity
                ):
                    matches += 1
                    break
        return {
            "state": "observed",
            "device": info.st_dev,
            "inode": info.st_ino,
            "observed_holders": matches,
        }
    finally:
        os.close(lock)


def runs(fd, uid):
    rows = []
    with os.scandir(fd) as entries:
        for entry in entries:
            base.need(len(rows) < 256, "run inventory bound")
            if not RUN.fullmatch(entry.name):
                continue
            child = os.open(
                entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            try:
                info = os.fstat(child)
                base.need(
                    info.st_uid == uid and not info.st_mode & 0o077, "run custody"
                )
                try:
                    marker = base.read(child, "complete", uid) == b"complete\n"
                except FileNotFoundError:
                    marker = False
                rows.append({"run": entry.name, "complete_marker": marker})
            finally:
                os.close(child)
    return sorted(rows, key=lambda row: row["run"])


def references(repo, revision, run=subprocess.run):
    base.need(PIN.fullmatch(revision), "exact revision")
    result = run(
        [
            "git",
            "-C",
            str(repo),
            "grep",
            "-l",
            "-F",
            str(LEGACY),
            revision,
            "--",
            "scripts",
            "ansible",
            "ops",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    base.need(
        result.returncode in (0, 1) and len(result.stdout) <= 65536,
        "source reference scan",
    )
    return result.stdout.splitlines()


def review(uuid, deployed, candidate):
    uid = os.geteuid()
    base.need(uid != 0 and os.uname().nodename == base.HOST, "controller operator only")
    base.need(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid), "UUID shape"
    )
    with base.directory(base.DEST, uid) as evidence:
        base.admit(evidence, uuid)
        with base.directory(LEGACY, uid) as source:
            with open("/proc/locks", encoding="ascii") as stream:
                locks = stream.read(1048577)
            base.need(len(locks) <= 1048576, "lock inventory bound")
            identity = lock_identity(source, uid, locks)
            items = runs(source, uid)
        base.admit(evidence, uuid)
    units = subprocess.check_output(
        [
            "systemctl",
            "list-units",
            "--all",
            "--no-legend",
            "--plain",
            "quietmesh-*.service",
        ],
        text=True,
        timeout=15,
    )
    base.need(len(units) <= 65536, "unit inventory bound")
    service_rows = [line.split()[:4] for line in units.splitlines() if line.strip()]
    return {
        "schema": "quietmesh.controller-recovery-path-review.v1",
        "state": "review_only",
        "legacy": str(LEGACY),
        "proposed": DEST,
        "lock": identity,
        "runs": items,
        "unit_states": service_rows,
        "deployed_refs": references("/srv/platform", deployed),
        "candidate_refs": references("/srv/platform", candidate),
        "source_retained": True,
        "migration_authorized": False,
        "dependency_closure_verified": False,
        "cleanup_authorized": False,
        "notice": "Marker, process and source samples do not prove quiescence or dependency closure. Preserve the existing lock inode until coordinated writer, rollout and publisher cutover.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument("--deployed-revision", required=True)
    parser.add_argument("--candidate-revision", required=True)
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                review(
                    args.state_uuid, args.deployed_revision, args.candidate_revision
                ),
                sort_keys=True,
            )
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("HOLD recovery path review; no lock acquired, source retained")


if __name__ == "__main__":
    main()
