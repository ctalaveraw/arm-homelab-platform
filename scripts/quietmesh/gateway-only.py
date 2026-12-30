"""Select only the sealed gateway release through an exact systemd drop-in."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

SERVICE = "quietmesh-mcp.service"
UNIT = Path("/etc/systemd/system") / SERVICE
HELPER = Path("/usr/local/sbin/quietmesh-runtime")
BASE = Path("/srv/apps/quietmesh-mcp/releases")
ACTIVE = Path("/run/quietmesh-mcp/release")
MOUNT = "srv-storage-state.mount"
STATE = "/srv/storage/state"
MOUNT_FRAGMENT = Path("/run/systemd/generator") / MOUNT
DROP_DIR = UNIT.parent / (SERVICE + ".d")
DROP = DROP_DIR / "90-quietmesh-release.conf"
PIN = re.compile(r"[a-f0-9]{64}")
REV = re.compile(r"[a-f0-9]{40}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe_file(path):
    info = path.lstat()
    require(
        path.resolve(strict=True) == path
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and info.st_nlink == 1
        and not info.st_mode & 0o022,
        "unsafe file: " + str(path),
    )
    return path.read_bytes()


def safe_dir(path):
    info = path.lstat()
    require(
        path.resolve(strict=True) == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and not info.st_mode & 0o022,
        "unsafe directory: " + str(path),
    )


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def override(unit, previous, candidate):
    require(REV.fullmatch(previous) and REV.fullmatch(candidate), "invalid revision")
    require(previous != candidate, "candidate equals baseline")
    lines = unit.decode("utf-8").splitlines()
    expected = "Environment=QUIETMESH_RELEASE=" + str(BASE / previous)
    require(
        [line for line in lines if "QUIETMESH_RELEASE" in line] == [expected],
        "unexpected base release binding",
    )
    return (
        "[Service]\nEnvironment=QUIETMESH_RELEASE=" + str(BASE / candidate) + "\n"
    ).encode()


def command(*args):
    return subprocess.check_output(args, text=True, timeout=150).strip()


def show(property_name):
    return command("systemctl", "show", SERVICE, "--value", "-p", property_name)


def selected(revision):
    return (
        show("ActiveState") == "active"
        and ACTIVE.read_text().strip() == str(BASE / revision)
    )


def install_drop(raw):
    if not DROP_DIR.exists():
        DROP_DIR.mkdir(mode=0o755)
    safe_dir(DROP_DIR)
    require(not any(DROP_DIR.iterdir()), "unexpected drop-in inventory")
    with tempfile.NamedTemporaryFile(dir=DROP_DIR, prefix=".release-", delete=False) as f:
        tmp = Path(f.name)
        try:
            os.fchmod(f.fileno(), 0o644)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            os.link(tmp, DROP)
        finally:
            tmp.unlink(missing_ok=True)
    fsync_directory()


def fsync_directory():
    fd = os.open(DROP_DIR, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def remove_drop(raw):
    safe_dir(DROP_DIR)
    require(safe_file(DROP) == raw, "drop-in drift; operator recovery required")
    DROP.unlink()
    fsync_directory()


def admit(args):
    require(
        os.geteuid() == 0
        and os.uname().nodename.split(".", 1)[0] == "home-phy-srv-deb-gitops-controller-01"
        and os.uname().machine == "aarch64",
        "expected root on ARM controller",
    )
    for pin in (args.unit_sha256, args.runtime_sha256, args.archive_sha256):
        require(PIN.fullmatch(pin), "invalid digest")
    unit = safe_file(UNIT)
    require(sha(unit) == args.unit_sha256, "base unit digest drift")
    require(sha(safe_file(HELPER)) == args.runtime_sha256, "installed runtime drift")
    raw = override(unit, args.previous, args.candidate)
    for revision in (args.previous, args.candidate):
        safe_dir(BASE / revision)
    receipt = BASE / args.candidate / ".quietmesh-build-receipt"
    require(
        safe_file(receipt)
        == (args.candidate + "\n" + args.archive_sha256 + "\n").encode(),
        "sealed candidate receipt mismatch",
    )
    require(show("FragmentPath") == str(UNIT), "unexpected unit origin")
    paths = show("DropInPaths")
    require(paths in ("", str(DROP)), "foreign systemd drop-in")
    if args.mode != "rollback":
        require(show("NeedDaemonReload") == "no", "systemd reload pending")
    if DROP_DIR.exists() or DROP_DIR.is_symlink():
        safe_dir(DROP_DIR)
        require(
            set(DROP_DIR.iterdir()) in (set(), {DROP}),
            "foreign drop-in inventory",
        )
    if DROP.exists() or DROP.is_symlink():
        require(safe_file(DROP) == raw, "existing override drift")
        return raw, True
    require(not paths, "loaded override missing from disk")
    return raw, False


def preflight():
    """Check both live backing/dependency and offline unit admission before writes."""
    require(
        command("findmnt", "-kn", "-M", STATE, "-t", "ext4", "-o", "LABEL")
        == "storage_sdcard",
        "expected SD backing",
    )
    for prop, expected in (("LoadState", "loaded"), ("ActiveState", "active")):
        require(
            command("systemctl", "show", MOUNT, "--value", "-p", prop) == expected,
            "live state mount " + prop + " mismatch",
        )
    require(
        command("systemctl", "show", MOUNT, "--value", "-p", "FragmentPath")
        == str(MOUNT_FRAGMENT),
        "unexpected live state mount fragment",
    )
    require(
        command("systemctl", "show", MOUNT, "--value", "-p", "SourcePath")
        == "/etc/fstab",
        "unexpected live state mount source",
    )
    safe_file(MOUNT_FRAGMENT)
    # The offline verifier does not necessarily load live generated units.
    # Supply the real admitted fragment, not a synthetic mount or relaxed unit.
    command("systemd-analyze", "verify", str(UNIT), str(MOUNT_FRAGMENT))


def restart(revision):
    command("systemctl", "daemon-reload")
    command("systemctl", "restart", SERVICE)
    require(selected(revision), "gateway local postcondition failed")


@contextmanager
def promotion_lock():
    fd = os.open(
        "/run/lock/quietmesh-gateway-promotion.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
        0o600,
    )
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "unexpected gateway promotion lock",
        )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(args):
    raw, applied = admit(args)
    if args.mode == "rollback":
        require(args.confirm == "GATEWAY-ONLY-MAINTENANCE", "approval required")
        if applied:
            remove_drop(raw)
            restart(args.previous)
            return "rolled_back"
        require(selected(args.previous), "baseline not active")
        return "baseline_already_selected"

    if applied:
        require(selected(args.candidate), "override exists but candidate not active")
        return "candidate_already_selected"

    require(selected(args.previous), "baseline not active")
    if args.mode != "plan":
        require(args.confirm == "GATEWAY-ONLY-MAINTENANCE", "approval required")
    preflight()
    if args.mode == "plan":
        return "candidate_admitted_no_change"
    install_drop(raw)
    try:
        command("systemctl", "daemon-reload")
        command("systemctl", "restart", SERVICE)
        require(selected(args.candidate), "gateway local postcondition failed")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # A single explicit rollback of only our exact override; never touch
        # terminal publishers, credential files, marker files or native hosts.
        remove_drop(raw)
        command("systemctl", "daemon-reload")
        if not selected(args.previous):
            restart(args.previous)
        require(selected(args.previous), "baseline rollback not verified")
        raise ValueError("candidate failed; baseline restored") from exc
    return "candidate_selected"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "apply", "rollback"))
    for name in (
        "previous", "candidate", "unit-sha256", "runtime-sha256", "archive-sha256"
    ):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--confirm")
    args = parser.parse_args()
    try:
        if args.mode == "plan":
            state = run(args)
        else:
            require(os.geteuid() == 0, "root required")
            require(args.confirm == "GATEWAY-ONLY-MAINTENANCE", "approval required")
            with promotion_lock():
                state = run(args)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"HOLD gateway-only: {exc}\n")
    print(
        json.dumps(
            {
                "state": state,
                "previous": args.previous,
                "candidate": args.candidate,
                "external_catalog_verified": False,
                "terminal_publisher_invoked": False,
                "native_hosts_changed": False,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
