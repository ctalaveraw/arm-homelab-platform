"""Explicit root-to-owner encrypted route-control custody; never install or send."""
import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

# Explicit sibling imports also work with python -I on reviewed source.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_activation as activation
import notification_archive as archive
import notification_checkpoint_review as review
import notification_recovery_backup as backup
import notification_route_control as control
import notification_route_host as host

SCHEMA = "quietmesh.notification.credential-custody.v1"
AGE = "/usr/bin/age"
RECIPIENT = re.compile(r"age1[023456789acdefghjklmnpqrstuvwxyz]{58}")
SLOTS = {"token", "route-token"}
MAX_CAPSULE = 65536


def require(condition):
    if not condition:
        raise ValueError("credential custody held")


def route_for(checkpoint, manifest):
    report = review.inspect(checkpoint, manifest)
    require(report["route_authority"] is not None)
    raw = backup.read_private(checkpoint / backup.ROUTE_FILE, os.geteuid(), 0o600, backup.MAX_FILE)
    route = backup.validate_route_bytes(raw)
    require(route["authority_sha256"] == report["route_authority"]["authority_sha256"])
    return route


def validate_material(value, manifest, route):
    """Check the root pin and every named slot without returning secret material."""
    require(isinstance(value, dict) and set(value) == {"schema", "manifest_sha256", "control", "slots"}
            and value["schema"] == SCHEMA and value["manifest_sha256"] == manifest)
    document = control.validate(value["control"])
    require(document["authority_sha256"] == route["authority_sha256"] and document["grant"] is None)
    entries = document["credentials"]
    slots = value["slots"]
    require(isinstance(slots, dict) and set(slots) == {item["slot"] for item in entries}
            and set(slots) <= SLOTS)
    raw = {}
    for name, encoded in slots.items():
        require(isinstance(encoded, str) and len(encoded) <= 5464)
        token = base64.b64decode(encoded, validate=True)
        require(0 < len(token) <= host.MAX_SLOT_BYTES and base64.b64encode(token).decode() == encoded)
        raw[name] = token
    resolver = control.Control(lambda: document, raw.__getitem__, lambda: 0)
    for entry in entries:
        resolver.resolve(entry["ref"], entry["revision"])
    current = route["current"]["credential"]
    if current is not None:
        resolver.resolve(current["ref"], current["revision"])
    return {"state": "credential_material_matches", "manifest_sha256": manifest,
            "authority_sha256": route["authority_sha256"], "slots_verified": len(raw),
            "root_pin_verified": True, "provider_contacted": False,
            "production_restore_authorized": False}


def material(manifest, route, document, slot_reader):
    document = control.validate(document)
    require(document["grant"] is None and document["authority_sha256"] == route["authority_sha256"]
            and {item["slot"] for item in document["credentials"]} <= SLOTS)
    value = {"schema": SCHEMA, "manifest_sha256": manifest, "control": document,
             "slots": {item["slot"]: base64.b64encode(slot_reader(item["slot"])).decode()
                       for item in document["credentials"]}}
    result = validate_material(value, manifest, route)
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode(), result


def require_age():
    path = Path(AGE)
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0 and not info.st_mode & 0o022 and os.access(path, os.X_OK))


def age_run(args, data):
    require_age()
    # No shell, no secret arguments, no inherited AGE environment or diagnostics.
    result = subprocess.run([AGE, *args], input=data, capture_output=True, check=True, timeout=30,
                            env={"PATH": "/usr/bin:/bin", "LANG": "C"})
    require(0 < len(result.stdout) <= MAX_CAPSULE)
    return result.stdout


def publish_ciphertext(output, ciphertext):
    require(output.is_absolute() and output.parent.resolve(strict=True) == output.parent
            and output.suffix == ".age" and 0 < len(ciphertext) <= MAX_CAPSULE
            and ciphertext.startswith(b"age-encryption.org/v1\n"))
    archive.private_path(output.parent, directory=True)
    with tempfile.TemporaryDirectory(prefix=".credential-custody-", dir=output.parent) as scratch:
        candidate = Path(scratch) / "sealed.age"
        backup.write_item(Path(scratch), candidate.name, ciphertext)
        os.link(candidate, output, follow_symlinks=False)
        candidate.unlink()
        archive.fsync_dir(output.parent)
    return hashlib.sha256(ciphertext).hexdigest()


