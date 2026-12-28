"""Plan an exact PBS custody cycle; execute only on explicit reviewed approval.

Requires notification_pbs_custody (ARM PR122) for the local rehearsal.
Never selects a datastore, changes protection, or automatically retries a write.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

# Explicit sibling imports also work with python -I on reviewed source.
sys.path.insert(0, str(Path(__file__).resolve().parent))

SCHEMA = "quietmesh.notification.pbs-cycle.v1"
CLIENT = "/usr/bin/proxmox-backup-client"
HEX = re.compile(r"[a-f0-9]{64}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+(?:![A-Za-z0-9_.-]+)?@[A-Za-z0-9.-]+(?::[0-9]{1,5})?:[A-Za-z0-9_.-]+")
MAX_PLAN_AGE = 600


def require(condition):
    if not condition:
        raise ValueError("notification PBS cycle held")


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def sha(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def private(path, directory=False):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    info = path.lstat()
    require(info.st_uid == os.geteuid() and not path.is_symlink())
    if directory:
        require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700)
    else:
        require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) in (0o400, 0o600)
                and info.st_nlink == 1 and info.st_size > 0)


def rehearsal(package, receipt, identity):
    # Lazy dependency: standalone review PR can be merged separately; live use requires PR122.
    import notification_pbs_custody as custody

    result = custody.verify(package, receipt, identity)
    require(result["state"] == "pbs_package_rehearsed" and result["receipt_sha256"] == receipt)
    return result


def build(package, receipt, identity, repository, namespace, backup_id, keyfile, rate_mib, runs, stamp):
    require(HEX.fullmatch(receipt) and REPOSITORY.fullmatch(repository)
            and repository.rsplit(":", 1)[-1].lower() != "vault-01"
            and namespace and all(IDENTIFIER.fullmatch(x) and x not in (".", "..") for x in namespace.split("/"))
            and len(namespace.split("/")) <= 7
            and IDENTIFIER.fullmatch(backup_id) and backup_id not in (".", "..")
            and type(rate_mib) is int and 1 <= rate_mib <= 16
            and type(stamp) is int and 0 < stamp < 2**32)
    for path in (package, runs):
        private(path, directory=True)
    for path in (identity, keyfile):
        private(path)
    require(not any(package == path or package in path.parents for path in (runs, keyfile, identity))
            and keyfile != identity)
    with keyfile.open("rb") as stream:
        key_bytes = stream.read(65537)
    require(0 < len(key_bytes) <= 65536)
    result = rehearsal(package, receipt, identity)
    return {"schema": SCHEMA, "package": str(package), "receipt_sha256": receipt,
            "authority_sha256": result["authority_sha256"], "manifest_sha256": result["manifest_sha256"],
            "repository": repository, "namespace": namespace, "backup_id": backup_id,
            "keyfile": str(keyfile), "keyfile_sha256": hashlib.sha256(key_bytes).hexdigest(),
            "rate_mib": rate_mib, "runs": str(runs), "backup_time": stamp}


def commands(plan, run):
    stamp = datetime.datetime.fromtimestamp(plan["backup_time"], datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    snapshot = "host/" + plan["backup_id"] + "/" + stamp
    common = ["--repository", plan["repository"], "--ns", plan["namespace"],
              "--keyfile", plan["keyfile"], "--crypt-mode", "encrypt",
              "--rate", str(plan["rate_mib"] * 1024**2)]
    return snapshot, [
        [CLIENT, "backup", "notification.pxar:" + plan["package"], "--backup-type", "host",
         "--backup-id", plan["backup_id"], "--backup-time", str(plan["backup_time"]), *common],
        [CLIENT, "restore", snapshot, "notification.pxar", str(run / "restored"), *common],
    ]


def record(run, value):
    path = run / "state.json"
    temporary = run / ".next-state"
    with temporary.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(encoded(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    fd = os.open(run, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run_client(argv):
    """No shell, secrets via approved existing PBS auth; no logs or auto retry."""
    path = Path(CLIENT)
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0 and not info.st_mode & 0o022 and os.access(path, os.X_OK))
    subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=1800)


def execute(plan, approval_sha, identity, clock=time.time, runner=run_client):
    require(HEX.fullmatch(approval_sha) and sha(plan) == approval_sha
            and 0 <= int(clock()) - plan["backup_time"] <= MAX_PLAN_AGE)
    expected = build(Path(plan["package"]), plan["receipt_sha256"], identity,
                     plan["repository"], plan["namespace"], plan["backup_id"], Path(plan["keyfile"]),
                     plan["rate_mib"], Path(plan["runs"]), plan["backup_time"])
    require(plan == expected and 0 <= int(clock()) - plan["backup_time"] <= MAX_PLAN_AGE)
    # The exclusive run marker precedes any network action and prevents silent retry.
    run = Path(plan["runs"]) / ("cycle-" + plan["receipt_sha256"])
    run.mkdir(mode=0o700)
    fd = os.open(run.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    snapshot, argv = commands(plan, run)
    state = {"plan_sha256": approval_sha, "snapshot": snapshot,
             "receipt_sha256": plan["receipt_sha256"], "production_restore_authorized": False}
    record(run, {**state, "state": "backup_attempt_started"})
    runner(argv[0])
    record(run, {**state, "state": "backup_reported_success_restore_pending"})
    runner(argv[1])
    record(run, {**state, "state": "restore_reported_success_rehearsal_pending"})
    result = rehearsal(run / "restored", plan["receipt_sha256"], identity)
    require(result["manifest_sha256"] == plan["manifest_sha256"]
            and result["authority_sha256"] == plan["authority_sha256"])
    final = {**state, "state": "pbs_cycle_readback_rehearsed", "server_protection_verified": False}
    record(run, final)
    return final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cmd = sub.add_parser("plan")
    cmd.add_argument("package", type=Path)
    cmd.add_argument("receipt_sha256")
    cmd.add_argument("identity", type=Path)
    cmd.add_argument("repository")
    cmd.add_argument("namespace")
    cmd.add_argument("backup_id")
    cmd.add_argument("keyfile", type=Path)
    cmd.add_argument("rate_mib", type=int)
    cmd.add_argument("run_directory", type=Path)
    cmd = sub.add_parser("execute")
    cmd.add_argument("plan", type=Path)
    cmd.add_argument("approval_sha256")
    cmd.add_argument("identity", type=Path)
    cmd.add_argument("--storage-owner-approved", action="store_true", required=True)
    args = parser.parse_args()
    try:
        if args.action == "plan":
            plan = build(args.package, args.receipt_sha256, args.identity, args.repository,
                         args.namespace, args.backup_id, args.keyfile, args.rate_mib,
                         args.run_directory, int(time.time()))
            # stdout is the private plan ONLY; caller retains its SHA256 separately.
            print(encoded(plan).decode(), end="")
        else:
            private(args.plan)
            with args.plan.open("rb") as stream:
                raw = stream.read(16385)
            plan = json.loads(raw)
            require(len(raw) <= 16384 and raw == encoded(plan))
            print(json.dumps(execute(plan, args.approval_sha256, args.identity), sort_keys=True))
    except Exception:  # noqa: BLE001 - do not print repository auth or other private inputs.
        parser.exit(1, "HOLD: PBS cycle unavailable or outcome uncertain; inspect run marker/snapshot before retry\n")


if __name__ == "__main__":
    main()
