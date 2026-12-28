"""Root-only, paused, explicit grant/pin publisher; never sends or runs recovery."""
import argparse
import fcntl
import grp
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notification_activation as activation
import notification_adapters as adapters
import notification_route_control as control
import notification_route_host as host
import notification_routing as routing

ROOT = Path("/etc/quietmesh-notify")
CREDENTIALS = Path("/srv/storage/state/services/quietmesh-notify/credentials")
PROGRAM = "/usr/local/libexec/quietmesh-recovery-notify.py"
SLOTS = ("token", "route-token")


def command(args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=15).stdout.strip()


def paused():
    control.require(os.geteuid() == 0 and os.uname().nodename.split(".")[0] ==
                    "home-phy-srv-deb-gitops-controller-01")
    control.require(command(["/usr/bin/findmnt", "-kn", "-M", "/srv/storage/state", "-t", "ext4", "-o", "LABEL"])
                    == "storage_sdcard")
    for unit, states in (("quietmesh-notify-send.timer", ("inactive",)),
                         ("quietmesh-notify-send.service", ("inactive", "failed")),
                         ("quietmesh-notify-canary.service", ("inactive", "failed"))):
        control.require(command(["/usr/bin/systemctl", "show", unit, "--property=ActiveState", "--value"]) in states)


def inspect():
    """Ask the existing sender identity to validate and inspect its exact lock/state."""
    return json.loads(command(["/usr/sbin/runuser", "-u", "quietmesh-notify", "--", "/usr/bin/python3",
                               "-IB", PROGRAM, "route-authority-receipt"]))


def grant_document(old, observed, value, current, slots):
    control.require(isinstance(value, dict) and set(value) == {"target", "review", "slot"})
    target = routing.validate_config(value["target"])
    review = value["review"]
    control.require(set(review) == {"plan", "request", "activation_authorized", "delivery_attempted"}
                    and review["activation_authorized"] is False and review["delivery_attempted"] is False)
    plan, request = review["plan"], review["request"]
    stamp = plan["captured_at"]
    control.require(type(stamp) is int and 0 <= current - stamp < routing.MAX_REVIEW_AGE
                    and routing.is_digest(plan["plan_sha256"])
                    and request["approval_sha256"] == plan["plan_sha256"]
                    and plan["target"] == routing.route_identity(target)
                    and routing.digest({k: v for k, v in plan.items() if k != "plan_sha256"}) == plan["plan_sha256"])
    control.require(not observed["publication_review_required"])
    head = observed.get("authority_sha256")
    if old is None:
        control.require(observed["state"] == "not_initialized" and head is None
                        and request == {"intent": "initialize", "route": plan["target"],
                                        "approval_sha256": plan["plan_sha256"]}
                        and target["provider"] == "gotify" and target["generation"] == 1
                        and value["slot"] == "token"
                        and routing.gotify_origin(slots("origin").decode("ascii").strip())
                        == target["destination"]["url"])
        old = {"schema": control.SCHEMA, "authority_sha256": None, "credentials": [], "grant": None}
    else:
        control.require(old["authority_sha256"] == head)
        if head is None:
            control.require(observed["state"] == "not_initialized" and request["intent"] == "initialize"
                            and target["provider"] == "gotify" and target["generation"] == 1
                            and value["slot"] == "token"
                            and routing.gotify_origin(slots("origin").decode("ascii").strip())
                            == target["destination"]["url"])
        else:
            control.require(observed["state"] == "initialized" and request.get("authority_sha256") == head
                            and request.get("target") == plan["target"]
                            and request.get("plan_sha256") == plan["plan_sha256"])
    bindings = list(old["credentials"])
    credential = target["credential"]
    slot = value["slot"]
    if credential is None:
        control.require(slot is None)
    else:
        control.require(slot in SLOTS)
        raw = slots(slot)
        token = raw.decode("ascii").removesuffix("\n")
        control.require(1 <= len(token) <= 1024 and all(33 <= ord(char) <= 126 for char in token))
        entry = {**credential, "slot": slot, "sha256": hashlib.sha256(raw).hexdigest()}
        # A revision identity cannot be silently rebound to another secret/slot.
        for existing in bindings:
            if (existing["ref"], existing["revision"]) == (entry["ref"], entry["revision"]):
                control.require(existing == entry)
        bindings = [item for item in bindings if item["slot"] != slot] + [entry]
    return control.validate({**old, "credentials": bindings,
                             "grant": {"request": request, "not_before": current,
                                       "expires": min(current + 300, stamp + 300)}})


def promote_document(old, observed, expected):
    control.require(old is not None and old["grant"] is not None and routing.is_digest(expected)
                    and observed["state"] == "initialized" and not observed["publication_review_required"]
                    and observed["authority_sha256"] == expected and old["authority_sha256"] != expected)
    request = old["grant"]["request"]
    control.require(observed["route"] == request.get("route", request.get("target"))
                    and observed["last_approval_sha256"] == request["approval_sha256"]
                    and observed["last_plan_sha256"] == request.get("plan_sha256"))
    return control.validate({**old, "authority_sha256": expected, "grant": None})


def publish(fd, document, gid):
    """Root controlled location, atomic replace and fsync; no secret file copied."""
    with tempfile.NamedTemporaryFile(dir=ROOT, prefix=".route-control-", delete=False) as handle:
        try:
            os.fchmod(handle.fileno(), 0o640)
            os.fchown(handle.fileno(), 0, gid)
            handle.write(adapters.encode(document) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(handle.name, host.CONTROL, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            if os.path.exists(handle.name):
                os.unlink(handle.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("grant", "promote"))
    parser.add_argument("expected", nargs="?")
    args = parser.parse_args()
    try:
        paused()
        with activation.directory(ROOT) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = ROOT / host.CONTROL
            old = control.read_control(path) if host.present(path) else None
            observed = inspect()
            if args.action == "grant":
                control.require(args.expected is None)
                raw = sys.stdin.buffer.read(65537)
                control.require(0 < len(raw) <= 65536)
                document = grant_document(old, observed, json.loads(raw, object_pairs_hook=adapters.unique),
                                          int(time.time()), lambda slot: host.read_slot(CREDENTIALS, slot, uid=0))
            else:
                document = promote_document(old, observed, args.expected)
            paused()
            control.require(inspect() == observed)
            publish(fd, document, grp.getgrnam("quietmesh-notify").gr_gid)
            control.require(control.read_control(path) == document)
        print(json.dumps({"state": "grant_published" if args.action == "grant" else "pin_promoted",
                          "authority_sha256": document["authority_sha256"], "delivery_attempted": False}))
    except Exception:  # noqa: BLE001 - never print file, secret, URL or grant contents
        parser.exit(1, "HOLD: route control publication unavailable or outcome unknown; inspect before retry\n")


if __name__ == "__main__":
    main()
