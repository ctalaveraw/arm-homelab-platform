"""Owner-approved, prospective terminal source activation and local polling.

Configuration is root-owned; scheduled polling never initializes a cursor.
All ledger mutation must be serialized by the caller's shared sender lock.
"""
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager

import notification_archive as archive
import notification_core as core
import notification_progress_state as progress
import notification_source as sources
import notification_trusted_source as trusted

DRAFT = "candidate.json"
PENDING = "pending.json"
ACTIVE = "active.json"
PAUSED = "paused.json"
MAX_APPROVAL_BYTES = 2048
REVIEW_SECONDS = 900


@contextmanager
def directory(root, uid=0, create=False):
    if create:
        try:
            root.mkdir(mode=0o755)
        except FileExistsError:
            pass
        else:
            root.chmod(0o755)
    trusted.require(root.is_absolute() and root.resolve(strict=True) == root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        trusted.require(info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o755)
        yield fd
    finally:
        os.close(fd)


def read(fd, name, uid=0):
    try:
        raw = trusted.read_file(fd, name, uid, 0o644, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        return None
    value = json.loads(raw, object_pairs_hook=trusted.unique)
    trusted.require(isinstance(value, dict) and raw == encoded(value))
    return value


def encoded(value):
    return core.encode(value).encode("utf-8") + b"\n"


def digest(value):
    return hashlib.sha256(encoded({**value, "activation_authorized": False})).hexdigest()


def publish(root, fd, name, value):
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as handle:
        try:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(encoded(value))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(handle.name, name, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            if os.path.exists(handle.name):
                os.unlink(handle.name)


def load_states(fd, uid):
    states = {name: read(fd, name, uid) for name in (DRAFT, PENDING, ACTIVE, PAUSED)}
    trusted.require(sum(states[name] is not None for name in (PENDING, ACTIVE, PAUSED)) <= 1)
    return states


def control(root, action, get_snapshot, current, initialize=None, expected=None, uid=0):
    """Root-only control; pending intent survives interrupted explicit activation."""
    import fcntl

    trusted.require(os.geteuid() == uid)
    if action == "activate":
        trusted.require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected) is not None,
                        "activation_digest_invalid")
        if not root.exists() and not root.is_symlink():
            raise trusted.TrustHold("activation_candidate_missing")
    with directory(root, uid, create=action == "prepare") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        states = load_states(fd, uid)
        if action == "prepare":
            trusted.require(all(states[name] is None for name in (PENDING, ACTIVE, PAUSED)),
                            "activation_already_bound")
            value = trusted.candidate(get_snapshot(current), current)
            publish(root, fd, DRAFT, value)
            return {"state": "review_required", "candidate": value, "candidate_sha256": digest(value)}
        if action == "pause":
            trusted.require(states[ACTIVE] is not None)
            os.rename(ACTIVE, PAUSED, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
            return {"state": "paused", "queued_events_preserved": True}
        if action == "resume":
            value = states[PAUSED]
            trusted.require(value is not None)
            trusted.validate_candidate(get_snapshot(current), value, current)
            initialize("verify-paused")
            os.rename(PAUSED, ACTIVE, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
            return {"state": "active", "cursor_reset": False}
        trusted.require(action == "activate" and isinstance(expected, str)
                        and re.fullmatch(r"[0-9a-f]{64}", expected) is not None,
                        "activation_digest_invalid")
        trusted.require(states[ACTIVE] is None and states[PAUSED] is None, "activation_already_bound")
        value = states[PENDING]
        if value is None:
            draft = states[DRAFT]
            trusted.require(draft is not None and draft.get("activation_authorized") is False,
                            "activation_candidate_missing")
            trusted.require(digest(draft) == expected, "activation_digest_mismatch")
            trusted.require(0 <= current - core.event_time(draft["cutoff"]) <= REVIEW_SECONDS,
                            "activation_candidate_expired")
            value = {**draft, "activation_authorized": True}
            trusted.validate_candidate(get_snapshot(current), value, current)
            publish(root, fd, PENDING, value)
        else:
            trusted.require(digest(value) == expected, "activation_digest_mismatch")
            trusted.validate_candidate(get_snapshot(current), value, current)
        initialize("initialize-pending")
        os.rename(PENDING, ACTIVE, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
        return {"state": "active", "initial_cursor": value["initial_cursor"], "cutoff": value["cutoff"],
                "candidate_sha256": expected, "delivery_attempted": False}


def validate_pair(events, progress_path):
    """Never recreate a missing half during scheduled ingest."""
    archive.private_path(events)
    progress.private_file(progress_path)
    with closing(archive.open_readonly(events)) as ledger, closing(archive.open_readonly(progress_path)) as db:
        progress.schema_check(db, db.execute("PRAGMA user_version").fetchone()[0])
        archive.paired_links(ledger, db)


def check_cursor(events, value):
    row = sources.inspect_source(events, value["source"])
    trusted.require((row["stream"], row["initial_cursor"], row["cutoff"])
                    == (value["stream"], value["initial_cursor"], value["cutoff"]))
    return row


def initialize_source(root, action, events, progress_path, get_snapshot, current, uid=0):
    """Explicit sender identity operation, never called from a scheduled tick."""
    name = {"initialize-pending": PENDING, "verify-paused": PAUSED}[action]
    with directory(root, uid) as fd:
        states = load_states(fd, uid)
        approval = states[name]
        trusted.require(approval is not None)
        trusted.validate_candidate(get_snapshot(current), approval, current)
        archive.private_path(events)
        if action == "initialize-pending":
            # No automatic cursor reset: pending is root-owned and can only exist
            # before the first active marker. Resume an interrupted initial commit.
            try:
                row = check_cursor(events, approval)
            except sources.SourceHold:
                if not progress_path.exists() and not progress_path.is_symlink():
                    with closing(progress.connect(progress_path)):
                        pass
                validate_pair(events, progress_path)
                sources.activate(events, approval["source"], approval["stream"],
                                 approval["initial_cursor"], approval["cutoff"], current)
            else:
                trusted.require(row["cursor"] == row["initial_cursor"])
        validate_pair(events, progress_path)
        return check_cursor(events, approval)


def poll(root, events, progress_path, get_snapshot, current, profile="concise", uid=0):
    """One bounded admission page, under the same lock as provider dispatch."""
    try:
        with directory(root, uid) as fd:
            states = load_states(fd, uid)
            approval = states[ACTIVE]
    except FileNotFoundError:
        if root.is_symlink():
            raise trusted.TrustHold("redirected activation directory") from None
        return {"state": "not_authorized"}
    if approval is None:
        return {"state": "paused" if states[PAUSED] else "pending" if states[PENDING] else "not_authorized"}
    validate_pair(events, progress_path)
    check_cursor(events, approval)
    value = get_snapshot(current)
    result = trusted.admit_verified_snapshot(events, progress_path, value, approval, current, profile)
    return {"state": "active", **result}


def inventory(root, events, progress_path, uid=0):
    """Redacted local readiness, not an upstream freshness or delivery claim."""
    try:
        with directory(root, uid) as fd:
            states = load_states(fd, uid)
        for name, state in ((ACTIVE, "active"), (PAUSED, "paused"), (PENDING, "pending")):
            if states[name] is not None:
                report = {"state": state, "activation_authorized": name == ACTIVE}
                if name != PENDING:
                    validate_pair(events, progress_path)
                    report["cursor"] = check_cursor(events, states[name])["cursor"]
                return report
        return {"state": "review_required" if states[DRAFT] else "not_authorized", "activation_authorized": False}
    except FileNotFoundError:
        if not root.exists() and not root.is_symlink():
            return {"state": "not_authorized", "activation_authorized": False}
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        pass
    return {"state": "held", "activation_authorized": False}
