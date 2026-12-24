"""Inspect and extract a bounded Git archive as the unprivileged builder."""

import argparse
import re
import tarfile
from pathlib import Path, PurePosixPath

MAX_MEMBERS = 10_000
MAX_BYTES = 128 * 1024 * 1024


def extract_release(archive, destination, revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("invalid revision")
    if not destination.is_dir() or any(destination.iterdir()):
        raise ValueError("destination must be an empty directory")

    with tarfile.open(archive, "r:gz") as source:
        if source.pax_headers.get("comment") != revision:
            raise ValueError("Git archive revision mismatch")

        members = []
        names = set()
        size = 0
        for member in source:
            path = PurePosixPath(member.name)
            if (
                path.is_absolute()
                or not path.parts
                or ".." in path.parts
                or any(part in {".git", ".venv", ".secrets"} for part in path.parts)
                or path in names
                or not (member.isdir() or member.isfile())
                or member.size < 0
            ):
                raise ValueError("unsafe archive member")
            names.add(path)
            size += member.size
            if len(members) >= MAX_MEMBERS or size > MAX_BYTES:
                raise ValueError("archive limits exceeded")
            members.append(member)

        if not {"pyproject.toml", "uv.lock", "Makefile"} <= {
            str(p) for p in names
        }:
            raise ValueError("missing required source files")

        source.extractall(destination, members=members, filter="data")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("revision")
    args = parser.parse_args()
    try:
        extract_release(args.archive, args.destination, args.revision)
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f"FAIL archive: {exc}\n")
