"""Review or copy exact completed operator receipts; no move or cleanup."""

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "receipt_copy", Path(__file__).with_name("controller-receipt-copy.py")
)
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)


def cohort(items, uuid, apply=False):
    base.base.need(0 < len(items) <= 32, "cohort bound")
    names = [name for name, _ in items]
    base.base.need(len(set(names)) == len(names), "duplicate receipt")
    base.base.need(
        all(
            base.NAME.fullmatch(name) and re.fullmatch(r"[0-9a-f]{64}", pin)
            for name, pin in items
        ),
        "exact receipt and digest",
    )
    result = {
        "schema": "quietmesh.receipt-copy-cohort.v1",
        "state": "review_only" if not apply else "copy_verified",
        "reviewed": [],
        "copied": [],
        "source_retained": True,
        "migration_authorized": False,
        "cleanup_authorized": False,
        "independent_backup": False,
    }
    for name, pin in items:
        try:
            base.copy(name, uuid, pin, review=True)
        except (OSError, ValueError, TypeError, KeyError):
            result.update(state="review_hold", held=name)
            return result
        result["reviewed"].append(name)
    if apply:
        for name, pin in items:
            try:
                base.copy(name, uuid, pin)
            except (OSError, ValueError, TypeError, KeyError):
                result.update(state="copy_hold", held=name)
                return result
            result["copied"].append(name)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-uuid", required=True)
    parser.add_argument(
        "--receipt", nargs=2, action="append", required=True, metavar=("NAME", "SHA256")
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = cohort(args.receipt, args.state_uuid, args.apply)
        print(json.dumps(result, sort_keys=True))
        if result["state"].endswith("hold"):
            sys.exit(1)
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit("HOLD receipt cohort; originals retained")


if __name__ == "__main__":
    main()
