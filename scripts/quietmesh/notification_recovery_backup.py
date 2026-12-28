"""Private independent backup, no restore, delivery, credentials or recovery execution."""
import argparse
import fcntl
import grp
import hashlib
import importlib.util
import json
import math
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notification_activation as activation
import notification_archive as archive
import notification_core as core
import notification_progress_runtime as runtime
import notification_progress_state as progress
import notification_source as sources
import notification_storage_layout as storage_layout
import notification_trusted_source as trusted

BASE = Path("/srv/storage/state/services/quietmesh-notify/sender")
APPROVAL = Path("/etc/quietmesh-notify")
TERMINAL = Path("/var/lib/quietmesh-terminal")
ELIGIBLE = Path("/var/lib/quietmesh-notification-source")
LIB = Path("/usr/local/lib/quietmesh-terminal")
PROGRAM = Path("/usr/local/libexec/quietmesh-recovery-notify.py")
MAX_FILE = 64 * 1024 * 1024
MAX_BUNDLES = 32
TRANSFER = BASE.parent / "checkpoint-transfer"
STATE_MOUNT = Path("/srv/storage/state")
TRANSFER_RESERVE = 2 * 1024**3
BACKUP_V1 = "quietmesh.notification.independent-backup.v1"
BACKUP_V2 = "quietmesh.notification.independent-backup.v2"
ROUTE_FILE = "route/authority.json"
SAMPLED_FILE = "route/sampled-state.json"
MAX_SAMPLED_BYTES = 16384
RECORD = re.compile(r"[0-9]{12}-[a-f0-9]{64}\.json")


# Static, redacted phase receipts: do not expose exception messages, paths,
# subprocess stderr, database contents, credential material or locals.
PHASES = frozenset({
    "mount_and_host", "destination_parent", "destination_reserve", "destination_create",
    "destination_custody", "destination_lock", "destination_empty", "scratch",
    "approvals", "producer_journal_lock", "sender_capture", "sender_identity",
    "sender_lock", "sender_approvals", "sender_source_coherence", "pair_export",
    "route_capture", "route_directory", "route_authority_read", "route_authority_validate",
    "route_sampled_read", "route_sampled_validate", "route_scratch_write", "pair_rehearsal", "pair_copy", "approval_copy",
    "stream_id_copy", "journal_validate", "journal_copy", "publication_copy",
    "route_copy", "semantic_review", "bundle_publish", "unclassified",
})
CATEGORIES = frozenset({"busy", "missing", "permission", "io", "subprocess",
                        "timeout", "stale", "cursor_not_caught_up", "invariant"})


class BackupHold(ValueError):
    def __init__(self, phase, category):
        self.phase = phase
        self.category = category
        super().__init__("checkpoint held")


def classify(exc):
    if isinstance(exc, BlockingIOError) or type(exc).__name__ == "SenderBusy":
        return "busy"
    if isinstance(exc, FileNotFoundError):
        return "missing"
    if isinstance(exc, PermissionError):
        return "permission"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        return "subprocess"
    if isinstance(exc, OSError):
        return "io"
    if isinstance(exc, trusted.TrustHold) and exc.args == ("producer_snapshot_stale",):
        return "stale"
    if isinstance(exc, trusted.TrustHold) and exc.args == ("terminal_cursor_not_caught_up",):
        return "cursor_not_caught_up"
    return "invariant"


@contextmanager
def phase(name):
    if name not in PHASES:
        raise ValueError("unknown checkpoint phase")
    try:
        yield
    except BackupHold:
        raise
    except Exception as exc:  # noqa: BLE001 - deliberately redact everything except fixed categories.
        raise BackupHold(name, classify(exc)) from None


def child_capture(sender, scratch):
    # Re-emit only a bounded fixed-code receipt from the known child entrypoint.
    args = ["/usr/sbin/runuser", "-u", sender.pw_name, "--", "/usr/bin/python3",
            "-IB", str(Path(__file__).resolve()), "capture", str(scratch)]
    try:
        return json.loads(command(args))
    except subprocess.CalledProcessError as exc:
        if isinstance(exc.stderr, str):
            match = re.fullmatch(r"HOLD: checkpoint phase=([a-z_]+) category=([a-z_]+); no restoration\n",
                                 exc.stderr)
            if match and match[1] in PHASES and match[2] in CATEGORIES:
                raise BackupHold(match[1], match[2]) from None
        raise BackupHold("sender_capture", "subprocess") from None


