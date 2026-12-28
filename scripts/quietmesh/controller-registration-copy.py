"""Preserve an exact remote registration descriptor; not an endpoint activation."""

import argparse
import importlib.util
import json
import os
import re
import sys
import uuid as uuidlib
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_copy", Path(__file__).with_name("controller-evidence-copy.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
DEST = "/srv/storage/state/services/quietmesh-operator/remote-endpoints"


def unique(pairs):
    doc = dict(pairs)
    base.need(len(doc) == len(pairs), "duplicate descriptor key")
    return doc


def descriptor(raw, pin):
    base.need(len(raw) <= 8192 and base.digest(raw) == pin, "descriptor pin")
    doc = json.loads(raw, object_pairs_hook=unique)
    base.need(
        set(doc)
        == {"schema", "endpoint_id", "service", "profile_sha256", "tools", "transport"},
        "descriptor shape",
    )
    base.need(
        doc["schema"] == "quietmesh.native-registration.v1"
        and doc["transport"] == "owner_forwarded_unix",
        "descriptor contract",
    )
    base.need(
        re.fullmatch(r"[a-z][a-z0-9-]{0,63}", doc["endpoint_id"]), "endpoint identity"
    )
    base.need(re.fullmatch(r"[a-z][a-z0-9_]{0,63}_readonly", doc["service"]), "service")
    base.need(re.fullmatch(r"[a-f0-9]{64}", doc["profile_sha256"]), "profile pin")
    tools = doc["tools"]
    base.need(
        isinstance(tools, list)
        and 0 < len(tools) <= 54
        and all(
            isinstance(t, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", t)
            for t in tools
        )
        and tools == sorted(set(tools)),
        "tool scope",
    )
    return doc["endpoint_id"] + "-" + pin + ".json"


def copy(source, state_uuid, pin, apply=False):
    uid = os.geteuid()
    base.need(uid != 0 and os.uname().nodename == base.HOST, "controller operator only")
    base.need(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", state_uuid),
        "UUID shape",
    )
    base.need(
        source.parent == Path(f"/run/user/{uid}")
        and re.fullmatch(r"qm-reg[.][A-Za-z0-9]+", source.name),
        "private forward directory",
    )
    with base.directory(source, uid) as src, base.directory(DEST, uid) as dest:
        raw = base.read(src, "registration.json", uid)
        name = descriptor(raw, pin)
        base.admit(dest, state_uuid, DEST)
        try:
            base.need(base.read(dest, name, uid) == raw, "destination collision")
        except FileNotFoundError:
            if apply:
                # Publish a fully synced file without replacing any existing entry.
                tmp = ".registration-" + uuidlib.uuid4().hex
                base.write(dest, tmp, raw)
                try:
                    os.link(
                        tmp,
                        name,
                        src_dir_fd=dest,
                        dst_dir_fd=dest,
                        follow_symlinks=False,
                    )
                finally:
                    os.unlink(tmp, dir_fd=dest)
                    os.fsync(dest)
        base.need(base.read(src, "registration.json", uid) == raw, "source drift")
        if apply:
            base.need(base.read(dest, name, uid) == raw, "copy verification")
        base.admit(dest, state_uuid, DEST)
        return {
            "schema": "quietmesh.registration-custody.v1",
            "state": "copy_verified" if apply else "review_only",
            "name": name,
            "sha256": pin,
            "source_retained": True,
            "independent_backup": False,
            "migration_authorized": False,
            "cleanup_authorized": False,
            "remote_acceptance_verified": False,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                copy(args.source, args.state_uuid, args.sha256, args.apply),
                sort_keys=True,
            )
        )
    except FileNotFoundError:
        sys.exit(
            "HOLD registration custody: runtime descriptor or custody role missing; source retained"
        )
    except PermissionError:
        sys.exit("HOLD registration custody: access denied; source retained")
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit(
            "HOLD registration custody: descriptor, private ownership or mount validation failed; source retained"
        )


if __name__ == "__main__":
    main()
