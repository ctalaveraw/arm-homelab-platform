"""Read-only controller boot evidence. No service actions or delivery attempts."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HOST = "home-phy-srv-deb-gitops-controller-01"
RELEASE_ROOT = "/srv/apps/quietmesh-mcp/releases/"
SCHEMA = "quietmesh.controller-boot-evidence.v1"
GATEWAY = "quietmesh-mcp.service"
TIMERS = ("quietmesh-eligible-source.timer", "quietmesh-notify-sample.timer",
          "quietmesh-notify-send.timer")
SERVICES = ("quietmesh-eligible-source.service", "quietmesh-notify-sample.service",
            "quietmesh-notify-send.service")
UNITS = (GATEWAY, *TIMERS, *SERVICES)
PROGRAM = "/usr/local/libexec/quietmesh-recovery-notify.py"
MAX_BYTES = 262144
SHA = re.compile(r"[0-9a-f]{64}")
REV = re.compile(r"[0-9a-f]{40}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Hold(ValueError):
    """Controlled, safe diagnostic text."""


def require(value, reason):
    if not value:
        raise Hold(reason)


def integer(value):
    require(type(value) is int and value >= 0, "invalid counter")
    return value


def token(value, pattern):
    require(isinstance(value, str) and pattern.fullmatch(value), "invalid identity")
    return value


def command(*args):
    result = subprocess.run(args, capture_output=True, check=True, timeout=15)
    require(len(result.stdout) <= MAX_BYTES, "output bound")
    return result.stdout.decode().strip()


def notify(action):
    return json.loads(command("/usr/sbin/runuser", "-u", "quietmesh-notify", "--",
                              "/usr/bin/python3", "-IB", PROGRAM, action))


def timer_trigger(unit):
    # systemctl may render a monotonic timer property as a human duration.
    # Read the typed systemd D-Bus uint64 in microseconds instead.
    service = "org.freedesktop.systemd1"
    manager = "/org/freedesktop/systemd1"
    raw = command("/usr/bin/busctl", "--system", "call", service, manager,
                  service + ".Manager", "GetUnit", "s", unit)
    path = re.fullmatch(r'o "(/org/freedesktop/systemd1/unit/[A-Za-z0-9_]+)"', raw)
    require(path is not None, "timer unit identity")
    raw = command("/usr/bin/busctl", "--system", "get-property", service, path.group(1),
                  service + ".Timer", "LastTriggerUSecMonotonic")
    match = re.fullmatch(r"t ([0-9]{1,20})", raw)
    require(match is not None and int(match.group(1)) < 2**64, "timer monotonic type")
    return match.group(1)


def properties(unit):
    names = ("ActiveState", "UnitFileState", "Result", "ExecMainStatus",
             "ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic", "NRestarts")
    raw = command("/usr/bin/systemctl", "show", unit, *("-p" + n for n in names))
    values = dict(line.split("=", 1) for line in raw.splitlines())
    result = {k: values[k] for k in names if k in values}
    if unit in TIMERS:
        result["LastTriggerUSecMonotonic"] = timer_trigger(unit)
    return result


def project(route, report):
    require(route["state"] == "managed_pin_matched" and route["managed"] is True,
            "managed route not matched")
    identity = route["route"]
    require(identity["provider"] == "gotify", "expected managed Gotify")
    terminal = report["trusted_source_activation"]
    progress = report["progress_dispatch_readiness"]
    events = report["explicit_events"]
    inventory = report["progress_state_inventory"]
    require(report["feed"] == "observed" and terminal["state"] == "active"
            and progress["state"] == "active"
            and progress["producer_contract_eligible"] is True
            and progress["live_dispatch_enabled"] is True, "producer not ready")
    require(integer(terminal["cursor"]) == integer(progress["terminal_cursor"]),
            "terminal/progress cursor mismatch")
    require(events["initialized"] is True and inventory["state"] == "ready",
            "uninitialized ledger")
    require(report["status_pending"] is False and report["status_exhausted"] is False,
            "unsettled status")
    for value in (events["pending"], events["exhausted"],
                  inventory["pending_scopes"], inventory["exhausted_scopes"],
                  inventory["fenced_pending_scopes"], inventory["retired_pending_scopes"],
                  progress["fresh_eligible_scopes"]):
        require(integer(value) == 0, "unsettled queue")
    return {
        "authority_sha256": token(route["authority_sha256"], SHA),
        "configuration_sha256": token(identity["configuration_sha256"], SHA),
        "generation": integer(identity["generation"]),
        "terminal_cursor": integer(terminal["cursor"]),
        "terminal_fences": integer(inventory["terminal_fences"]),
        "accepted": integer(events["accepted"]),
        "sample_age_seconds": integer(report["sample_age_seconds"]),
    }


def capture(release, platform, mount_uuid):
    require(os.geteuid() == 0 and command("/usr/bin/hostname", "-s") == HOST,
            "wrong controller or identity")
    require(command("/usr/sbin/runuser", "-u", "runner", "--", "/usr/bin/git",
                    "-C", "/srv/platform", "rev-parse", "HEAD") == platform,
            "platform pin mismatch")
    require(not command("/usr/sbin/runuser", "-u", "runner", "--", "/usr/bin/git",
                        "-C", "/srv/platform", "status", "--porcelain"),
            "platform checkout modified")
    require(Path("/run/quietmesh-mcp/release").read_text().strip() == RELEASE_ROOT + release,
            "release pin mismatch")
    require(command("/usr/bin/findmnt", "-rn", "-T", "/srv/storage/state/services",
                    "-t", "ext4", "-o", "FSTYPE,UUID") == "ext4 " + mount_uuid, "state mount mismatch")
    require(not command("/usr/bin/systemctl", "--failed", "--no-legend", "--plain"),
            "failed units present")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    units = {unit: properties(unit) for unit in UNITS}
    first_route = notify("route-inventory")
    state = project(first_route, notify("diagnose-deployed"))
    require(first_route == notify("route-inventory"), "route changed during capture")
    require(boot == Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "boot changed during capture")
    return {"schema": SCHEMA, "host": HOST, "boot_id": token(boot, UUID),
            "release": release, "platform": platform, "mount_uuid": mount_uuid,
            "captured_at": int(time.time()), "units": units, "state": state}


def validate(receipt):
    require(receipt["schema"] == SCHEMA and receipt["host"] == HOST, "receipt identity")
    token(receipt["boot_id"], UUID)
    token(receipt["mount_uuid"], UUID)
    token(receipt["release"], REV)
    token(receipt["platform"], REV)
    integer(receipt["captured_at"])
    units = receipt["units"]
    require(set(units) == set(UNITS), "unit scope")
    for unit in (GATEWAY, *TIMERS):
        require(units[unit]["ActiveState"] == "active"
                and units[unit]["UnitFileState"] == "enabled", "unit not active/enabled")
    require(units[GATEWAY]["Result"] == "success"
            and units[GATEWAY]["NRestarts"] == "0", "gateway unhealthy")
    for unit in SERVICES:
        u = units[unit]
        require(u["ActiveState"] == "inactive" and u["Result"] == "success"
                and u["ExecMainStatus"] == "0"
                and 0 < int(u["ExecMainStartTimestampMonotonic"]) <= int(u["ExecMainExitTimestampMonotonic"]),
                "oneshot not successfully finished this boot")
    for unit in TIMERS:
        require(int(units[unit]["LastTriggerUSecMonotonic"]) > 0,
                "timer has not triggered this boot")
    state = receipt["state"]
    token(state["authority_sha256"], SHA)
    token(state["configuration_sha256"], SHA)
    require(integer(state["generation"]) > 0, "invalid generation")
    for key in ("terminal_cursor", "terminal_fences", "accepted", "sample_age_seconds"):
        integer(state[key])
    require(state["sample_age_seconds"] <= 300, "sample older than five minutes")
    return receipt


def compare(before, after):
    validate(before)
    validate(after)
    require(before["boot_id"] != after["boot_id"], "same boot")
    require(after["captured_at"] > before["captured_at"], "receipt order")
    for field in ("host", "release", "platform", "mount_uuid"):
        require(before[field] == after[field], "deployment identity drift")
    for field in ("authority_sha256", "configuration_sha256", "generation"):
        require(before["state"][field] == after["state"][field], "route identity drift")
    for field in ("terminal_cursor", "terminal_fences", "accepted"):
        require(after["state"][field] >= before["state"][field], "counter regressed")
    return {"schema": SCHEMA, "state": "local_boot_continuity_pass",
            "before_boot_id": before["boot_id"], "after_boot_id": after["boot_id"],
            "external_connector_verified": False, "phone_delivery_verified": False,
            "backup_custody_verified": False, "storage_resume_authorized": False}


def read_receipt(path):
    with open(path, "rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES, "receipt too large")
    return json.loads(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    collect = sub.add_parser("capture")
    collect.add_argument("--release", required=True)
    collect.add_argument("--platform", required=True)
    collect.add_argument("--mount-uuid", required=True)
    review = sub.add_parser("compare")
    review.add_argument("before")
    review.add_argument("after")
    args = parser.parse_args()
    try:
        if args.mode == "capture":
            result = validate(capture(token(args.release, REV), token(args.platform, REV),
                                      token(args.mount_uuid, UUID)))
        else:
            result = compare(read_receipt(args.before), read_receipt(args.after))
        print(json.dumps(result, sort_keys=True))
    except Hold as exc:
        print("HOLD: " + str(exc), file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        # Do not echo subprocess stderr or raw provider/config inputs.
        print("HOLD: controller boot evidence failed (" + type(exc).__name__ + ")",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
