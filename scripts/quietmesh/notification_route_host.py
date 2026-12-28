"""Controller-only route selection and systemd credential reader.

No root file writes, credential discovery, provider fallback or network probe.
The caller holds the existing sender lock throughout selection and dispatch.
"""
import errno
import os
import stat
import struct
from pathlib import Path

import notification_adapters as adapters
import notification_route_control as control
import notification_routing as routing

CONTROL = "route-control.json"
SERVICE_CREDENTIALS = Path("/run/credentials/quietmesh-notify-send.service")
MAX_SLOT_BYTES = 4096


def present(path):
    """A malformed symlink or permission error must not look like absence."""
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _systemd_readonly(fd, info, uid, gid, permission):
    """Accept root-owned read-only systemd credentials, not general group access.

    On Linux systemd may use a dedicated group or a named-user POSIX ACL;
    the latter appears as group bits in stat(2) even when group:: is empty.
    Inspect the ACL on the same open inode rather than trusting mode alone.
    """
    if (uid == 0 or gid == 0 or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != (permission << 6 | permission << 3)):
        return False
    try:
        raw = os.getxattr(fd, "system.posix_acl_access")
    except OSError as exc:
        if exc.errno in (errno.ENODATA, errno.ENOTSUP):
            return info.st_gid == gid
        raise
    # Linux POSIX ACL xattr ABI v2: header, then <tag, perms, id> records.
    if len(raw) != 44 or struct.unpack_from("<I", raw)[0] != 2:
        return False
    undefined = 0xFFFFFFFF
    expected = [(1, permission, undefined), (2, permission, uid),
                (4, 0, undefined), (16, permission, undefined),
                (32, 0, undefined)]
    # Only the sender's named UID may receive access; no additional users,
    # named groups, group:: rights, other rights, or writable ACL entries.
    return list(struct.iter_unpack("<HHI", raw[4:])) == expected


def _read_slot(directory, slot, *, uid, service_gid=None):
    """Read a named slot with the explicit root-private or runtime policy."""
    try:
        routing.identifier(slot)
        directory = Path(directory)
        control.require(directory.is_absolute() and directory.resolve(strict=True) == directory)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent = os.fstat(fd)
            private = parent.st_uid in (0, uid) and not parent.st_mode & 0o077
            control.require(private or (service_gid is not None
                            and _systemd_readonly(fd, parent, uid, service_gid, 5)))
            token_fd = os.open(slot, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(token_fd, "rb") as token:
                before = os.fstat(token.fileno())
                control.require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                                and 0 < before.st_size <= MAX_SLOT_BYTES)
                private = (before.st_uid in (0, uid)
                           and stat.S_IMODE(before.st_mode) in (0o400, 0o600))
                control.require(private or (service_gid is not None
                                and _systemd_readonly(token.fileno(), before, uid, service_gid, 4)))
                raw = token.read(MAX_SLOT_BYTES + 1)
                after = os.fstat(token.fileno())
            observed = os.stat(slot, dir_fd=fd, follow_symlinks=False)
            def identity(info):
                return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_nlink,
                        info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            control.require(identity(before) == identity(after) == identity(observed)
                            and len(raw) == before.st_size)
            current = directory.lstat()
            control.require(identity(current) == identity(parent) == identity(os.fstat(fd)))
            return raw
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001 - no path, token or digest in diagnostic
        raise control.ControlHold("notification service credential unavailable") from None


def read_slot(directory, slot, *, uid=None):
    """Root provisioning retains its existing private-file checks."""
    return _read_slot(directory, slot, uid=os.geteuid() if uid is None else uid)


def systemd_slot(slot):
    directory = Path(os.environ.get("CREDENTIALS_DIRECTORY", ""))
    control.require(directory == SERVICE_CREDENTIALS)
    return _read_slot(directory, slot, uid=os.geteuid(), service_gid=os.getegid())


def legacy_allowed(session, path):
    observed = session.inspect()
    control.require(observed["state"] == "not_initialized"
                    and not observed["publication_review_required"] and not present(path))
    return True


