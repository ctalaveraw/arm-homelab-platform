"""Verify exact completed recovery cohort against a separately mounted backup."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

MAX_FILE = 16 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
SHA = re.compile(r"[a-f0-9]{64}")
NAME = re.compile(r"[A-Za-z0-9_.-]{1,160}")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def open_directory(path):
    path = Path(path)
    require(path.is_absolute() and path.resolve() == path, "directory_path")
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def read_file(fd, name, device):
    require(NAME.fullmatch(name) and name not in (".", ".."), "file_name")
    file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(before.st_mode)
            and before.st_dev == device
            and before.st_size <= MAX_FILE,
            "file_shape",
        )
        raw = stream.read(MAX_FILE + 1)
        after = os.fstat(stream.fileno())
        require(
            len(raw) == before.st_size
            and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            "file_changed",
        )
        return raw


def verify(source, backup, manifest, manifest_pin):
    require(
        SHA.fullmatch(manifest_pin)
        and hashlib.sha256(manifest).hexdigest() == manifest_pin,
        "manifest_pin",
    )
    report = json.loads(manifest)
    require(
        report.get("schema") == "quietmesh.recovery-work-copy.v1"
        and report.get("state") == "copy_verified",
        "manifest_state",
    )
    files = report["files"]
    require(
        isinstance(files, dict) and 1 <= len(files) <= 512 and "complete" in files,
        "manifest_files",
    )
    require(
        all(isinstance(v, str) and SHA.fullmatch(v) for v in files.values()),
        "manifest_hash",
    )
    src = open_directory(source)
    try:
        dst = open_directory(backup)
        try:
            devices = [os.fstat(fd).st_dev for fd in (src, dst)]
            require(devices[0] != devices[1], "same_filesystem")
            total = 0
            for name, expected in sorted(files.items()):
                a = read_file(src, name, devices[0])
                b = read_file(dst, name, devices[1])
                total += len(a)
                require(
                    total <= MAX_TOTAL
                    and hashlib.sha256(a).hexdigest() == expected
                    and a == b,
                    "content_mismatch",
                )
            require(total == report["bytes"], "byte_count")
            return {
                "schema": "quietmesh.controller-backup-verification.v1",
                "state": "exact_copy_verified",
                "files": len(files),
                "bytes": total,
                "devices": devices,
                "copy_receipt_sha256": manifest_pin,
                "separate_filesystem": True,
                "independent_physical_custody_verified": False,
                "restore_application_verified": False,
                "migration_authorized": False,
                "cleanup_authorized": False,
                "source_retained": True,
            }
        finally:
            os.close(dst)
    finally:
        os.close(src)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", required=True)
    p.add_argument("--backup", required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--sha256", required=True)
    a = p.parse_args()
    try:
        require(os.geteuid() != 0, "operator_only")
        fd = os.open(a.receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "receipt_shape")
            raw = stream.read(262145)
        require(len(raw) <= 262144, "receipt_bound")
        print(json.dumps(verify(a.source, a.backup, raw, a.sha256), sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        known = {
            "directory_path",
            "file_name",
            "file_shape",
            "file_changed",
            "manifest_pin",
            "manifest_state",
            "manifest_files",
            "manifest_hash",
            "same_filesystem",
            "content_mismatch",
            "byte_count",
            "operator_only",
            "receipt_shape",
            "receipt_bound",
        }
        reason = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc) in known
            else "unavailable"
        )
        print(
            json.dumps(
                {
                    "state": "held",
                    "reason": reason,
                    "migration_authorized": False,
                    "cleanup_authorized": False,
                }
            )
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
