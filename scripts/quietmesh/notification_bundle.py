"""Deterministic offline source-bundle manifest; no installation or execution."""
import hashlib
import os
import stat
from pathlib import Path

from notification_adapters import encode

SCHEMA = "quietmesh.notification.source-bundle.v1"
FILES = ("notification_adapters.py", "notification_core.py", "notification_gotify.py",
         "notification_portable.py", "notification_provider.py", "notification_routing.py",
         "notification_bundle.py")
MAX_FILE_BYTES = 256 * 1024


def require(condition):
    if not condition:
        raise ValueError("notification source bundle held")


def source_bytes(root, name):
    path = root / name
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_FILE_BYTES)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require((before.st_dev, before.st_ino) == (opened.st_dev, opened.st_ino))
        data = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
    current = path.lstat()
    def identity(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    require(identity(before) == identity(opened) == identity(after) == identity(current)
            and len(data) == before.st_size)
    return data


def manifest(root):
    root = Path(root)
    require(root.is_dir() and not root.is_symlink())
    files = []
    for name in sorted(FILES):
        data = source_bytes(root, name)
        files.append({"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    result = {"schema": SCHEMA, "files": files, "python_minimum": "3.9",
              "includes_credentials": False, "includes_runtime_state": False}
    return {**result, "manifest_sha256": hashlib.sha256(encode(result)).hexdigest()}


def verify(root, expected):
    current = manifest(root)
    require(encode(expected) == encode(current))
    return {"state": "source_bundle_verified", "manifest_sha256": current["manifest_sha256"],
            "files_verified": len(FILES), "source_authenticity_verified": False,
            "installed": False, "delivery_attempted": False}