def selection(session, path, clock, *, slot_reader=systemd_slot, reader=None, log_root=None):
    """Return one bound route, or legacy only if BOTH control and state are absent."""
    observed = session.inspect()
    if not present(path):
        legacy_allowed(session, path)
        return None
    control.require(observed["state"] == "initialized" and not observed["publication_review_required"])
    source = reader if reader is not None else lambda: control.read_control(path)

    def pinned_reader():
        control.require(present(path))
        return source()

    host = control.Control(pinned_reader, slot_reader, lambda: int(clock()))
    head = observed["authority_sha256"]
    config = session.current_config()
    if config["provider"] == "local_log":
        control.require(log_root is not None and config["destination"]["directory"] == str(log_root))
    provider = session.bind(head, host.resolve, control_guard=host.guard)
    provider.preflight()
    return provider


def inventory(session, path):
    """Redacted read-only readiness. No credential or provider access."""
    observed = session.inspect()
    if not present(path):
        legacy_allowed(session, path)
        return {"state": "legacy_gotify", "managed": False, "credential_verified": False}
    document = control.read_control(path)
    control.require(observed["state"] == "initialized" and not observed["publication_review_required"]
                    and document["authority_sha256"] == observed["authority_sha256"])
    return {"state": "managed_pin_matched", "managed": True, "route": observed["route"],
            "authority_sha256": observed["authority_sha256"], "credential_verified": False}


def request_for_review(session, target, snapshot, timestamp, prior=None):
    """Bind a reviewed root grant to a stable, fresh, quiescent host snapshot."""
    from notification_portable import cutover_review

    target = routing.validate_config(target)
    current = session.current_config()
    observed = session.inspect()
    control.require(not observed["publication_review_required"])
    control.require(cutover_review(snapshot, target["provider"])["state"] == "offline_snapshot_clear")
    if current is None:
        control.require(target["generation"] == 1 and target["provider"] == "gotify" and prior is None)
        plan = {"schema": "quietmesh.notification.route-bootstrap.v1", "captured_at": timestamp,
                "target": routing.route_identity(target), "snapshot_sha256": routing.digest(snapshot)}
        plan["plan_sha256"] = routing.digest(plan)
        request = {"intent": "initialize", "route": plan["target"], "approval_sha256": plan["plan_sha256"]}
    else:
        plan = routing.transition_plan(current, target, snapshot, timestamp, timestamp,
                                       intent="rollback" if prior is not None else "switch", prior_config=prior)
        control.require(plan["state"] == "offline_review_ready")
        request = {"intent": plan["intent"], "authority_sha256": observed["authority_sha256"],
                   "plan_sha256": plan["plan_sha256"], "target": plan["target"],
                   "approval_sha256": plan["plan_sha256"]}
    return {"plan": plan, "request": request, "activation_authorized": False, "delivery_attempted": False}


def apply_review(session, path, target, review, capture, clock, prior=None, *, reader=None):
    """Owner-paused authority publication only: root pin promotion remains separate."""
    reader = reader if reader is not None else lambda: control.read_control(path)
    host = control.Control(reader, lambda _: None, lambda: int(clock()))
    plan = review["plan"]
    stamp = plan["captured_at"]
    control.require(type(stamp) is int and 0 <= int(clock()) - stamp <= routing.MAX_REVIEW_AGE)
    snapshot = capture()
    expected = request_for_review(session, target, snapshot, stamp, prior)
    control.require(adapters.encode(expected) == adapters.encode(review))
    request = expected["request"]
    config = routing.validate_config(target)
    entry = config["credential"]
    # Verify root-approved revision mapping exists before authority publication;
    # actual service credential bytes are verified in selection before any send.
    if entry is not None:
        document = control.validate(reader())
        control.require(any((item["ref"], item["revision"]) == (entry["ref"], entry["revision"])
                            for item in document["credentials"]))
    if request["intent"] == "initialize":
        control.require(adapters.encode(capture()) == adapters.encode(snapshot))
        result = session.initialize(config, request["approval_sha256"], host.authorize)
    else:
        result = session.transition(request["authority_sha256"], config, plan, capture,
                                    lambda: int(clock()), request["approval_sha256"], host.authorize,
                                    prior_config=prior)
    return {**result, "root_pin_promotion_required": True, "credential_verified": False}
