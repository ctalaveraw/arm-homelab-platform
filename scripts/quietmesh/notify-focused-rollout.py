"""Scoped site rollout for the already merged focused notification policy.

Review is read-only. Apply requires the exact review digest and explicit owner
coordination. No provider, source, state migration, canary or MCP changes.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

BASE = "687f3dde5c46f2e62b208556d74143dc05910b5c"
TARGET = "1d97c60093233eca0c02d5784f129018c249a5b6"
UUID = "03482d24-f6c3-4049-9abe-fa17889990b9"
ROOT = Path("/usr/local/libexec")
UNIT = Path("/etc/systemd/system/quietmesh-notify-send.service")
TIMER = "quietmesh-notify-send.timer"
SERVICE = "quietmesh-notify-send.service"
CHANGED = {"recovery-notify.py", "notification_policy.py", "notification_focus.py"}
MODULES = [
    "recovery-notify.py",
    "notification_core.py",
    "notification_activation.py",
    "notification_archive.py",
    "notification_provider.py",
    "notification_gotify.py",
    "notification_adapters.py",
    "notification_route_authority.py",
    "notification_route_control.py",
    "notification_route_host.py",
    "notification_route_provision.py",
    "notification_routing.py",
    "notification_portable.py",
    "notification_receipts.py",
    "notification_source.py",
    "notification_trusted_source.py",
    "notification_policy.py",
    "notification_focus.py",
    "notification_progress.py",
    "notification_progress_runtime.py",
    "notification_progress_source.py",
    "notification_progress_state.py",
    "notification_journal_audit.py",
    "notify-sample.sh",
]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=20).stdout


def git_blob(repo, ref, name):
    return run(
        "/usr/sbin/runuser",
        "-u",
        "runner",
        "--",
        "/usr/bin/git",
        "-C",
        str(repo),
        "show",
        ref + ":scripts/quietmesh/" + name,
    )


def system(*args):
    return run("/usr/bin/systemctl", *args).decode().strip()


def prop(unit, key):
    return system("show", unit, "-p", key, "--value")


def existing(path):
    meta = path.lstat()
    require(
        path.resolve() == path
        and stat.S_ISREG(meta.st_mode)
        and meta.st_uid == 0
        and meta.st_nlink == 1
        and not meta.st_mode & 0o022,
        "installed ownership or path mismatch",
    )
    return path.read_bytes(), stat.S_IMODE(meta.st_mode), meta.st_gid


def installed(name):
    return ROOT / {
        "recovery-notify.py": "quietmesh-recovery-notify.py",
        "notify-sample.sh": "quietmesh-notify-sample",
    }.get(name, name)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def notify(action):
    return json.loads(
        run(
            "/usr/sbin/runuser",
            "-u",
            "quietmesh-notify",
            "--",
            "/usr/bin/python3",
            "-IB",
            str(installed("recovery-notify.py")),
            action,
        )
    )


def idle(timer_active=True):
    require(prop(TIMER, "UnitFileState") == "enabled", "sender timer not enabled")
    require(
        prop(TIMER, "ActiveState") == ("active" if timer_active else "inactive"),
        "sender timer state",
    )
    require(
        prop(SERVICE, "ActiveState") == "inactive"
        and prop(SERVICE, "Result") == "success",
        "sender not idle and successful",
    )


def inspect(repo, timer_active=True):
    require(os.geteuid() == 0, "root required")
    require(
        run("/usr/bin/hostname", "-s").strip()
        == b"home-phy-srv-deb-gitops-controller-01",
        "host mismatch",
    )
    require(
        run(
            "/usr/bin/findmnt",
            "-kn",
            "-M",
            "/srv/storage/state",
            "-t",
            "ext4",
            "-o",
            "UUID",
        )
        .decode()
        .strip()
        == UUID,
        "state mount mismatch",
    )
    idle(timer_active)
    require(
        prop(SERVICE, "FragmentPath") == str(UNIT) and not prop(SERVICE, "DropInPaths"),
        "unexpected sender unit",
    )
    old_unit = existing(UNIT)
    old = {}
    new = {}
    for name in MODULES:
        path = installed(name)
        candidate = git_blob(repo, TARGET, name)
        if name == "notification_focus.py":
            require(
                not os.path.lexists(path),
                "focus module already exists; review actual deployment",
            )
            old[path] = None
            new[path] = (candidate, 0o644, 0)
            continue
        actual = existing(path)
        baseline = git_blob(repo, BASE, name)
        require(actual[0] == baseline, "installed baseline mismatch: " + name)
        if name in CHANGED:
            new[path] = (candidate, actual[1], actual[2])
            old[path] = actual
        else:
            require(baseline == candidate, "unexpected dependency change: " + name)
    unit = old_unit[0].decode()
    pattern = r"(?m)^ExecStart=/usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify\.py send (concise|detailed|verbose|json|debug) normal (1[5-9]|2[0-9]|30)(?: (0|10|25|50))?$"
    match = re.search(pattern, unit)
    require(
        match is not None and unit.count("\nExecStart=") == 1,
        "unexpected sender command",
    )
    require(
        " send " + match[0].split(" send ", 1)[1] + " ;" in prop(SERVICE, "ExecStart"),
        "loaded sender command differs",
    )
    old[UNIT] = old_unit
    new[UNIT] = (
        unit[: match.start()].encode()
        + match[0].replace(" normal ", " focused ").encode()
        + unit[match.end() :].encode(),
        old_unit[1],
        old_unit[2],
    )
    state = notify("diagnose-deployed")
    route = notify("route-inventory")
    events = state["explicit_events"]
    progress = state["progress_state_inventory"]
    require(
        state["policy"] == "normal"
        and state["settings_source"] == "loaded_systemd_execstart",
        "loaded policy mismatch",
    )
    require(
        events["pending"] == events["exhausted"] == 0
        and not state["status_pending"]
        and not state["status_exhausted"],
        "delivery backlog",
    )
    require(
        progress["pending_scopes"] == progress["exhausted_scopes"] == 0,
        "progress backlog",
    )
    require(
        route["state"] == "managed_pin_matched" and route["managed"] is True,
        "managed route mismatch",
    )
    require(
        state["trusted_source_activation"]["state"] == "active"
        and state["progress_dispatch_readiness"]["state"] == "active",
        "source or progress activation mismatch",
    )
    plan = {
        "baseline": BASE,
        "candidate": TARGET,
        "mount_uuid": UUID,
        "files": {
            str(path): {
                "before": sha(old[path][0]) if old[path] else None,
                "after": sha(item[0]),
            }
            for path, item in new.items()
        },
        "accepted": events["accepted"],
        "cursor": state["trusted_source_activation"]["cursor"],
        "fences": progress["terminal_fences"],
        "route": route["authority_sha256"],
        "policy": "focused",
        "provider_contacted": False,
    }
    plan["review_sha256"] = sha(json.dumps(plan, sort_keys=True).encode())
    return plan, old, new


def replace(path, item):
    if item is None:
        path.unlink()
        return
    data, mode, gid = item
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".quietmesh-focus-")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchown(handle.fileno(), 0, gid)
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def apply(repo, approval):
    plan, old, new = inspect(repo)
    require(plan["review_sha256"] == approval, "review digest mismatch")
    system("stop", TIMER)
    changed = []
    try:
        for _ in range(60):
            if prop(SERVICE, "ActiveState") == "inactive":
                break
            time.sleep(1)
        again, _, _ = inspect(repo, False)
        require(again == plan, "state changed during admission")
        for path, item in new.items():
            replace(path, item)
            changed.append(path)
        system("daemon-reload")
        for path, item in new.items():
            require(existing(path) == item, "installed parity")
        result = notify("diagnose-deployed")
        require(
            result["policy"] == "focused"
            and result["explicit_events"]["accepted"] == plan["accepted"]
            and result["trusted_source_activation"]["cursor"] == plan["cursor"]
            and result["progress_state_inventory"]["terminal_fences"] == plan["fences"]
            and notify("route-inventory")["authority_sha256"] == plan["route"],
            "post-install continuity",
        )
    except BaseException:
        for path in reversed(changed):
            replace(path, old[path])
        system("daemon-reload")
        system("start", TIMER)
        raise
    system("start", TIMER)
    print(
        json.dumps(
            {
                "state": "focused_installed_timer_resumed",
                "review_sha256": approval,
                "delivery_attempted": False,
                "natural_timer_acceptance_required": True,
            },
            sort_keys=True,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("/srv/platform"))
    parser.add_argument("--apply-reviewed")
    args = parser.parse_args()
    try:
        if args.apply_reviewed:
            apply(args.repo, args.apply_reviewed)
        else:
            print(json.dumps(inspect(args.repo)[0], indent=2, sort_keys=True))
    except ValueError as exc:
        # All ValueError messages from this helper are bounded invariant labels.
        # JSON decoder failures may contain internal values; omit those.
        if type(exc) is ValueError:
            raise SystemExit("HOLD focused rollout: " + str(exc)) from None
        raise SystemExit("HOLD focused rollout: invalid response") from None
    except (OSError, subprocess.SubprocessError, KeyError):
        raise SystemExit(
            "HOLD focused rollout: unavailable dependency; inspect timer state"
        ) from None


if __name__ == "__main__":
    main()
