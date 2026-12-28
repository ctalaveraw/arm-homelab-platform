"""Stage fixed native release artifacts under an admitted root-backed /srv role.

No observer activation, credential changes, storage operations or path migration.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

FILES = {
    "host_observe.py",
    "upgrade-host-observer",
    "enable-host-observer-lvm",
    "configure-pbs-audit",
    "recovery_operator.py",
    "recovery_engine.py",
    "recovery_wave.py",
    "recovery-compare02.json",
    "recovery_capture.py",
    "capture_fence.py",
    "recovery-capture02.json",
}
REQUIRED = {"host_observe.py", "upgrade-host-observer"}
LIMIT = 2 * 1024 * 1024
HEX = re.compile(r"[a-f0-9]{64}")
SHA = re.compile(r"[a-f0-9]{40}")
ENGINEERING_FLOORS = {
    "/srv/recovery/pve01/engineering": 40 * 1024**3,
    "/srv/recovery/pbs01/engineering": 8 * 1024**3,
}


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, "duplicate manifest field")
        result[key] = value
    return result


def manifest(raw, pin):
    need(
        len(raw) <= 16384
        and HEX.fullmatch(pin)
        and hashlib.sha256(raw).hexdigest() == pin,
        "manifest digest",
    )
    doc = json.loads(raw, object_pairs_hook=unique)
    need(isinstance(doc, dict) and set(doc) == {"revision", "files"}, "manifest shape")
    need(
        isinstance(doc["revision"], str) and SHA.fullmatch(doc["revision"]), "revision"
    )
    files = doc["files"]
    need(isinstance(files, dict) and REQUIRED <= set(files) <= FILES, "artifact scope")
    for value in files.values():
        need(isinstance(value, str) and HEX.fullmatch(value), "artifact digest")
    return doc


@contextmanager
def directory(path):
    need(
        path.startswith("/")
        and path != "/"
        and all(
            re.fullmatch(r"[A-Za-z0-9_.-]+", p) and p not in (".", "..")
            for p in path[1:].split("/")
        ),
        "path",
    )
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags)
    try:
        for part in path[1:].split("/"):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            need(
                info.st_uid == 0 and not info.st_mode & 0o022, "untrusted path ancestor"
            )
        yield fd
    finally:
        os.close(fd)


def read_file(fd, name):
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(child, "rb") as fh:
        info = os.fstat(fh.fileno())
        need(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_nlink == 1
            and not info.st_mode & 0o022,
            "source custody",
        )
        data = fh.read(LIMIT + 1)
        need(len(data) <= LIMIT, "source size")
    return data


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as fh:
        rows = [line.split()[1] for line in fh if line.startswith("mnt_id:")]
    need(len(rows) == 1, "mount identity")
    return rows[0]


def capacity_floor(path, vfs):
    need(path in ENGINEERING_FLOORS, "approved engineering role required")
    need(
        vfs.f_bavail * vfs.f_frsize >= ENGINEERING_FLOORS[path]
        and vfs.f_favail >= 1024,
        "capacity floor",
    )


def admit(fd, path, uuid):
    need(path in ENGINEERING_FLOORS, "approved engineering role required")
    need(re.fullmatch(r"[a-f0-9-]{36}", uuid), "UUID shape")
    info = os.fstat(fd)
    block = os.stat("/dev/disk/by-uuid/" + uuid)
    need(stat.S_ISBLK(block.st_mode) and block.st_rdev == info.st_dev, "UUID mismatch")
    need(info.st_dev == os.stat("/").st_dev, "not root-backed")
    root = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        mid = mount_id(fd)
        need(mid == mount_id(root), "not same mount as /")
    finally:
        os.close(root)
    with open("/proc/self/mountinfo", encoding="utf-8") as fh:
        raw = fh.read(1048577)
    need(len(raw) <= 1048576, "mountinfo limit")
    found_root = False
    for line in raw.splitlines():
        left, _, right = line.partition(" - ")
        fields = left.split()
        target = fields[4]
        need(not target.startswith(path + "/"), "nested mount")
        if fields[0] == mid:
            found_root = True
            need(
                target == "/"
                and fields[3] == "/"
                and "rw" in fields[5].split(",")
                and right.split()[0] in ("ext4", "xfs"),
                "root mount",
            )
    need(found_root, "root mount absent")
    capacity_floor(path, os.fstatvfs(fd))


def prepare_engineering(destination, uuid, expected, role):
    """Provision only the approved engineering role; never a coordination lock."""
    need(os.geteuid() == 0 and os.uname().nodename == expected, "host custody")
    need(
        role == "pbs01" and destination == "/srv/recovery/pbs01/engineering",
        "PBS engineering role required",
    )
    # Validate the existing /srv mount before making any directory.
    created = []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as stack:
        fd = stack.enter_context(directory("/srv"))
        admit(fd, destination, uuid)
        path = "/srv"
        for part in ("recovery", "pbs01", "engineering"):
            path += "/" + part
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                # Existing ancestors are never repaired, chowned or replaced.
                os.mkdir(part, 0o700 if part == "engineering" else 0o755, dir_fd=fd)
                created.append(path)
                os.fsync(fd)
                child = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, child)
            info = os.fstat(child)
            need(
                info.st_uid == 0 and not info.st_mode & 0o022, "untrusted path ancestor"
            )
            admit(child, destination, uuid)
            fd = child
    return {
        "schema": "quietmesh.native-engineering-prep.v1",
        "role": role,
        "root_uuid": uuid,
        "destination": destination,
        "created": created,
        "free_floor_bytes": ENGINEERING_FLOORS[destination],
        "activated": False,
        "lock_created": False,
        "execution_authorized": False,
        "release_authorized": False,
    }


def write_file(fd, name, data):
    handle = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
    )
    with os.fdopen(handle, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def stage(source, destination, pin, uuid, expected, role):
    need(os.geteuid() == 0, "root operator only")
    need(os.uname().nodename == expected, "hostname mismatch")
    need(
        role in ("pve01", "pbs01")
        and destination == f"/srv/recovery/{role}/engineering",
        "approved engineering role required",
    )
    need(source.startswith("/run/quietmesh-native-"), "ephemeral source required")
    with directory(source) as src, directory(destination) as dest:
        raw = read_file(src, "manifest.json")
        doc = manifest(raw, pin)
        blobs = {}
        for name, sha in doc["files"].items():
            data = read_file(src, name)
            need(hashlib.sha256(data).hexdigest() == sha, "artifact mismatch")
            blobs[name] = data
        admit(dest, destination, uuid)
        leaf = "quietmesh-release-" + doc["revision"]
        # Never overwrite an existing release or resume an incomplete stage implicitly.
        os.mkdir(leaf, 0o700, dir_fd=dest)
        sub = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dest)
        try:
            need(os.fstat(sub).st_dev == os.fstat(dest).st_dev, "stage mount drift")
            for name, data in blobs.items():
                write_file(sub, name, data)
            write_file(sub, "manifest.json", raw)
            admit(dest, destination, uuid)
            write_file(sub, "STAGED", (pin + "\n").encode())
            os.fsync(sub)
            os.fsync(dest)
        finally:
            os.close(sub)
        return {
            "staged": str(Path(destination) / leaf),
            "revision": doc["revision"],
            "manifest_sha256": pin,
            "artifacts": len(blobs),
            "activated": False,
        }


def verify_contents(fd, pin, revision):
    raw = read_file(fd, "manifest.json")
    doc = manifest(raw, pin)
    need(doc["revision"] == revision, "revision mismatch")
    # Full rollout review requires all artifacts, unlike partial staging.
    need(set(doc["files"]) == FILES, "incomplete full rollout artifacts")
    need(set(os.listdir(fd)) == FILES | {"manifest.json", "STAGED"}, "stage entries")
    need(read_file(fd, "STAGED") == (pin + "\n").encode(), "stage marker")
    for name, digest in doc["files"].items():
        need(
            hashlib.sha256(read_file(fd, name)).hexdigest() == digest,
            "artifact mismatch",
        )
    return len(doc["files"])


def verify(destination, pin, uuid, expected, role, revision):
    need(os.geteuid() == 0 and os.uname().nodename == expected, "host custody")
    need(
        role in ("pve01", "pbs01")
        and destination == f"/srv/recovery/{role}/engineering",
        "approved engineering role required",
    )
    need(SHA.fullmatch(revision), "revision")
    leaf = "quietmesh-release-" + revision
    with directory(destination) as dest, directory(destination + "/" + leaf) as sub:
        admit(dest, destination, uuid)
        need(mount_id(sub) == mount_id(dest), "stage mount drift")
        count = verify_contents(sub, pin, revision)
        admit(dest, destination, uuid)
        need(mount_id(sub) == mount_id(dest), "stage mount drift")
    return {
        "schema": "quietmesh.native-stage-review.v1",
        "host": expected,
        "role": role,
        "root_uuid": uuid,
        "revision": revision,
        "manifest_sha256": pin,
        "artifacts": count,
        "state": "verified_staged",
        "activated": False,
        "execution_authorized": False,
        "release_authorized": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source")
    mode.add_argument("--verify-revision")
    mode.add_argument("--prepare-engineering", action="store_true")
    parser.add_argument("--destination", required=True)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--root-uuid", required=True)
    parser.add_argument("--expected-host", required=True)
    parser.add_argument("--role", required=True, choices=("pve01", "pbs01"))
    args = parser.parse_args()
    try:
        if args.prepare_engineering:
            need(args.manifest_sha256 is None, "prepare mode has no manifest")
            print(
                json.dumps(
                    prepare_engineering(
                        args.destination, args.root_uuid, args.expected_host, args.role
                    ),
                    sort_keys=True,
                )
            )
            return
        need(args.manifest_sha256 is not None, "manifest required")
        common = (
            args.destination,
            args.manifest_sha256,
            args.root_uuid,
            args.expected_host,
            args.role,
        )
        result = (
            verify(*common, args.verify_revision)
            if args.verify_revision is not None
            else stage(args.source, *common)
        )
        print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, TypeError, IndexError):
        sys.exit(
            "HOLD native release not admitted or stage incomplete; inspect before retry"
        )


if __name__ == "__main__":
    main()
