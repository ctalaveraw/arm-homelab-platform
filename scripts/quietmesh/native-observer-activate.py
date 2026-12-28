"""Owner-only PVE collector activation from a verified /srv stage; retain rollback."""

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


def state():
    need(
        system("is-active", TIMER) == "active"
        and system("is-enabled", TIMER) == "enabled",
        "timer is not active/enabled",
    )
    result = system("show", SERVICE, "--property=ExecStart", "--value")
    need(
        re.search(
            r"argv\[\]=/usr/bin/python3 -I /usr/local/libexec/quietmesh-observe\.py pve(?: --lvm)?\s*;",
            result,
        ),
        "unexpected collector command",
    )
    return result


def parity(before, after, hostname, now):
    old, new = json.loads(before), json.loads(after)
    need(
        old["target"] == new["target"] == "pve"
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
        {"kernel_storage_events", "hba_links"} <= new["sections"].keys(),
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
    need(
        args.transaction_inode == 1608456,
        "transaction lock must retain independently pinned inode",
    )
    block = os.stat("/dev/disk/by-uuid/" + args.root_uuid)
    dev = block.st_rdev
    with ExitStack() as stack:
        for path, inode in zip(
            LOCKS, (args.transaction_inode, args.inventory_inode), strict=True
        ):
            stack.enter_context(locked(path, dev, inode))
        # No creation or replacement of storage locks. The observer's old rollout
        # lock is also required; if missing, owner must reconcile before proceeding.
        upgrade = "/run/lock/quietmesh-observer-upgrade.lock"
        lock_info = os.lstat(upgrade)
        stack.enter_context(locked(upgrade, lock_info.st_dev, lock_info.st_ino))
        receipt = stage.verify(
            ROOT,
            args.manifest_sha256,
            args.root_uuid,
            args.expected_host,
            "pve01",
            args.revision,
        )
        root = stack.enter_context(stage.directory(ROOT))
        stage.admit(root, ROOT, args.root_uuid)
        with stage.directory(receipt_path(args.revision)) as src:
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
        old_exec = state()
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
        backup = stack.enter_context(stage.directory(ROOT + "/" + leaf))
        need(stage.mount_id(backup) == stage.mount_id(root), "rollback mount")
        stage.write_file(backup, "collector.py", original)
        stage.write_file(backup, "snapshot.json", read(SNAPSHOT))
        stage.write_file(backup, "execstart.txt", old_exec.encode())
        os.fsync(backup)
        os.fsync(root)
        print("Rollback retained at " + ROOT + "/" + leaf, file=sys.stderr, flush=True)
        changed = False
        try:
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
            stage.admit(root, ROOT, args.root_uuid)
            need(sha(read(COLLECTOR)) == args.prior_sha256, "collector changed")
            if original != candidate:
                changed = True
                replace(candidate, mode)
            system("start", SERVICE)
            parity(before, read(SNAPSHOT), args.expected_host, datetime.now(UTC))
            system("start", TIMER)
            need(state() == old_exec, "unit policy drift")
            need(sha(read(COLLECTOR)) == sha(candidate), "installed collector digest")
            result = {
                **receipt,
                "state": "collector_activated",
                "activated": True,
                "rollback": ROOT + "/" + leaf,
                "installed_sha256": sha(candidate),
                "release_authorized": False,
            }
            stage.admit(root, ROOT, args.root_uuid)
            stage.write_file(
                backup,
                "ACCEPTED.json",
                (json.dumps(result, sort_keys=True) + "\n").encode(),
            )
            os.fsync(backup)
            return result
        except BaseException:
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
                    )
                system("start", TIMER)
                need(state() == old_exec, "rollback unit state")
            except BaseException as exc:
                raise RuntimeError(
                    "CRITICAL rollback not verified; retained backup requires operator recovery"
                ) from exc
            raise


def receipt_path(revision):
    return ROOT + "/quietmesh-release-" + revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-host", required=True)
    parser.add_argument("--root-uuid", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--prior-sha256", required=True)
    parser.add_argument("--transaction-inode", type=int, required=True)
    parser.add_argument("--inventory-inode", type=int, required=True)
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