def seal(checkpoint, manifest, recipient, output, expected_uuid):
    require(RECIPIENT.fullmatch(recipient) and os.geteuid() == 0
            and checkpoint.parent == backup.transfer_target(expected_uuid)
            and checkpoint.name == "checkpoint-" + manifest
            and checkpoint not in output.parents and output.parent == checkpoint.parent)
    # Do not attempt to read any credential without a usable owner encryption tool.
    require_age()
    route = route_for(checkpoint, manifest)
    with activation.directory(backup.APPROVAL) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = backup.APPROVAL / host.CONTROL
        document = control.read_control(path)
        # Verify the current sender authority did not move since pair capture.
        observed = json.loads(backup.command(["/usr/sbin/runuser", "-u", "quietmesh-notify", "--",
                                               "/usr/bin/python3", "-IB", str(backup.PROGRAM),
                                               "route-inventory"]))
        require(observed["authority_sha256"] == route["authority_sha256"]
                and observed["state"] == "managed_pin_matched")
        plaintext, result = material(
            manifest, route, document,
            lambda slot: host.read_slot(backup.BASE.parent / "credentials", slot, uid=0))
        require(control.read_control(path) == document)
        ciphertext = age_run(["--encrypt", "--recipient", recipient], plaintext)
        require(control.read_control(path) == document
                and backup.transfer_target(expected_uuid) == checkpoint.parent)
    digest = publish_ciphertext(output, ciphertext)
    return {**result, "state": "encrypted_local_custody_staged", "ciphertext_sha256": digest,
            "independent_custody_verified": False, "decryption_rehearsed": False}


def verify(ciphertext, expected_sha, identity, manifest, route):
    require(review.HEX.fullmatch(expected_sha) and identity.is_absolute()
            and identity.resolve(strict=True) == identity)
    info = identity.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) in (0o400, 0o600) and info.st_nlink == 1
            and 0 < info.st_size <= 4096)
    identity_bytes = backup.read_private(identity, os.geteuid(), stat.S_IMODE(info.st_mode), 4096)
    lines = [line for line in identity_bytes.splitlines() if line and not line.startswith(b"#")]
    require(len(lines) == 1 and re.fullmatch(rb"AGE-SECRET-KEY-1[023456789ACDEFGHJKLMNPQRSTUVWXYZ]{58}", lines[0]))
    raw = backup.read_private(ciphertext, os.geteuid(), 0o600, MAX_CAPSULE)
    require(hashlib.sha256(raw).hexdigest() == expected_sha
            and raw.startswith(b"age-encryption.org/v1\n"))
    decoded = age_run(["--decrypt", "--identity", str(identity)], raw)
    result = validate_material(json.loads(decoded, object_pairs_hook=backup.trusted.unique), manifest, route)
    return {**result, "state": "encrypted_custody_rehearsed", "ciphertext_sha256": expected_sha,
            "decryption_rehearsed": True, "independent_custody_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cmd = sub.add_parser("seal")
    cmd.add_argument("checkpoint", type=Path)
    cmd.add_argument("manifest_sha256")
    cmd.add_argument("recipient")
    cmd.add_argument("output", type=Path)
    cmd.add_argument("state_uuid")
    cmd = sub.add_parser("verify")
    cmd.add_argument("checkpoint", type=Path)
    cmd.add_argument("manifest_sha256")
    cmd.add_argument("ciphertext", type=Path)
    cmd.add_argument("ciphertext_sha256")
    cmd.add_argument("identity", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "seal":
            result = seal(args.checkpoint, args.manifest_sha256, args.recipient, args.output, args.state_uuid)
        else:
            result = verify(args.ciphertext, args.ciphertext_sha256, args.identity,
                            args.manifest_sha256, route_for(args.checkpoint, args.manifest_sha256))
        print(json.dumps(result, sort_keys=True))
    except Exception:  # noqa: BLE001 - never print secrets, subprocess output, or private paths.
        parser.exit(1, "HOLD: encrypted credential custody unavailable; no restoration or delivery\n")


if __name__ == "__main__":
    main()
