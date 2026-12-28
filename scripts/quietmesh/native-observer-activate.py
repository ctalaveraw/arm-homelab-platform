"""Owner-only PVE/PBS collector activation from a verified /srv stage; retain rollback."""

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

STAGE = Path(__file__).with_name("native-release-stage.py")
spec = importlib.util.spec_from_file_location("native_release_stage", STAGE)
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
COLLECTOR = Path("/usr/local/libexec/quietmesh-observe.py")
SNAPSHOT = Path("/run/quietmesh-observer/snapshot.json")
SERVICE = "quietmesh-observer.service"
TIMER = "quietmesh-observer.timer"
ROOT = "/srv/recovery/pve01/engineering"
LOCKS = (
    "/root/storage-evidence/pve01/native-ingestion/NATIVE05/transaction.lock",
    "/srv/recovery/pve01/evidence/host-inventory/inventory.lock",
)
need = stage.need


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def locked(path, expected_dev, expected_inode):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        need(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_nlink == 1
            and not info.st_mode & 0o022,
            "storage lock custody",
        )
        need(
            (info.st_dev, info.st_ino) == (expected_dev, expected_inode),
            "storage lock identity",
        )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(
            (os.lstat(path).st_dev, os.lstat(path).st_ino)
            == (expected_dev, expected_inode),
            "storage lock path changed",
        )
        yield
    finally:
        os.close(fd)


def read(path):
    with stage.directory(str(path.parent)) as fd:
        return stage.read_file(fd, path.name)