def require(value):
    if not value:
        raise ValueError("independent backup held")


def notify_module():
    spec = importlib.util.spec_from_file_location("quietmesh_notify_installed", PROGRAM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def command(args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def mount_uuid(path):
    value = command(["/usr/bin/findmnt", "--noheadings", "--raw", "--mountpoint", str(path),
                     "--output", "UUID"])
    require(re.fullmatch(r"[A-Za-z0-9-]{4,64}", value))
    return value


def private_dir(path, uid, mode=0o700):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    info = path.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and stat.S_IMODE(info.st_mode) == mode)


def target_root(mount, expected_uuid, create=True):
    require(mount.is_absolute() and mount.resolve(strict=True) == mount
            and (Path("/mnt") in mount.parents or Path("/srv/backup") in mount.parents))
    for parent in mount.parents:
        info = parent.stat()
        require(info.st_uid == 0 and not info.st_mode & 0o022)
    info = mount.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
    require(mount_uuid(mount) == expected_uuid and mount_uuid(Path("/srv/storage/state")) != expected_uuid
            and mount.stat().st_dev != BASE.stat().st_dev)
    storage_layout.review_target(mount, expected_uuid, (Path("/"), BASE, APPROVAL, TERMINAL, ELIGIBLE))
    destination = mount / "quietmesh-notify"
    if create:
        destination.mkdir(mode=0o700, exist_ok=True)
    if create or destination.exists() or destination.is_symlink():
        private_dir(destination, 0)
        require(destination.stat().st_dev == mount.stat().st_dev)
    return destination


@contextmanager
def journal_lock(uid):
    path = TERMINAL / "journal"
    private_dir(path, uid)
    fd = os.open(path / ".lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield path
    finally:
        os.close(fd)


def read_private(path, uid, mode, maximum=MAX_FILE, gid=None):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == uid and before.st_nlink == 1
                and stat.S_IMODE(before.st_mode) == mode and 0 < before.st_size <= maximum
                and (gid is None or before.st_gid == gid))
        raw = handle.read(maximum + 1)
        after = os.fstat(handle.fileno())
        require(len(raw) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns)
        return raw


def capture_route(state_path, scratch, uid):
    """Called only inside the existing sender lock; never choose or restore a route."""
    import notification_route_authority as authority

    root = state_path.parent
    with phase("route_directory"):
        private_dir(root, uid)
        for index, entry in enumerate(root.iterdir()):
            require(index < authority.MAX_DIRECTORY_ENTRIES
                    and not entry.name.startswith(".provider-authority-"))
    path = root / authority.FILENAME
    if not path.exists() and not path.is_symlink():
        return None
    with phase("route_authority_read"):
        authority_raw = read_private(path, uid, 0o600, authority.MAX_BYTES)
    with phase("route_authority_validate"):
        value = validate_route_bytes(authority_raw)
    sampled_raw = None
    if state_path.exists() or state_path.is_symlink():
        with phase("route_sampled_read"):
            sampled_raw = read_private(state_path, uid, 0o600, MAX_SAMPLED_BYTES)
        with phase("route_sampled_validate"):
            validate_sampled_bytes(sampled_raw)
    # No scratch writes until both inputs have passed the original custody and
    # semantic gates. Preserve the exact sender bytes, including fractions.
    with phase("route_scratch_write"):
        result = {"authority_sha256": value["authority_sha256"], "generations": len(value["records"]),
                  "sampled_state": "not_initialized",
                  "files": {ROUTE_FILE: write_item(scratch, ROUTE_FILE, authority_raw)}}
        if sampled_raw is not None:
            result["files"][SAMPLED_FILE] = write_item(scratch, SAMPLED_FILE, sampled_raw)
            result["sampled_state"] = "present"
    return result


def validate_route_bytes(raw):
    import notification_route_authority as authority

    value = authority.validate(json.loads(raw, object_pairs_hook=trusted.unique))
    require(raw == authority.adapters.encode(value) + b"\n")
    return value


def validate_sampled_bytes(raw):
    """Check structure, not freshness or eligibility; never replay sampled payloads."""
    require(0 < len(raw) <= MAX_SAMPLED_BYTES)
    value = json.loads(raw, object_pairs_hook=trusted.unique)
    require(isinstance(value, dict) and {"last", "pending"} <= set(value)
            and set(value) <= {"last", "pending", "last_sent_at", "exhausted"}
            and (value["last"] is None or isinstance(value["last"], dict))
            and (value["pending"] is None or isinstance(value["pending"], dict))
            and ("last_sent_at" not in value
                 or (type(value["last_sent_at"]) in (int, float)
                     and 0 <= value["last_sent_at"] <= 2**53
                     and math.isfinite(value["last_sent_at"])))
            and ("exhausted" not in value or isinstance(value["exhausted"], dict)))
    if value["pending"] is not None:
        from notification_provider import validate_presentation

        pending = value["pending"]
        require(isinstance(pending.get("value"), dict))
        # A prospective routed sender must never replay legacy provider payloads.
        require("presentation" in pending and "payload" not in pending and "message" not in pending)
        validate_presentation(pending["presentation"])
    return value


def capture_pair(scratch):
    """Sender-only helper, root controller holds producer/approval locks."""
    with phase("sender_identity"):
        module = notify_module()
        module.require_state_mount()
        uid = pwd.getpwnam("quietmesh-notify").pw_uid
        require(os.geteuid() == uid and scratch.parent == BASE and scratch.name.startswith(".recovery-backup-"))
        private_dir(scratch, uid)
    with phase("sender_lock"), module.sender_lock(module.STATE):
        with phase("sender_approvals"), activation.directory(APPROVAL) as fd:
            markers = runtime.markers(fd, 0)
        with phase("sender_source_coherence"):
            name = runtime.ACTIVE if markers[runtime.ACTIVE] is not None else runtime.PAUSED
            _, cursor, items = runtime.checked_items(APPROVAL, module.EVENTS, module.PROGRESS_STATE,
                                                      module.eligible_progress_pair, module.now(), name=name)
        with phase("pair_export"):
            result = archive.export_pair(module.EVENTS, module.PROGRESS_STATE, scratch)
        with phase("route_capture"):
            result["route"] = capture_route(module.STATE, scratch, uid)
    with phase("pair_rehearsal"):
        result["verification"] = archive.verify_pair(scratch / result["archive"], rehearse=True)
    result.update(terminal_cursor=cursor, fresh_eligible_scopes=len(items))
    return result


def write_item(root, name, raw):
    path = root / name
    require(not Path(name).is_absolute() and ".." not in Path(name).parts and root in path.parents)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    return hashlib.sha256(raw).hexdigest()


def finalize(stage, destination, files, metadata, uid=0, *, prepublish=None):
    manifest = {"schema": BACKUP_V2 if "route_authority" in metadata else BACKUP_V1,
                "files": files, **metadata}
    raw = (core.encode(manifest) + "\n").encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    final = destination / ("checkpoint-" + digest)
    write_item(stage, "manifest.json", raw)
    write_item(stage, "SHA256SUMS", "".join(f"{sha}  {name}\n" for name, sha in
                                            sorted({**files, "manifest.json": digest}.items())).encode())
    verify_bundle(stage, digest, uid)
    for folder in sorted([p for p in stage.rglob("*") if p.is_dir()], key=lambda p: -len(p.parts)) + [stage]:
        sync_dir(folder)
    if prepublish is not None:
        prepublish(stage, digest)
    if final.exists() or final.is_symlink():
        verify_bundle(final, digest, uid)
        return {"checkpoint": final.name, "manifest_sha256": digest, "changed": False,
                "production_restore": False}
    require(sum(1 for _ in destination.iterdir()) <= MAX_BUNDLES)
    os.rename(stage, final)
    sync_dir(destination)
    return {"checkpoint": final.name, "manifest_sha256": digest, "changed": True,
            "production_restore": False}


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_bundle(root, expected, uid=0):
    private_dir(root, uid)
    raw = read_private(root / "manifest.json", uid, 0o600, 262144)
    require(hashlib.sha256(raw).hexdigest() == expected)
    manifest = json.loads(raw, object_pairs_hook=trusted.unique)
    files = manifest["files"]
    require(manifest["schema"] in (BACKUP_V1, BACKUP_V2)
            and isinstance(files, dict) and 6 <= len(files) <= 525)
    expected_files = set(files) | {"manifest.json", "SHA256SUMS"}
    actual = {str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir() or p.is_symlink()}
    require(actual == expected_files)
    expected_dirs = {str(parent) for name in expected_files for parent in Path(name).parents if parent != Path(".")}
    actual_dirs = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_dir() and not p.is_symlink()}
    require(actual_dirs == expected_dirs)
    for directory in actual_dirs:
        private_dir(root / directory, uid)
    for name, sha in files.items():
        require(not Path(name).is_absolute() and ".." not in Path(name).parts
                and re.fullmatch(r"[a-f0-9]{64}", sha))
        require(hashlib.sha256(read_private(root / name, uid, 0o600)).hexdigest() == sha)
    sums = "".join(f"{sha}  {name}\n" for name, sha in
                   sorted({**files, "manifest.json": expected}.items())).encode()
    require(read_private(root / "SHA256SUMS", uid, 0o600, 262144) == sums)
    return manifest


