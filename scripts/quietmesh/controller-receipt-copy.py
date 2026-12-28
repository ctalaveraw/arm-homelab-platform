"""Copy a single completed preflight receipt to private SD custody; never move."""

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_copy", Path(__file__).with_name("controller-evidence-copy.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
DEST = "/srv/storage/state/services/quietmesh-operator/recovery-receipts"
NAME = re.compile(r"preflight-([0-9a-f]{64})-[0-9a-f]{16}[.]json")


def copy(name, uuid, pin, *, review=False):
    uid = os.geteuid()
    base.need(uid != 0 and os.uname().nodename == base.HOST, "controller operator only")
    match = NAME.fullmatch(name)
    base.need(match and re.fullmatch(r"[0-9a-f]{64}", pin), "exact receipt and digest")
    base.need(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid), "UUID shape"
    )
    source = Path.home() / ".local/state/quietmesh-recovery"
    with base.directory(source, uid) as src, base.directory(DEST, uid) as dest:
        raw = base.read(src, name, uid)
        base.need(base.digest(raw) == pin, "source digest")
        doc = json.loads(raw)
        base.need(
            doc["proposal_id"] == match.group(1)
            and doc["capture_authorized"] is False
            and doc["release_authorized"] is False
            and doc["reservation_state"] == "not_reserved",
            "not completed preflight",
        )
        base.need(
            all(
                doc[r]["ok"] is True
                and doc[r]["capture_authorized"] is False
                and doc[r]["release_authorized"] is False
                and doc[r]["proposal_id"] == match.group(1)
                for r in ("pve", "pbs")
            ),
            "preflight host receipts",
        )
        base.admit(dest, uuid, DEST)
        try:
            prior = base.read(dest, name, uid)
        except FileNotFoundError:
            if not review:
                base.write(dest, name, raw)
                os.fsync(dest)
        else:
            base.need(prior == raw, "destination collision")
        base.need(
            (review or base.read(dest, name, uid) == raw)
            and base.read(src, name, uid) == raw,
            "copy verification",
        )
        base.admit(dest, uuid, DEST)
        return {
            "state": "copy_ready" if review else "copy_verified",
            "name": name,
            "sha256": pin,
            "source_retained": True,
            "independent_backup": False,
            "cleanup_authorized": False,
            "migration_authorized": False,
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--name", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--state-uuid", required=True)
    a = p.parse_args()
    try:
        print(json.dumps(copy(a.name, a.state_uuid, a.sha256), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("HOLD receipt copy; source retained")


if __name__ == "__main__":
    main()
