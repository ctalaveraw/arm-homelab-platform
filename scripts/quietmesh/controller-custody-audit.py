"""Read-only exact controller evidence custody audit; no migration or cleanup."""

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "receipt_copy", Path(__file__).with_name("controller-receipt-copy.py")
)
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)
base = receipt.base


def boot_audit(name, uuid, uid):
    base.need(re.fullmatch(r"boot\.[A-Za-z0-9]+", name), "exact boot name")
    source = Path.home() / ".local/state/quietmesh-boot-evidence" / name
    with (
        base.directory(source, uid) as src,
        base.directory(base.DEST, uid) as root,
        base.directory(Path(base.DEST) / name, uid) as dst,
    ):
        base.admit(root, uuid)
        base.need(base.mount_id(root) == base.mount_id(dst), "nested mount")
        manifest = json.loads(base.read(dst, "COPIED.json", uid))
        base.need(
            manifest["schema"] == "quietmesh.controller-evidence-copy.v1"
            and manifest["helper_sha256"] == base.HELPER
            and manifest["source_retained"] is True
            and manifest["independent_backup"] is False
            and manifest["cleanup_authorized"] is False
            and set(manifest["files"]) == set(base.FILES) | {"comparison.json"},
            "copy manifest",
        )
        for filename, pin in manifest["files"].items():
            raw = base.read(dst, filename, uid)
            base.need(base.digest(raw) == pin, "destination digest drift")
            try:
                source_raw = base.read(src, filename, uid)
            except FileNotFoundError:
                base.need(filename == "comparison.json", "missing original")
            else:
                base.need(source_raw == raw, "original drift")
        base.need(manifest["files"]["boot-acceptance.py"] == base.HELPER, "helper pin")
        base.admit(root, uuid)
    return {"role": "boot-evidence", "name": name, "files": 4, "state": "verified"}


def receipt_audit(name, pin, uuid, uid):
    receipt.copy(name, uuid, pin, review=True)
    with base.directory(receipt.DEST, uid) as dst:
        base.admit(dst, uuid, receipt.DEST)
        base.need(
            base.digest(base.read(dst, name, uid)) == pin, "missing or changed copy"
        )
        base.admit(dst, uuid, receipt.DEST)
    return {"role": "recovery-receipts", "name": name, "state": "verified"}


def audit(boots, receipts, uuid):
    uid = os.geteuid()
    base.need(uid != 0 and os.uname().nodename == base.HOST, "controller operator only")
    base.need(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid), "UUID shape"
    )
    base.need(0 < len(boots) + len(receipts) <= 32, "exact cohort bound")
    names = boots + [name for name, _ in receipts]
    base.need(len(names) == len(set(names)), "duplicate")
    rows = []
    for name in boots:
        rows.append(boot_audit(name, uuid, uid))
    for name, pin in receipts:
        rows.append(receipt_audit(name, pin, uuid, uid))
    return {
        "schema": "quietmesh.controller-custody-audit.v1",
        "state": "verified",
        "rows": rows,
        "scope": "exact_selected_copies_only",
        "source_retained": True,
        "independent_backup": False,
        "migration_authorized": False,
        "cleanup_authorized": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument("--boot", action="append", default=[])
    parser.add_argument("--receipt", nargs=2, action="append", default=[])
    args = parser.parse_args()
    try:
        print(
            json.dumps(audit(args.boot, args.receipt, args.state_uuid), sort_keys=True)
        )
    except (ValueError, OSError, TypeError, KeyError):
        sys.exit("HOLD custody audit; no files changed")


if __name__ == "__main__":
    main()
