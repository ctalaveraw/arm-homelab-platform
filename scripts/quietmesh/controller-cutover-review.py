"""Read-only cross-repo dependency inventory for the remaining /srv cutover."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

REPO = Path("/srv/platform")
RELEASES = Path("/srv/apps/quietmesh-mcp/releases")
INSTALLED = Path("/usr/local/lib/quietmesh-terminal")
ROOTS = {
    "recovery-work": "/home/runner/.local/state/quietmesh-recovery",
    "terminal-journal": "/var/lib/quietmesh-terminal",
    "eligible-source": "/var/lib/quietmesh-notification-source",
    "manual02-report": "/home/runner/manual02-terminal-id6d3t38.json",
}
REVIEW = (
    "ops/terminal_publish.py",
    "ops/eligible_publish.py",
    "ops/progress_publish.py",
    "ops/controller_receipt.py",
    "ops/capture_reconcile.py",
    "ops/journal_checkpoint.py",
    "gateway/terminal_snapshot.py",
    "gateway/receipt_ledger.py",
)
REV = re.compile(r"[a-f0-9]{40}")
LIMIT = 2 * 1024 * 1024


def source(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            raise ValueError("source shape")
        raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("source bound")
        return raw


def grep(revision, needle):
    prefix = ["/usr/sbin/runuser", "-u", "runner", "--"] if os.geteuid() == 0 else []
    result = subprocess.run(
        [
            *prefix,
            "/usr/bin/git",
            "-C",
            str(REPO),
            "grep",
            "-l",
            "-F",
            needle,
            revision,
            "--",
            "scripts",
            "ansible",
            "ops",
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    if result.returncode not in (0, 1) or len(result.stdout) > 65536:
        raise ValueError("git reference scan")
    return result.stdout.decode().splitlines()


def module_rows(release, read=source):
    rows = []
    for name in REVIEW:
        try:
            raw = read(release / name)
        except (FileNotFoundError, PermissionError) as exc:
            rows.append(
                {
                    "module": name,
                    "state": "release_access_denied"
                    if isinstance(exc, PermissionError)
                    else "missing_release_module",
                }
            )
            continue
        roles = [role for role, root in ROOTS.items() if root.encode() in raw]
        try:
            installed = read(INSTALLED / name)
        except FileNotFoundError:
            installed = None
        except PermissionError:
            rows.append(
                {
                    "module": name,
                    "state": "installed_access_denied",
                    "source_sha256": hashlib.sha256(raw).hexdigest(),
                    "literal_root_references": roles,
                }
            )
            continue
        rows.append(
            {
                "module": name,
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "installed_matches": installed == raw,
                "literal_root_references": roles,
            }
        )
    return rows


def review(platform, release, privileged=False):
    if not REV.fullmatch(platform) or not REV.fullmatch(release):
        raise ValueError("exact revisions required")
    if (
        os.geteuid() == 0 and not privileged
    ) or os.uname().nodename != "home-phy-srv-deb-gitops-controller-01":
        raise ValueError("controller operator only")
    if Path("/run/quietmesh-mcp/release").read_text().strip() != str(
        RELEASES / release
    ):
        raise ValueError("active release differs")
    location = RELEASES / release
    if location.resolve() != location:
        raise ValueError("release path")
    modules = module_rows(location)
    references = {}
    for role, path in ROOTS.items():
        try:
            references[role] = {"state": "scanned", "matches": grep(platform, path)}
        except (ValueError, OSError, subprocess.SubprocessError):
            references[role] = {"state": "git_scan_unavailable"}
    return {
        "schema": "quietmesh.controller-cutover-review.v1",
        "platform_revision": platform,
        "active_release": release,
        "platform_literal_references": references,
        "installed_module_review": modules,
        "review_complete": all(
            row.get("installed_matches") is not None and "state" not in row
            for row in modules
        )
        and all(row["state"] == "scanned" for row in references.values()),
        "privileged_read_only": os.geteuid() == 0,
        "dependency_closure_verified": False,
        "migration_authorized": False,
        "cleanup_authorized": False,
        "source_retained": True,
        "required": [
            "storage owner quiescence and lease admission",
            "independent backup and restore evidence",
            "single writer and old lock inode preserved until coordinated cutover",
            "all producer, consumer, rollback and scheduled entrypoints reviewed",
            "identity, ACL, stream, cursor, fence and journal parity",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--privileged-read-only", action="store_true")
    args = parser.parse_args()
    try:
        result = review(args.platform, args.release, args.privileged_read_only)
        print(json.dumps(result, indent=2, sort_keys=True))
        if not result["review_complete"]:
            sys.exit(1)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        reasons = {
            "exact revisions required",
            "controller operator only",
            "active release differs",
            "release path",
            "source shape",
            "source bound",
        }
        reason = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc) in reasons
            else "permission_denied"
            if isinstance(exc, PermissionError)
            else "missing_path"
            if isinstance(exc, FileNotFoundError)
            else "review_unavailable"
        )
        print(
            json.dumps(
                {
                    "state": "held",
                    "reason": reason,
                    "migration_authorized": False,
                    "cleanup_authorized": False,
                    "source_retained": True,
                }
            )
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
