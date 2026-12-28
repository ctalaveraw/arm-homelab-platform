"""Copy completed controller boot evidence into an admitted private /srv role."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

HOST = "home-phy-srv-deb-gitops-controller-01"
DEST = "/srv/storage/state/services/quietmesh-operator/boot-evidence"
STATE = "/srv/storage/state"
HELPER = "25ff6c73ec6565c598f136adc6fe5a328c9e81d71e963ddc79a84fa92e2f68f0"
FILES = ("boot-acceptance.py", "before.json", "after.json")
LIMIT = 262144


def need(ok, message):
    if not ok:
        raise ValueError(message)


@contextmanager
def directory(path, uid):
    parts = Path(path).parts
    need(parts[0] == "/" and ".." not in parts, "absolute path required")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[1:]:
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            need(
                info.st_uid in (0, uid) and not info.st_mode & 0o022,
                "untrusted ancestor",
            )
        info = os.fstat(fd)
        need(
            info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o700,
            "private operator directory required",
        )
        yield fd
    finally:
        os.close(fd)


def read(fd, name, uid):
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(child, "rb") as stream:
        before = os.fstat(stream.fileno())
        need(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == uid
            and before.st_nlink == 1
            and not before.st_mode & 0o077,
            "private regular evidence required",
        )
        data = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
        need(
            len(data) <= LIMIT
            and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            "source changed",
        )
        return data


def digest(data):
    return hashlib.sha256(data).hexdigest()


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        rows = [line.split()[1] for line in stream if line.startswith("mnt_id:")]
    need(len(rows) == 1, "mount identity")
    return rows[0]


def admit(fd, uuid):
    raw = subprocess.check_output(
        ["/usr/bin/findmnt", "-rn", "-T", DEST, "-o", "TARGET,FSTYPE,UUID"],
        text=True,
        timeout=10,
    ).strip()
    need(raw == f"{STATE} ext4 {uuid}", "state mount mismatch")
    block = os.stat("/dev/disk/by-uuid/" + uuid)
    need(
        stat.S_ISBLK(block.st_mode) and block.st_rdev == os.fstat(fd).st_dev,
        "mount device mismatch",
    )
    state = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        need(mount_id(state) == mount_id(fd), "nested mount")
    finally:
        os.close(state)
    vfs = os.fstatvfs(fd)
    need(
        vfs.f_bavail * vfs.f_frsize >= 16 * 1024**2 and vfs.f_favail >= 32,
        "capacity floor",
    )


def compare(source, blobs):
    need(digest(blobs["boot-acceptance.py"]) == HELPER, "helper pin")
    # Invoke verified bytes, not a mutable executable in the source directory.
    result = subprocess.run(
        [
            sys.executable,
            "-IB",
            "-c",
            blobs["boot-acceptance.py"].decode(),
            "compare",
            str(source / "before.json"),
            str(source / "after.json"),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )
    need(len(result.stdout) <= LIMIT, "comparison output bound")
    receipt = json.loads(result.stdout)
    need(receipt.get("state") == "local_boot_continuity_pass", "boot comparison hold")
    return result.stdout


def write(fd, name, data):
    child = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
    )
    with os.fdopen(child, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def copy(source, uuid):
    uid = os.geteuid()
    need(uid != 0 and os.uname().nodename == HOST, "controller operator only")
    need(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid), "UUID shape"
    )
    need(
        source.parent == Path.home() / ".local/state/quietmesh-boot-evidence"
        and re.fullmatch(r"boot\.[A-Za-z0-9]+", source.name),
        "exact legacy role",
    )
    with directory(source, uid) as src, directory(DEST, uid) as dest:
        need(
            set(os.listdir(src)) <= set(FILES) | {"comparison.json"},
            "unreviewed source entries",
        )
        blobs = {name: read(src, name, uid) for name in FILES}
        comparison = compare(source, blobs)
        need(
            all(read(src, name, uid) == data for name, data in blobs.items()),
            "source changed during comparison",
        )
        admit(dest, uuid)
        os.mkdir(source.name, 0o700, dir_fd=dest)
        target = os.open(
            source.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dest
        )
        try:
            need(mount_id(target) == mount_id(dest), "destination mount drift")
            blobs["comparison.json"] = comparison
            for name, data in blobs.items():
                write(target, name, data)
                need(read(target, name, uid) == data, "copy verification")
            admit(dest, uuid)
            receipt = {
                "schema": "quietmesh.controller-evidence-copy.v1",
                "source_retained": True,
                "independent_backup": False,
                "cleanup_authorized": False,
                "files": {name: digest(data) for name, data in blobs.items()},
            }
            write(
                target,
                "COPIED.json",
                (json.dumps(receipt, sort_keys=True) + "\n").encode(),
            )
            os.fsync(target)
            os.fsync(dest)
        finally:
            os.close(target)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument("--maintenance-closed", action="store_true", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(copy(args.source, args.state_uuid), sort_keys=True))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        sys.exit("HOLD evidence copy incomplete or not admitted; source retained")


if __name__ == "__main__":
    main()