def system(*args):
    return subprocess.run(
        ["/usr/bin/systemctl", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=150,
    ).stdout.strip()


def state(role="pve", *, include_raw=False):
    need(
        system("is-active", TIMER) == "active"
        and system("is-enabled", TIMER) == "enabled",
        "timer is not active/enabled",
    )
    result = system("show", SERVICE, "--property=ExecStart", "--value")
    policy = execstart_policy(result, role)
    return (policy, result) if include_raw else policy


def execstart_policy(record, role):
    """Compare the exact static command, not systemd's last-execution metadata."""
    need(role in ("pve", "pbs"), "invalid collector role")
    match = re.fullmatch(
        r"\{\s*path=/usr/bin/python3\s*;\s*"
        rf"argv\[\]=(?P<argv>/usr/bin/python3 -I /usr/local/libexec/quietmesh-observe\.py {role}(?: --lvm)?)\s*;\s*"
        r"ignore_errors=no\s*;\s*"
        r"start_time=\[[^\]\r\n]*\]\s*;\s*"
        r"stop_time=\[[^\]\r\n]*\]\s*;\s*"
        r"pid=[0-9]+\s*;\s*code=[^;{}\r\n]*;\s*status=[^;{}\r\n]*\s*\}",
        record,
    )
    need(match is not None, "unexpected collector command")
    return match.group("argv")


def failure_label(exc):
    # Do not print subprocess command arguments, output, or private paths.
    if isinstance(exc, subprocess.CalledProcessError):
        return f"CalledProcessError(exit={exc.returncode})"
    if isinstance(exc, OSError):
        return f"{type(exc).__name__}(errno={exc.errno})"
    if type(exc) is ValueError and str(exc) in {
        "observer did not become inactive",
        "collector changed",
        "snapshot identity",
        "snapshot version",
        "fresh post-activation snapshot",
        "previous section regression",
        "required sections",
        "unit policy drift",
        "installed collector digest",
        "rollback digest",
        "rollback unit state",
        "timer is not active/enabled",
        "unexpected collector command",
    }:
        return f"ValueError({exc})"
    return type(exc).__name__


def parity(before, after, hostname, now, role="pve"):
    old, new = json.loads(before), json.loads(after)
    need(
        old["target"] == new["target"] == role
        and old["hostname"] == new["hostname"] == hostname,
        "snapshot identity",
    )
    need(old["version"] == new["version"] == 1, "snapshot version")
    observed = datetime.fromisoformat(new["observed_at"])
    need(
        -5 <= (now - observed).total_seconds() <= 120
        and observed > datetime.fromisoformat(old["observed_at"]),
        "fresh post-activation snapshot",
    )
    need(
        all(
            not value["ok"] or new["sections"].get(name, {}).get("ok") is True
            for name, value in old["sections"].items()
        ),
        "previous section regression",
    )
    need(
        all(
            new["sections"].get(name, {}).get("ok") is True
            for name in (
                {"kernel_storage_events", "hba_links"}
                if role == "pve"
                else {
                    "pbs_datastores",
                    "pbs_snapshot_inventory",
                    "pbs_api_inventory",
                    "pbs_tasks",
                }
            )
        ),
        "required sections",
    )


def replace(data, mode):
    with stage.directory(str(COLLECTOR.parent)) as fd:
        handle, name = tempfile.mkstemp(
            prefix=".quietmesh-observe-", dir=COLLECTOR.parent
        )
        try:
            with os.fdopen(handle, "wb") as f:
                f.write(data)
                os.fchmod(f.fileno(), mode)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, COLLECTOR)
            os.fsync(fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def activate(args):
    need(
        os.geteuid() == 0 and os.uname().nodename == args.expected_host, "host identity"
    )
    need(
        args.owner_maintenance_confirmed,
        "separate storage-owner maintenance clearance required",
    )
    role = getattr(args, "role", "pve")
    root_path = ROOT if role == "pve" else "/srv/recovery/pbs01/engineering"
    block = os.stat("/dev/disk/by-uuid/" + args.root_uuid)
    dev = block.st_rdev
    with ExitStack() as stack:
        if role == "pve":
            need(
                args.transaction_inode == 1608456 and args.inventory_inode,
                "independently pinned PVE locks required",
            )
            need(not getattr(args, "pbs_lock", None), "PBS lock on PVE")
            for path, inode in zip(
                LOCKS, (args.transaction_inode, args.inventory_inode), strict=True
            ):
                stack.enter_context(locked(path, dev, inode))
        else:
            need(
                not args.transaction_inode and not args.inventory_inode,
                "PVE locks on PBS",
            )
            need(
                args.pbs_lock
                and args.pbs_lock_inode
                and args.pbs_lock_device
                and args.pbs_all_producers_cooperate,
                "existing shared PBS maintenance lock and producer contract required",
            )
            need(
                re.fullmatch(
                    r"/srv/recovery/pbs01/control/[A-Za-z0-9_.-]+[.]lock", args.pbs_lock
                ),
                "PBS maintenance lock scope",
            )
            with stage.directory(str(Path(args.pbs_lock).parent)):
                stack.enter_context(
                    locked(args.pbs_lock, args.pbs_lock_device, args.pbs_lock_inode)
                )
            pbs_quiescence()
        # No creation or replacement of storage locks. The observer's old rollout
        # lock is also required; if missing, owner must reconcile before proceeding.
        upgrade = "/run/lock/quietmesh-observer-upgrade.lock"
        lock_info = os.lstat(upgrade)
        stack.enter_context(locked(upgrade, lock_info.st_dev, lock_info.st_ino))
        receipt = stage.verify(
            root_path,
            args.manifest_sha256,
            args.root_uuid,
            args.expected_host,
            role + "01",
            args.revision,
        )
        root = stack.enter_context(stage.directory(root_path))
        stage.admit(root, root_path, args.root_uuid)
        with stage.directory(receipt_path(args.revision, root_path)) as src:
            stage.verify_contents(src, args.manifest_sha256, args.revision)
            candidate = stage.read_file(src, "host_observe.py")
            manifest = stage.manifest(
                stage.read_file(src, "manifest.json"), args.manifest_sha256
            )
            need(
                sha(candidate) == manifest["files"]["host_observe.py"],
                "candidate digest",
            )
        compile(candidate, "host_observe.py", "exec")
        original = read(COLLECTOR)
        need(sha(original) == args.prior_sha256, "installed collector drift")
        mode = stat.S_IMODE(COLLECTOR.lstat().st_mode)
        need(mode == 0o755, "installed collector mode")
        old_exec, old_exec_raw = state(role, include_raw=True)
        if args.review_only:
            return {
                **receipt,
                "installed_sha256": sha(original),
                "candidate_sha256": sha(candidate),
                "state": "locked_preflight_pass",
                "activation_authorized": False,
            }
        # Preserve exact original before stopping any timer; no /root writes.
        leaf = "observer-rollback-" + args.revision + "-" + os.urandom(8).hex()
        os.mkdir(leaf, 0o700, dir_fd=root)
        backup = stack.enter_context(stage.directory(root_path + "/" + leaf))
        need(stage.mount_id(backup) == stage.mount_id(root), "rollback mount")
        stage.write_file(backup, "collector.py", original)
        stage.write_file(backup, "snapshot.json", read(SNAPSHOT))
        stage.write_file(backup, "execstart.txt", old_exec_raw.encode())
        os.fsync(backup)
        os.fsync(root)
        print(
            "Rollback retained at " + root_path + "/" + leaf,
            file=sys.stderr,
            flush=True,
        )
        changed = False
        try:
            if role == "pbs":
                pbs_quiescence()
            system("stop", TIMER)
            # Never stop an in-flight collector; wait for its natural exit.
            for _ in range(120):
                if (
                    system("show", SERVICE, "--property=ActiveState", "--value")
                    == "inactive"
                ):
                    break
                time.sleep(1)
            else:
                raise ValueError("observer did not become inactive")
            before = read(SNAPSHOT)
            stage.admit(root, root_path, args.root_uuid)
            need(sha(read(COLLECTOR)) == args.prior_sha256, "collector changed")
            if original != candidate:
                changed = True
                replace(candidate, mode)
            system("start", SERVICE)
            parity(before, read(SNAPSHOT), args.expected_host, datetime.now(UTC), role)
            if role == "pbs":
                pbs_quiescence()
            system("start", TIMER)
            need(state(role) == old_exec, "unit policy drift")
            need(sha(read(COLLECTOR)) == sha(candidate), "installed collector digest")
            result = {
                **receipt,
                "state": "collector_activated",
                "activated": True,
                "rollback": root_path + "/" + leaf,
                "installed_sha256": sha(candidate),
                "release_authorized": False,
            }
            stage.admit(root, root_path, args.root_uuid)
            stage.write_file(
                backup,
                "ACCEPTED.json",
                (json.dumps(result, sort_keys=True) + "\n").encode(),
            )
            os.fsync(backup)
            return result
        except BaseException as activation_exc:
            # A failed rollback is a critical HOLD, never a successful receipt.
            try:
                if changed:
                    replace(original, mode)
                    need(sha(read(COLLECTOR)) == args.prior_sha256, "rollback digest")
                    system("start", SERVICE)
                    parity(
                        stage.read_file(backup, "snapshot.json"),
                        read(SNAPSHOT),
                        args.expected_host,
                        datetime.now(UTC),
                        role,
                    )
                system("start", TIMER)
                need(state(role) == old_exec, "rollback unit state")
            except BaseException as exc:
                raise RuntimeError(
                    "CRITICAL rollback not verified; retained backup requires operator recovery; "
                    f"activation={failure_label(activation_exc)}; "
                    f"rollback={failure_label(exc)}"
                ) from exc
            raise


def receipt_path(revision, root=ROOT):
    return root + "/quietmesh-release-" + revision


def pbs_quiescence():
    """Independent guard and bounded read-only PBS checks, never a lock substitute."""
    guard = Path("/usr/local/sbin/pbs-vault01-mount-guard")
    info = guard.lstat()
    need(
        stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
        "PBS mount guard custody",
    )
    subprocess.run([str(guard)], check=True, capture_output=True, timeout=15)

    def query(*args):
        raw = subprocess.check_output(
            ["/usr/sbin/proxmox-backup-manager", *args, "--output-format", "json"],
            timeout=15,
        )
        need(len(raw) <= 512 * 1024, "PBS query limit")
        return json.loads(raw)

    config = query("datastore", "show", "vault-01")
    need(
        config.get("name", "vault-01") == "vault-01"
        and config.get("path") == "/srv/backup/pbs/consolidation/store"
        and config.get("maintenance-mode") == "read-only",
        "vault read-only custody",
    )
    tasks = query("task", "list", "--limit", "1000")
    need(tasks == [], "PBS tasks present or unknown")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-host", required=True)
    parser.add_argument("--root-uuid", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--prior-sha256", required=True)
    parser.add_argument("--role", choices=("pve", "pbs"), default="pve")
    parser.add_argument("--transaction-inode", type=int)
    parser.add_argument("--inventory-inode", type=int)
    parser.add_argument("--pbs-lock")
    parser.add_argument("--pbs-lock-inode", type=int)
    parser.add_argument("--pbs-lock-device", type=int)
    parser.add_argument("--pbs-all-producers-cooperate", action="store_true")
    parser.add_argument(
        "--owner-maintenance-confirmed", action="store_true", required=True
    )
    parser.add_argument("--review-only", action="store_true")
    args = parser.parse_args()
    try:
        need(
            stage.SHA.fullmatch(args.revision)
            and stage.HEX.fullmatch(args.prior_sha256)
            and stage.HEX.fullmatch(args.manifest_sha256),
            "digest shape",
        )
        need(re.fullmatch(r"[a-f0-9-]{36}", args.root_uuid), "UUID shape")
        print(json.dumps(activate(args), sort_keys=True))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
        RuntimeError,
    ) as exc:
        sys.exit(
            "HOLD native activation not accepted: " + str(exc)
            if isinstance(exc, (ValueError, RuntimeError))
            else "HOLD native activation not accepted; inspect retained rollback"
        )


if __name__ == "__main__":
    main()
