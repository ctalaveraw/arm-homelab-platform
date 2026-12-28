"""Offline verification of a copied notification tar, never live restore or delivery."""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tarfile
import tempfile
from pathlib import Path

# Explicit sibling imports also work with python -I on reviewed source.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_archive as archive
import notification_checkpoint_review as review
import notification_recovery_backup as backup

HEX = re.compile(r"[a-f0-9]{64}")
PAIR = re.compile(r"pair-[a-z0-9_]{8}")
MAX_TAR = 2 * archive.MAX_BYTES + 2 * 1024 * 1024
MAX_MEMBERS = 550
CHUNK = 1024 * 1024


def require(condition):
    if not condition:
        raise ValueError("invalid offline custody evidence")


def copy_pinned(source, target, expected):
    """Copy once to private scratch, hashing the very bytes subsequently parsed."""
    require(HEX.fullmatch(expected) and source.is_absolute()
            and source.resolve(strict=True) == source)
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as reader:
        before = os.fstat(reader.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
                and stat.S_IMODE(before.st_mode) == 0o600 and before.st_nlink == 1
                and 0 < before.st_size <= MAX_TAR)
        digest = hashlib.sha256()
        size = 0
        with target.open("xb") as writer:
            os.fchmod(writer.fileno(), 0o600)
            while block := reader.read(CHUNK):
                size += len(block)
                require(size <= before.st_size)
                digest.update(block)
                writer.write(block)
        after = os.fstat(reader.fileno())
        require(size == before.st_size and digest.hexdigest() == expected
                and before.st_mtime_ns == after.st_mtime_ns
                and before.st_ctime_ns == after.st_ctime_ns
                and before.st_size == after.st_size)


def allowed(name, full):
    if not full:
        return name in {"manifest.json", "ledger.sqlite3", "progress.sqlite3"}
    return (name in review.FIXED | {
        "manifest.json", "SHA256SUMS", "approvals/" + backup.runtime.ACTIVE,
        "approvals/" + backup.runtime.PAUSED, backup.ROUTE_FILE, backup.SAMPLED_FILE,
    } or (name.startswith("terminal/journal/") and len(name.split("/")) == 3
          and backup.RECORD.fullmatch(name.split("/")[-1])))


def unpack(pinned, scratch, root_name, full):
    """Extract only the exact bounded regular-file vocabulary, never tar.extract."""
    root = scratch / root_name
    root.mkdir(mode=0o700)
    seen = set()
    explicit_dirs = set()
    files = set()
    with tarfile.open(pinned, "r:") as tar:
        for member in tar:
            require(len(seen) < MAX_MEMBERS and not member.pax_headers
                    and member.type in (tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.AREGTYPE))
            name = member.name
            require(name not in seen and not name.startswith("/")
                    and all(part not in ("", ".", "..") for part in name.split("/")))
            seen.add(name)
            parts = name.split("/")
            require(parts[0] == root_name)
            relative = "/".join(parts[1:])
            if member.isdir():
                require(member.size == 0)
                explicit_dirs.add(relative)
                continue
            require(relative and allowed(relative, full))
            maximum = backup.MAX_FILE if full else archive.MAX_BYTES
            if parts[-1] in ("manifest.json", "SHA256SUMS"):
                maximum = 262144 if full else 4096
            require(0 < member.size <= maximum)
            target = root / relative
            parent = root
            for component in parts[1:-1]:
                parent = parent / component
                parent.mkdir(mode=0o700, exist_ok=True)
            reader = tar.extractfile(member)
            require(reader is not None)
            with reader, target.open("xb") as writer:
                os.fchmod(writer.fileno(), 0o600)
                total = 0
                while block := reader.read(CHUNK):
                    total += len(block)
                    require(total <= member.size)
                    writer.write(block)
                require(total == member.size)
            files.add(relative)
        # tarfile stops at the first zero block. Reject trailing nonzero data.
        offset = tar.offset
        with pinned.open("rb") as stream:
            stream.seek(offset)
            tail = stream.read(CHUNK)
            require(len(tail) >= 1024 and not any(tail))
            while tail := stream.read(CHUNK):
                require(not any(tail))
    expected_dirs = {str(parent) for name in files for parent in Path(name).parents
                     if parent != Path(".")}
    require(explicit_dirs <= expected_dirs | {""})
    return root


