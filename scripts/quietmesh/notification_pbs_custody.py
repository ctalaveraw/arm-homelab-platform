"""Prepare/verify a private PBS input or restored package; never contact PBS."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from itertools import islice
from pathlib import Path

# Explicit sibling imports also work with python -I on reviewed source.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_archive as archive
import notification_checkpoint_review as review
import notification_credential_custody as credentials
import notification_custody as custody
import notification_recovery_backup as backup

SCHEMA = "quietmesh.notification.pbs-handoff.v1"
TAR = "checkpoint.tar"
CAPSULE = "credentials.age"
RECEIPT = "receipt.json"


def require(condition):
    if not condition:
        raise ValueError("notification PBS handoff held")


def inspect_payload(root, tar_sha, manifest, capsule_sha, identity):
    require(all(review.HEX.fullmatch(item) for item in (tar_sha, manifest, capsule_sha)))
    with tempfile.TemporaryDirectory(prefix="quietmesh-pbs-review-") as temp:
        scratch = Path(temp)
        pinned = scratch / TAR
        custody.copy_pinned(root / TAR, pinned, tar_sha)
        checkpoint = custody.unpack(pinned, scratch, "checkpoint-" + manifest, True)
        report = review.inspect(checkpoint, manifest, rehearse=True)
        route = credentials.route_for(checkpoint, manifest)
        sealed = credentials.verify(root / CAPSULE, capsule_sha, identity, manifest, route)
        require(sealed["authority_sha256"] == report["route_authority"]["authority_sha256"])
        return {"schema": SCHEMA, "manifest_sha256": manifest, "tar_sha256": tar_sha,
                "ciphertext_sha256": capsule_sha, "authority_sha256": sealed["authority_sha256"],
                "terminal_cursor": report["terminal_cursor"], "credential_slots_verified": sealed["slots_verified"]}


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def prepare(tar, tar_sha, manifest, capsule, capsule_sha, identity, output):
    require(output.is_absolute() and output.parent.resolve(strict=True) == output.parent
            and output.name not in ("", ".", "..") and output not in tar.parents
            and output not in capsule.parents and output not in identity.parents)
    archive.private_path(output.parent, directory=True)
    # Exclusive creation. A crash/hold leaves an incomplete package, NEVER a receipt.
    output.mkdir(mode=0o700)
    custody.copy_pinned(tar, output / TAR, tar_sha)
    raw = backup.read_private(capsule, os.geteuid(), 0o600, credentials.MAX_CAPSULE)
    require(hashlib.sha256(raw).hexdigest() == capsule_sha)
    backup.write_item(output, CAPSULE, raw)
    data = inspect_payload(output, tar_sha, manifest, capsule_sha, identity)
    digest = backup.write_item(output, RECEIPT, encode(data))
    archive.fsync_dir(output)
    archive.fsync_dir(output.parent)
    return {"state": "pbs_input_verified", "receipt_sha256": digest, **data,
            "pbs_contacted": False, "production_restore_authorized": False}


def verify(root, receipt_sha, identity):
    require(review.HEX.fullmatch(receipt_sha) and root.is_absolute() and root.resolve(strict=True) == root)
    archive.private_path(root, directory=True)
    require({item.name for item in islice(root.iterdir(), 4)} == {TAR, CAPSULE, RECEIPT})
    raw = backup.read_private(root / RECEIPT, os.geteuid(), 0o600, 4096)
    require(hashlib.sha256(raw).hexdigest() == receipt_sha)
    value = json.loads(raw, object_pairs_hook=backup.trusted.unique)
    data = inspect_payload(root, value["tar_sha256"], value["manifest_sha256"],
                           value["ciphertext_sha256"], identity)
    require(raw == encode(data))
    return {"state": "pbs_package_rehearsed", "receipt_sha256": receipt_sha, **data,
            "pbs_contacted": False, "pbs_snapshot_verified": False, "production_restore_authorized": False}


def verify_recovery_identity(root, receipt_sha, primary, recovery):
    """Exercise both native identities against the same retained package.

    Distinct mounted filesystems are a minimum separation check, not proof
    of distinct physical media or offsite custody.
    """
    for identity in (primary, recovery):
        require(identity.is_absolute() and identity.resolve(strict=True) == identity
                and root not in identity.parents)
    require(primary != recovery and primary.stat().st_dev != recovery.stat().st_dev
            and root.stat().st_dev != recovery.stat().st_dev)
    first = verify(root, receipt_sha, primary)
    second = verify(root, receipt_sha, recovery)
    require(first == second and first["state"] == "pbs_package_rehearsed")
    return {**first, "state": "owner_recovery_identity_rehearsed",
            "separate_recovery_filesystem": True, "physical_independence_verified": False,
            "offsite_custody_verified": False, "pbs_key_recovery_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cmd = sub.add_parser("prepare")
    cmd.add_argument("tar", type=Path)
    cmd.add_argument("tar_sha256")
    cmd.add_argument("manifest_sha256")
    cmd.add_argument("capsule", type=Path)
    cmd.add_argument("ciphertext_sha256")
    cmd.add_argument("identity", type=Path)
    cmd.add_argument("output", type=Path)
    cmd = sub.add_parser("verify")
    cmd.add_argument("package", type=Path)
    cmd.add_argument("receipt_sha256")
    cmd.add_argument("identity", type=Path)
    cmd = sub.add_parser("verify-recovery")
    cmd.add_argument("package", type=Path)
    cmd.add_argument("receipt_sha256")
    cmd.add_argument("identity", type=Path)
    cmd.add_argument("recovery_identity", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            result = prepare(args.tar, args.tar_sha256, args.manifest_sha256,
                             args.capsule, args.ciphertext_sha256, args.identity, args.output)
        elif args.action == "verify":
            result = verify(args.package, args.receipt_sha256, args.identity)
        else:
            result = verify_recovery_identity(args.package, args.receipt_sha256,
                                              args.identity, args.recovery_identity)
        print(json.dumps(result, sort_keys=True))
    except Exception:  # noqa: BLE001 - private inputs and process details are never logged.
        parser.exit(1, "HOLD: notification PBS handoff unavailable or incomplete; no PBS contact or restoration\n")


if __name__ == "__main__":
    main()
