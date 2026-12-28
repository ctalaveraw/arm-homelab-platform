"""Admit the controller SD mount and prepare only the private operator evidence role."""

import argparse
import json
import os
import pwd
import re
import stat
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

HOST = "home-phy-srv-deb-gitops-controller-01"
STATE = "/srv/storage/state"
PARENT = STATE + "/services"
PARTS = ("quietmesh-operator", "boot-evidence")


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        rows = [line.split()[1] for line in stream if line.startswith("mnt_id:")]
    need(len(rows) == 1, "mount identity")
    return rows[0]


def open_dir(stack, fd, name):
    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    stack.callback(os.close, child)
    return child


def admit(uuid, fd):
    raw = subprocess.check_output(
        [
            "/usr/bin/findmnt",
            "-rn",
            "-T",
            PARENT,
            "-t",
            "ext4",
            "-o",
            "TARGET,FSTYPE,UUID",
        ],
        text=True,
        timeout=10,
    ).strip()
    need(raw == f"{STATE} ext4 {uuid}", "state mount mismatch")
    block = os.stat("/dev/disk/by-uuid/" + uuid)
    need(
        stat.S_ISBLK(block.st_mode) and block.st_rdev == os.fstat(fd).st_dev,
        "state block identity",
    )
    vfs = os.fstatvfs(fd)
    need(
        vfs.f_bavail * vfs.f_frsize >= 16 * 1024**2 and vfs.f_favail >= 32,
        "capacity floor",
    )


def custody(fd, uid, private=False):
    st = os.fstat(fd)
    need(st.st_uid in (0, uid) and not st.st_mode & 0o022, "untrusted ancestor")
    if private:
        need(
            st.st_uid == uid and stat.S_IMODE(st.st_mode) == 0o700,
            "private role ownership or mode",
        )


def prepare(uuid, apply, role="boot-evidence"):
    need(
        role
        in ("boot-evidence", "recovery-receipts", "remote-endpoints", "recovery-work"),
        "operator role",
    )
    parts = (PARTS[0], role)
    need(
        os.geteuid() == 0 and os.uname().nodename == HOST,
        "controller root operator only",
    )
    need(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid), "UUID shape"
    )
    owner = pwd.getpwnam("runner")
    with ExitStack() as stack:
        root = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, root)
        fd = root
        state_fd = None
        path = ""
        for part in Path(PARENT).parts[1:]:
            fd = open_dir(stack, fd, part)
            path += "/" + part
            custody(fd, owner.pw_uid)
            if path == STATE:
                state_fd = fd
        need(
            state_fd is not None and mount_id(state_fd) == mount_id(fd), "nested mount"
        )
        admit(uuid, fd)
        parent = fd
        created = []
        for part in parts:
            try:
                child = open_dir(stack, fd, part)
            except FileNotFoundError:
                if not apply:
                    return {
                        "state": "missing_role",
                        "missing_at": part,
                        "created": [],
                        "source_retained": True,
                        "migration_authorized": False,
                    }
                admit(uuid, parent)
                os.mkdir(part, 0o700, dir_fd=fd)
                # The new child is root-owned and private before handing ownership to runner.
                child = open_dir(stack, fd, part)
                st = os.fstat(child)
                need(
                    st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o700,
                    "new role custody",
                )
                need(mount_id(child) == mount_id(state_fd), "new role mount drift")
                os.fchown(child, owner.pw_uid, owner.pw_gid)
                os.fsync(child)
                os.fsync(fd)
                created.append(part)
            custody(child, owner.pw_uid, private=True)
            need(mount_id(child) == mount_id(state_fd), "nested role mount")
            fd = child
        admit(uuid, parent)
        return {
            "state": "role_ready",
            "path": PARENT + "/" + "/".join(parts),
            "created": created,
            "source_retained": True,
            "migration_authorized": False,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument(
        "--apply", action="store_true", help="create only missing role directories"
    )
    parser.add_argument(
        "--role",
        choices=(
            "boot-evidence",
            "recovery-receipts",
            "remote-endpoints",
            "recovery-work",
        ),
        default="boot-evidence",
    )
    args = parser.parse_args()
    try:
        print(
            json.dumps(prepare(args.state_uuid, args.apply, args.role), sort_keys=True)
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("HOLD controller evidence role; no existing directory modified")


if __name__ == "__main__":
    main()
