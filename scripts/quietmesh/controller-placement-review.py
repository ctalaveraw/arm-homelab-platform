"""Read-only controller path placement inventory; no active migration authority."""

import argparse
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_copy", Path(__file__).with_name("controller-evidence-copy.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

ROLES = {
    "boot-evidence": (
        ".local/state/quietmesh-boot-evidence",
        "/srv/storage/state/services/quietmesh-operator/boot-evidence",
        "copy_only",
    ),
    "recovery-receipts": (
        ".local/state/quietmesh-recovery",
        "/srv/storage/state/services/quietmesh-operator/recovery-receipts",
        "exact_completed_receipts_only",
    ),
    "runtime": (None, "/srv/apps/quietmesh-mcp", "preserve_active"),
    "repository": (None, "/srv/platform", "preserve_active"),
    "notification-state": (
        None,
        "/srv/storage/state/services/quietmesh-notify",
        "separate_notification_owner",
    ),
    "notification-config": (None, "/etc/quietmesh-notify", "preserve_os_configuration"),
}


def metadata(path, inspect=os.lstat):
    try:
        st = inspect(path)
    except FileNotFoundError:
        return {"state": "missing"}
    except PermissionError:
        return {"state": "not_visible"}
    kind = (
        "directory"
        if stat.S_ISDIR(st.st_mode)
        else "symlink"
        if stat.S_ISLNK(st.st_mode)
        else "other"
    )
    return {
        "state": "present",
        "kind": kind,
        "device": st.st_dev,
        "inode": st.st_ino,
        "uid": st.st_uid,
        "mode": oct(stat.S_IMODE(st.st_mode)),
    }


def inventory(home, inspect=os.lstat):
    rows = []
    for role, (source, destination, policy) in ROLES.items():
        rows.append(
            {
                "role": role,
                "source": metadata(home / source, inspect) if source else None,
                "destination": metadata(destination, inspect),
                "policy": policy,
                "dependency_closure_verified": False,
                "migration_authorized": False,
            }
        )
    return rows


def review(uuid):
    base.need(
        os.geteuid() != 0 and os.uname().nodename == base.HOST,
        "controller operator only",
    )
    dest = Path(base.DEST)
    with base.directory(dest, os.geteuid()) as fd:
        base.admit(fd, uuid)
        rows = inventory(Path.home())
        base.admit(fd, uuid)
    return {
        "schema": "quietmesh.controller-placement-review.v1",
        "state": "review_only",
        "state_uuid": uuid,
        "roles": rows,
        "source_retained": True,
        "migration_authorized": False,
        "cleanup_authorized": False,
        "dependency_closure_verified": False,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state-uuid", required=True)
    a = p.parse_args()
    try:
        import re

        base.need(
            re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", a.state_uuid),
            "UUID shape",
        )
        print(json.dumps(review(a.state_uuid), sort_keys=True))
    except (OSError, ValueError, TypeError):
        sys.exit("HOLD placement review; no change")


if __name__ == "__main__":
    main()