def transfer_parent(expected_uuid):
    with phase("mount_and_host"):
        require(os.geteuid() == 0 and os.uname().nodename.split(".")[0] == storage_layout.CONTROLLER
                and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", expected_uuid))
        notify_module().require_state_mount()
        require(command(["/usr/bin/findmnt", "-kn", "-M", str(STATE_MOUNT),
                         "-t", "ext4", "-o", "UUID"]) == expected_uuid)
    parent = TRANSFER.parent
    with phase("destination_parent"):
        require(parent.resolve(strict=True) == parent and BASE.resolve(strict=True) == BASE
                and stat.S_ISDIR(parent.stat().st_mode) and parent.stat().st_uid == 0
                and not parent.stat().st_mode & 0o022 and parent.stat().st_dev == STATE_MOUNT.stat().st_dev
                and BASE.stat().st_dev == parent.stat().st_dev)
    with phase("destination_reserve"):
        require(shutil.disk_usage(parent).free >= TRANSFER_RESERVE)
    return parent


def transfer_target(expected_uuid, create=False):
    """Explicit same-state staging role; NEVER an independent backup target."""
    parent = transfer_parent(expected_uuid)
    if create:
        with phase("destination_create"):
            TRANSFER.mkdir(mode=0o700, exist_ok=True)
    with phase("destination_custody"):
        private_dir(TRANSFER, 0)
        require(TRANSFER.stat().st_dev == parent.stat().st_dev)
    return TRANSFER


def transfer_preflight(expected_uuid):
    """Read-only: no new directory, lock, snapshot, sender call or provider I/O."""
    transfer_parent(expected_uuid)
    if not TRANSFER.exists() and not TRANSFER.is_symlink():
        state = "not_initialized"
    else:
        transfer_target(expected_uuid)
        with phase("destination_empty"):
            require(not any(TRANSFER.iterdir()))
        state = "empty"
    return {"state": "transfer_preflight_passed", "destination": state,
            "independent_backup": False, "capture_attempted": False}


def stage_transfer(expected_uuid):
    """One local full checkpoint for owner transfer; no independent claim or timer."""
    destination = transfer_target(expected_uuid, create=True)
    with phase("destination_lock"), destination_lock(destination.parent / ".quietmesh-notify-transfer.lock"):
        with phase("destination_empty"):
            require(transfer_target(expected_uuid) == destination and not any(destination.iterdir()))
        result = backup_locked(destination, pwd.getpwnam("quietmesh-notify"), pwd.getpwnam("runner"),
                               grp.getgrnam("quietmesh-notify").gr_gid,
                               lambda: transfer_target(expected_uuid))
        return {**result, "state": "local_transfer_staged", "independent_backup": False,
                "delivery_attempted": False}


@contextmanager
def destination_lock(lock):
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def backup(mount, expected_uuid):
    module = notify_module()
    module.require_state_mount()
    require(os.geteuid() == 0 and os.uname().nodename.split(".")[0] == "home-phy-srv-deb-gitops-controller-01")
    sender = pwd.getpwnam("quietmesh-notify")
    runner = pwd.getpwnam("runner")
    reader_gid = grp.getgrnam("quietmesh-notify").gr_gid
    destination = target_root(mount, expected_uuid)
    # One root-owned coordination lock per destination, outside the bundle namespace.
    lock = destination.parent / ".quietmesh-notify-backup.lock"
    with destination_lock(lock):
        return backup_locked(destination, sender, runner, reader_gid,
                             lambda: target_root(mount, expected_uuid, create=False))


def backup_locked(destination, sender, runner, reader_gid, validate_destination):
    entries = list(destination.iterdir())
    require(len(entries) < MAX_BUNDLES and all(re.fullmatch(r"checkpoint-[a-f0-9]{64}", p.name)
                                               and p.is_dir() and not p.is_symlink() for p in entries))
    with phase("scratch"), tempfile.TemporaryDirectory(prefix=".recovery-backup-", dir=BASE) as scratch_name:
        scratch = Path(scratch_name)
        os.chown(scratch, sender.pw_uid, sender.pw_gid)
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=destination) as stage_name:
            stage = Path(stage_name)
            files = {}

            def save(name, raw):
                files[name] = write_item(stage, name, raw)

            with (phase("approvals"), activation.directory(APPROVAL) as approval_fd,
                  phase("producer_journal_lock"), journal_lock(runner.pw_uid) as journal):
                with phase("approvals"):
                    fcntl.flock(approval_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    approvals = activation.load_states(approval_fd, 0)
                    markers = runtime.markers(approval_fd, 0)
                    require(approvals[activation.ACTIVE] is not None and approvals[activation.PENDING] is None)
                    progress_name = runtime.ACTIVE if markers[runtime.ACTIVE] is not None else runtime.PAUSED
                    require(markers[progress_name] is not None)
                with phase("sender_capture"):
                    result = child_capture(sender, scratch)
                with phase("pair_copy"):
                    require(result["verification"]["restore_rehearsed"] is True and result["progress_state"] == "present")
                    pair = scratch / result["archive"]
                    require(re.fullmatch(r"pair-[a-z0-9_]{8}", pair.name))
                    for name in ("ledger.sqlite3", "progress.sqlite3", "manifest.json"):
                        raw = read_private(pair / name, sender.pw_uid, 0o600)
                        save("pair/" + name, raw)
                    require(files["pair/ledger.sqlite3"] == result["ledger"]["file_sha256"]
                            and files["pair/progress.sqlite3"] == result["progress"]["file_sha256"])
                with phase("approval_copy"):
                    for name in (activation.ACTIVE, progress_name):
                        save("approvals/" + name, read_private(APPROVAL / name, 0, 0o644, 2048))
                with phase("stream_id_copy"):
                    for label, folder in (("terminal", TERMINAL), ("eligible", ELIGIBLE)):
                        raw = read_private(folder / "stream-id", 0, 0o444, 33)
                        require(re.fullmatch(rb"[a-f0-9]{32}\n", raw))
                        save(label + "/stream-id", raw)
                    require((stage / "eligible/stream-id").read_text().strip() == approvals[activation.ACTIVE]["stream"])
                # Canonical read_all validates ordered receipt identities and dependencies while
                # this root process holds the publisher's existing journal lock.
                with phase("journal_validate"):
                    count = int(command(["/usr/sbin/runuser", "-u", runner.pw_name, "--", "/usr/bin/python3", "-Bs",
                                         "-c", ("from pathlib import Path; from ops.receipt_ledger import read_all; "
                                                "print(len(read_all(Path('/var/lib/quietmesh-terminal/journal'))))")], cwd=LIB))
                    names = sorted(p.name for p in journal.iterdir() if RECORD.fullmatch(p.name))
                    require(len(names) == count <= 512)
                with phase("journal_copy"):
                    for name in names:
                        save("terminal/journal/" + name, read_private(journal / name, runner.pw_uid, 0o600, 65536))
                # Eligible publication is evidence only, never restored as a fresh heartbeat.
                with phase("publication_copy"):
                    for name in ("eligible.json", "progress.json"):
                        save("evidence/" + name, read_private(ELIGIBLE / "public" / name,
                                                              runner.pw_uid, 0o640, 2 * 1024 * 1024, reader_gid))
                metadata = {"terminal_cursor": result["terminal_cursor"], "progress_mode": progress_name,
                            "journal_records": count, "pair_restore_rehearsed": True,
                            "production_restore": False}
                with phase("route_copy"):
                    route = result["route"]
                    if route is not None:
                        expected_files = {ROUTE_FILE} | ({SAMPLED_FILE} if route["sampled_state"] == "present" else set())
                        require(set(route["files"]) == expected_files)
                        for name in expected_files:
                            save(name, read_private(scratch / name, sender.pw_uid, 0o600))
                            require(files[name] == route["files"][name])
                        metadata["route_authority"] = {key: value for key, value in route.items() if key != "files"}
            def prepublish(bundle, digest):
                # Import lazily: the offline reviewer reuses these byte
                # validators, but does not call the live capture path.
                import notification_checkpoint_review as review

                with phase("semantic_review"):
                    review.inspect(bundle, digest)
                    require(validate_destination() == destination)

            with phase("bundle_publish"):
                require(validate_destination() == destination)
                return finalize(stage, destination, files, metadata, prepublish=prepublish)


def audit_receipt(events, progress_path, receipt_id):
    require(re.fullmatch(r"[a-f0-9]{64}", receipt_id))
    with closing(archive.open_readonly(events)) as ledger, closing(archive.open_readonly(progress_path)) as db:
        archive.logical_projection(ledger)
        archive.progress_projection(db)
        archive.paired_links(ledger, db)
        matches = []
        for event_id, raw, status, accepted_at in ledger.execute("SELECT id,event,status,accepted_at FROM events"):
            event = core.load_event(raw.encode())
            fence = sources.event_fence(event)
            if fence and fence["receipt_id"] == receipt_id:
                matches.append((event_id, fence, status, accepted_at))
        require(len(matches) == 1)
        event_id, fence, status, accepted_at = matches[0]
        attempt = progress.key(fence, progress.ATTEMPT_KEYS)
        accepted = []
        for raw, at in db.execute("SELECT accepted,last_accepted_at FROM scopes WHERE attempt_key=? "
                                  "AND accepted IS NOT NULL ORDER BY scope", (attempt,)):
            observation = progress.decode(raw)
            accepted.append({"phase": observation["phase"], "sequence": observation["sequence"],
                             "completed": observation["completed"], "total": observation["total"],
                             "accepted_at": at})
        pending = db.execute("SELECT count(*) FROM pending JOIN scopes USING(scope) WHERE attempt_key=?",
                             (attempt,)).fetchone()[0]
        return {"receipt_id": receipt_id, "event_id": event_id, "terminal_status": status,
                "terminal_provider_accepted": accepted_at is not None,
                "exact_terminal_fence": True, "accepted_progress_baselines": len(accepted), "progress_acceptances": accepted,
                "fenced_pending_scopes": pending, "progress_replay_eligible": False,
                "phone_receipt_requires_owner": True, "delivery_attempted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("backup")
    p.add_argument("mount", type=Path)
    p.add_argument("uuid")
    p = sub.add_parser("stage-transfer")
    p.add_argument("uuid")
    p = sub.add_parser("stage-preflight")
    p.add_argument("uuid")
    p = sub.add_parser("capture")
    p.add_argument("scratch", type=Path)
    p = sub.add_parser("audit-receipt")
    p.add_argument("receipt_id")
    args = parser.parse_args()
    try:
        if args.mode == "backup":
            report = backup(args.mount, args.uuid)
        elif args.mode == "stage-transfer":
            report = stage_transfer(args.uuid)
        elif args.mode == "stage-preflight":
            report = transfer_preflight(args.uuid)
        elif args.mode == "capture":
            report = capture_pair(args.scratch)
        else:
            module = notify_module()
            module.require_state_mount()
            with module.sender_lock(module.STATE):
                report = audit_receipt(module.EVENTS, module.PROGRESS_STATE, args.receipt_id)
        print(json.dumps(report, sort_keys=True))
    except BackupHold as exc:
        parser.exit(1, f"HOLD: checkpoint phase={exc.phase} category={exc.category}; no restoration\n")
    except Exception:  # noqa: BLE001 - no private data, paths or provider details in error output.
        parser.exit(1, "HOLD: independent notification backup or receipt audit unavailable; no restoration\n")


if __name__ == "__main__":
    main()
