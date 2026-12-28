"""One read-only controller health report; never sends, restarts, or changes state."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

UNITS = (
    "quietmesh-mcp.service",
    "quietmesh-eligible-source.timer",
    "quietmesh-notify-sample.timer",
    "quietmesh-notify-send.timer",
    "quietmesh-eligible-source.service",
    "quietmesh-notify-sample.service",
    "quietmesh-notify-send.service",
)
PROPS = ("ActiveState", "UnitFileState", "Result", "ExecMainStatus", "NRestarts")
HOST = "home-phy-srv-deb-gitops-controller-01"


def run(*args):
    result = subprocess.run(args, capture_output=True, timeout=15, check=True)
    if len(result.stdout) > 262144:
        raise ValueError("output bound")
    return result.stdout.decode().strip()


def units(command=run):
    result = {}
    for unit in UNITS:
        text = command("/usr/bin/systemctl", "show", unit, *("-p" + p for p in PROPS))
        values = dict(line.split("=", 1) for line in text.splitlines())
        selected = {p: values[p] for p in PROPS if p in values}
        if unit.endswith(".timer") or unit == UNITS[0]:
            healthy = (
                selected.get("ActiveState") == "active"
                and selected.get("UnitFileState") == "enabled"
            )
        else:
            healthy = (
                selected.get("Result") == "success"
                and selected.get("ExecMainStatus") == "0"
            )
        result[unit] = {"healthy": healthy, **selected}
    return result


def notification(route, report):
    return {
        "route": route["state"],
        "managed": route["managed"],
        "provider": route.get("route", {}).get("provider"),
        "generation": route.get("route", {}).get("generation"),
        "feed": report["feed"],
        "sample_age_seconds": report["sample_age_seconds"],
        "pending": report["explicit_events"]["pending"],
        "accepted": report["explicit_events"]["accepted"],
        "exhausted": report["explicit_events"]["exhausted"],
        "trusted_source": report["trusted_source_activation"]["state"],
        "progress": report["progress_dispatch_readiness"]["state"],
        "phone_delivery_verified": False,
    }


def notify(command=run):
    def query(mode):
        return json.loads(
            command(
                "/usr/sbin/runuser",
                "-u",
                "quietmesh-notify",
                "--",
                "/usr/bin/python3",
                "-IB",
                "/usr/local/libexec/quietmesh-recovery-notify.py",
                mode,
            )
        )

    first = query("route-inventory")
    report = query("diagnose-deployed")
    if first != query("route-inventory"):
        raise ValueError("route changed")
    return notification(first, report)


def status(include_notify=False, command=run):
    if command("/usr/bin/hostname", "-s") != HOST:
        raise ValueError("wrong controller")
    release = Path("/run/quietmesh-mcp/release").read_text().strip()
    match = re.fullmatch(r"/srv/apps/quietmesh-mcp/releases/([a-f0-9]{40})", release)
    if not match:
        raise ValueError("active release shape")
    root = command(
        "/usr/bin/findmnt",
        "-rn",
        "-T",
        "/srv/storage/state/services",
        "-t",
        "ext4",
        "-o",
        "UUID",
    )
    if not re.fullmatch(r"[a-f0-9-]{36}", root):
        raise ValueError("state mount")
    checks = units(command)
    return {
        "schema": "quietmesh.controller-operator-status.v1",
        "release": match.group(1),
        "state_mount_uuid": root,
        "unit_health": checks,
        "notification": notify(command) if include_notify else {"state": "not_checked"},
        "unit_checks_pass": all(row["healthy"] for row in checks.values()),
        "external_mcp_verified": False,
        "execution_authorized": False,
        "release_authorized": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--notifications",
        action="store_true",
        help="Read managed sender state via its service identity (sudo required)",
    )
    args = parser.parse_args()
    try:
        if args.notifications and os.geteuid() != 0:
            raise ValueError("notification inspection requires sudo")
        result = status(args.notifications)
        print(json.dumps(result, indent=2, sort_keys=True))
        if not result["unit_checks_pass"]:
            sys.exit(1)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        sys.exit("HOLD controller status; no delivery or service changes")


if __name__ == "__main__":
    main()