def verify_pair_tar(tar_path, tar_sha, pair_name):
    require(PAIR.fullmatch(pair_name))
    with tempfile.TemporaryDirectory(prefix="quietmesh-custody-") as temp:
        scratch = Path(temp)
        pinned = scratch / "copy.tar"
        copy_pinned(tar_path, pinned, tar_sha)
        pair = unpack(pinned, scratch, pair_name, False)
        result = archive.verify_pair(pair, rehearse=True)
        return {"state": "verified_pair_custody", "tar_sha256": tar_sha,
                "pair": result, "producer_and_approvals_included": False,
                "external_route_pin_verified": False, "credential_slots_included": False,
                "production_restore_authorized": False, "delivery_attempted": False}


def verify_full_tar(tar_path, tar_sha, manifest_sha):
    require(HEX.fullmatch(manifest_sha))
    with tempfile.TemporaryDirectory(prefix="quietmesh-custody-") as temp:
        scratch = Path(temp)
        pinned = scratch / "copy.tar"
        copy_pinned(tar_path, pinned, tar_sha)
        root = unpack(pinned, scratch, "checkpoint-" + manifest_sha, True)
        result = review.inspect(root, manifest_sha, rehearse=True)
        return {"state": "verified_full_checkpoint_custody", "tar_sha256": tar_sha,
                "checkpoint": result, "producer_and_approvals_included": True,
                "credential_slots_included": False, "production_restore_authorized": False,
                "delivery_attempted": False}


def pack(source, output, manifest_sha=None):
    """Publish a new verified tar atomically in an existing private directory."""
    full = manifest_sha is not None
    require(source.is_absolute() and source.resolve(strict=True) == source
            and output.is_absolute() and output.parent.resolve(strict=True) == output.parent
            and output.suffix == ".tar" and source not in output.parents)
    archive.private_path(output.parent, directory=True)
    if full:
        require(HEX.fullmatch(manifest_sha) and source.name == "checkpoint-" + manifest_sha)
        original = review.inspect(source, manifest_sha)
    else:
        require(PAIR.fullmatch(source.name))
        original = archive.verify_pair(source)
    # Exact approved file list; do not recursively add arbitrary directory entries.
    if full:
        metadata = backup.verify_bundle(source, manifest_sha, os.geteuid())
        names = sorted(set(metadata["files"]) | {"manifest.json", "SHA256SUMS"})
    else:
        names = ["ledger.sqlite3", "manifest.json"]
        if original["progress"] is not None:
            names.append("progress.sqlite3")
    with tempfile.TemporaryDirectory(prefix=".quietmesh-custody-", dir=output.parent) as temp:
        stage = Path(temp) / "checkpoint.tar"
        with tarfile.open(stage, "w", format=tarfile.USTAR_FORMAT) as tar:
            stage.chmod(0o600)
            for name in names:
                path = source / name
                require(path.resolve(strict=True) == path and allowed(name, full))
                archive.private_path(path)
                tar.add(path, arcname=source.name + "/" + name, recursive=False)
        require(stage.stat().st_size <= MAX_TAR)
        with stage.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if full:
            verified = verify_full_tar(stage, digest, manifest_sha)
            require(review.inspect(source, manifest_sha) == original)
        else:
            verified = verify_pair_tar(stage, digest, source.name)
            require(verified["pair"] == {**original, "restore_rehearsed": True}
                    and archive.verify_pair(source) == original)
        archive.fsync_path(stage)
        # link is atomic and refuses an existing name, even a symlink.
        os.link(stage, output, follow_symlinks=False)
        stage.unlink()
        archive.fsync_dir(output.parent)
    return {**verified, "state": "published_verified_transfer",
            "independent_failure_domain_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="kind", required=True)
    for kind, identity in (("pair", "pair_name"), ("full", "manifest_sha256")):
        cmd = sub.add_parser(kind)
        cmd.add_argument("tar", type=Path)
        cmd.add_argument("tar_sha256")
        cmd.add_argument(identity)
    for kind in ("pack-pair", "pack-full"):
        cmd = sub.add_parser(kind)
        cmd.add_argument("source", type=Path)
        cmd.add_argument("output", type=Path)
        if kind == "pack-full":
            cmd.add_argument("manifest_sha256")
    args = parser.parse_args()
    try:
        if args.kind == "pair":
            result = verify_pair_tar(args.tar, args.tar_sha256, args.pair_name)
        elif args.kind == "full":
            result = verify_full_tar(args.tar, args.tar_sha256, args.manifest_sha256)
        else:
            result = pack(args.source, args.output, getattr(args, "manifest_sha256", None))
        print(json.dumps(result, sort_keys=True))
    except Exception:  # noqa: BLE001 - never print private paths or archive contents.
        parser.exit(1, "HOLD: offline custody verification failed; no restoration or delivery\n")


if __name__ == "__main__":
    main()
