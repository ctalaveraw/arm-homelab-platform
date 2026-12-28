"""Copy one completed controller recovery run; never switch the active writer."""

import argparse
import fcntl
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_copy", Path(__file__).with_name("controller-evidence-copy.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
LEGACY = Path("/home/runner/.local/state/quietmesh-recovery")
DEST = "/srv/storage/state/services/quietmesh-operator/recovery-work"
LIMIT = 8 * 1024**2
TOTAL = 64 * 1024**2
NAMES = {
    "complete",
    "approval.json",
    "plan.json",
    "events.jsonl",
    "terminal-postconditions.json",
    "pve.known_hosts",
    "pbs.known_hosts",
    "rows.json",
    "all-rows.json",
    "predecessor.json",
    "worker-started",
    "runner.py",
}


def read(fd, name, uid):
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(child, "rb") as stream:
        before = os.fstat(stream.fileno())
        base.need(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == uid
            and before.st_nlink == 1
            and not before.st_mode & 0o077
            and before.st_size <= LIMIT,
            "private bounded file",
        )
        data = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
        base.need(
            len(data) <= LIMIT
            and len(data) == before.st_size
            and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            "source changed",
        )
        return data


def snapshot(fd, uid):
    names = sorted(os.listdir(fd))
    base.need(
        len(names) <= 256
        and {"complete", "approval.json", "events.jsonl"} <= set(names),
        "completed run inventory",
    )
    blobs = {}
    size = 0
    for name in names:
        base.need(
            name in NAMES or re.fullmatch(r"[a-f0-9]{64}\.json", name),
            "unreviewed run entry",
        )
        data = read(fd, name, uid)
        size += len(data)
        base.need(size <= TOTAL, "cohort byte limit")
        blobs[name] = data
    base.need(blobs["complete"] == b"complete\n", "completion marker")
    return blobs


def receipt(run, blobs, lock):
    result = {
        "schema": "quietmesh.recovery-work-copy.v1",
        "run": run,
        "lock": list(lock),
        "files": {name: base.digest(data) for name, data in blobs.items()},
        "bytes": sum(map(len, blobs.values())),
        "source_retained": True,
        "migration_authorized": False,
        "cleanup_authorized": False,
        "independent_backup": False,
    }
    result["manifest_sha256"] = base.digest(json.dumps(result, sort_keys=True).encode())
    return result


def execute(args):
    uid = os.geteuid()
    base.need(uid != 0 and os.uname().nodename == base.HOST, "controller operator only")
    base.need(
        re.fullmatch(r"[a-f0-9]{8}(?:-[0-9a-f]{4}){3}-[a-f0-9]{12}", args.state_uuid),
        "UUID shape",
    )
    base.need(re.fullmatch(r"[a-f0-9]{64}", args.run), "exact run")
    expected = (args.lock_device, args.lock_inode)
    with (
        base.directory(LEGACY, uid) as root,
        base.directory(LEGACY / args.run, uid) as src,
    ):
        lock = os.open("lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
        try:
            info = os.fstat(lock)
            base.need(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == uid
                and info.st_nlink == 1
                and not info.st_mode & 0o022
                and (info.st_dev, info.st_ino) == expected,
                "existing lock identity",
            )
            if args.apply:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            blobs = snapshot(src, uid)
            report = receipt(args.run, blobs, expected)
            if not args.apply:
                return {**report, "state": "review_only"}
            base.need(
                args.manifest_sha256 == report["manifest_sha256"],
                "manifest review mismatch",
            )
            with base.directory(DEST, uid) as dest:
                base.admit(dest, args.state_uuid, DEST)
                vfs = os.fstatvfs(dest)
                base.need(
                    vfs.f_bavail * vfs.f_frsize >= report["bytes"] + 16 * 1024**2
                    and vfs.f_favail >= len(blobs) + 32,
                    "copy capacity",
                )
                name = "staged-" + args.run + "-" + report["manifest_sha256"]
                os.mkdir(name, 0o700, dir_fd=dest)
                target = os.open(
                    name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dest
                )
                try:
                    base.need(
                        base.mount_id(target) == base.mount_id(dest), "nested mount"
                    )
                    for filename, data in blobs.items():
                        base.write(target, filename, data)
                        base.need(read(target, filename, uid) == data, "copy mismatch")
                    base.need(snapshot(src, uid) == blobs, "source changed")
                    final = os.stat("lock", dir_fd=root, follow_symlinks=False)
                    base.need((final.st_dev, final.st_ino) == expected, "lock replaced")
                    base.admit(dest, args.state_uuid, DEST)
                    report = {**report, "state": "copy_verified", "directory": name}
                    base.write(
                        target,
                        "COPIED.json",
                        (json.dumps(report, sort_keys=True) + "\n").encode(),
                    )
                    os.fsync(target)
                    os.fsync(dest)
                finally:
                    os.close(target)
            return report
        finally:
            os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument("--lock-device", type=int, required=True)
    parser.add_argument("--lock-inode", type=int, required=True)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(execute(args), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        allowed = {
            "controller operator only",
            "UUID shape",
            "exact run",
            "untrusted ancestor",
            "private operator directory required",
            "existing lock identity",
            "completed run inventory",
            "unreviewed run entry",
            "private bounded file",
            "source changed",
            "cohort byte limit",
            "completion marker",
            "manifest review mismatch",
            "copy capacity",
            "nested mount",
            "copy mismatch",
            "lock replaced",
            "state mount mismatch",
        }
        reason = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc) in allowed
            else "missing_path"
            if isinstance(exc, FileNotFoundError)
            else "permission_denied"
            if isinstance(exc, PermissionError)
            else "lock_busy"
            if isinstance(exc, BlockingIOError)
            else "source_or_destination_unavailable"
        )
        print(
            json.dumps(
                {
                    "state": "held",
                    "reason": reason,
                    "source_retained": True,
                    "migration_authorized": False,
                    "cleanup_authorized": False,
                }
            )
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
