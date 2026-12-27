"""Separate eligible snapshot contract; activation and polling delegated to the owner gate.

Trust is local OS ownership, not a signature or arbitrary MCP response. A
reviewed producer must provision this separate root, never promote v1 audit.
"""
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
from contextlib import closing

import notification_core as core
import notification_receipts as receipts
import notification_source as sources

SCHEMA = "quietmesh.notification.eligible-snapshot.v1"
APPROVAL_SCHEMA = "quietmesh.notification.cutover-candidate.v1"
MAX_ROWS = 512
MAX_BYTES = 2 * 1024 * 1024
MAX_AGE = 300


class TrustHold(ValueError):
    """Untrusted, stale, changed or unapproved eligible snapshot."""


HOLD_REASONS = {
    "producer_not_provisioned": "eligible producer not provisioned; deploy producer before preparing activation",
    "producer_root_metadata": "eligible producer root ownership or permissions invalid",
    "producer_stream_missing": "eligible producer stream identity missing",
    "producer_stream_metadata": "eligible producer stream identity invalid",
    "producer_public_missing": "eligible producer public directory missing",
    "producer_public_metadata": "eligible producer public directory ownership or permissions invalid",
    "producer_snapshot_missing": "eligible producer snapshot missing; inspect publisher service",
    "producer_snapshot_metadata": "eligible producer snapshot ownership, permissions or size invalid",
    "producer_snapshot_encoding": "eligible producer snapshot encoding or schema invalid",
    "producer_snapshot_identity": "eligible producer snapshot identity mismatch",
    "producer_snapshot_stale": "eligible producer snapshot stale or clock inconsistent",
    "alternate_approval": "alternate source approval exists; reconcile single consumer",
    "activation_already_bound": "activation already bound or pending; inspect current authorization",
    "activation_digest_invalid": "activation requires exact 64-character candidate SHA-256",
    "activation_candidate_missing": "no prepared activation candidate; review producer and prepare first",
    "activation_digest_mismatch": "activation candidate digest does not match reviewed candidate",
    "activation_candidate_expired": "activation candidate expired; prepare a fresh candidate",
}


def require(condition, reason=None):
    if not condition:
        raise TrustHold(reason or "eligible source held")


def failure_reason(exc):
    """Allowlisted categories only; never copy arbitrary exception text."""
    return HOLD_REASONS.get(exc.args[0]) if len(exc.args) == 1 and isinstance(exc.args[0], str) else None


def unique(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def read_file(parent_fd, name, uid, mode, limit, gid=None, reason=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == uid
                and (gid is None or before.st_gid == gid) and stat.S_IMODE(before.st_mode) == mode
                and before.st_nlink == 1 and 0 < before.st_size <= limit, reason)
        raw = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
        require(len(raw) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns, reason)
        return raw


def read_publication(root, producer_uid, reader_gid, name, trusted_uid=0):
    """Fixed root/id/file convention; directory descriptors, no symlink following."""
    require(name in ("eligible.json", "progress.json"))
    try:
        require(root.is_absolute() and root.resolve(strict=True) == root, "producer_root_metadata")
    except FileNotFoundError:
        raise TrustHold("producer_not_provisioned") from None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(root, flags)
    try:
        info = os.fstat(root_fd)
        require(info.st_uid == trusted_uid and not info.st_mode & 0o022, "producer_root_metadata")
        try:
            stream = read_file(root_fd, "stream-id", trusted_uid, 0o444, 33,
                               reason="producer_stream_metadata").decode("ascii")
        except FileNotFoundError:
            raise TrustHold("producer_stream_missing") from None
        except UnicodeError:
            raise TrustHold("producer_stream_metadata") from None
        require(re.fullmatch(r"[a-f0-9]{32}\n", stream) is not None, "producer_stream_metadata")
        try:
            public_fd = os.open("public", flags, dir_fd=root_fd)
        except FileNotFoundError:
            raise TrustHold("producer_public_missing") from None
        try:
            info = os.fstat(public_fd)
            require(info.st_uid == producer_uid and info.st_gid == reader_gid
                    and stat.S_IMODE(info.st_mode) == 0o2750, "producer_public_metadata")
            try:
                raw = read_file(public_fd, name, producer_uid, 0o640, MAX_BYTES, reader_gid,
                                "producer_snapshot_metadata")
            except FileNotFoundError:
                raise TrustHold("producer_snapshot_missing") from None
        finally:
            os.close(public_fd)
    finally:
        os.close(root_fd)
    try:
        value = json.loads(raw, object_pairs_hook=unique)
        require(isinstance(value, dict) and raw == core.encode(value).encode("utf-8") + b"\n",
                "producer_snapshot_encoding")
    except (UnicodeError, json.JSONDecodeError):
        raise TrustHold("producer_snapshot_encoding") from None
    require(value.get("stream") == stream.strip(), "producer_snapshot_identity")
    return value


def read_snapshot(root, producer_uid, reader_gid, expected_source, current, trusted_uid=0):
    value = read_publication(root, producer_uid, reader_gid, "eligible.json", trusted_uid)
    require(value.get("source") == expected_source, "producer_snapshot_identity")
    return validate_snapshot(value, current)


def validate_snapshot(value, current):
    require(isinstance(value, dict) and set(value) == {"schema", "source", "stream", "published_at", "rows"}
            and value["schema"] == SCHEMA and type(current) in (float, int) and math.isfinite(current),
            "producer_snapshot_encoding")
    sources.identity(value["source"], value["stream"])
    require(re.fullmatch(r"[a-f0-9]{32}", value["stream"]) is not None)
    published = core.event_time(value["published_at"])
    require(-5 <= current - published <= MAX_AGE, "producer_snapshot_stale")
    rows = value["rows"]
    require(isinstance(rows, list) and len(rows) <= MAX_ROWS
            and len(core.encode(value).encode("utf-8")) + 1 <= MAX_BYTES)
    seen_receipts, seen_attempts = set(), set()
    for position, item in enumerate(rows, 1):
        require(isinstance(item, dict) and set(item) == {"row", "fence"})
        row = item["row"]
        page = {"schema": sources.SCHEMA, "source": value["source"], "stream": value["stream"],
                "after_cursor": position - 1, "rows": [row]}
        projected, _, _, _ = sources.validate_page(page)
        events, _ = receipts.prepare({"schema": receipts.SCHEMA, "receipts": projected},
                                     published, "--allow-historical")
        fences = sources.paired_fences(events, [] if item["fence"] is None else [item["fence"]])
        receipt_id = row["receipt"]["receipt_id"] if projected else row["receipt_id"]
        require(receipt_id not in seen_receipts)
        seen_receipts.add(receipt_id)
        if projected:
            require(projected[0]["source"] == value["source"]
                    and core.event_time(projected[0]["emitted_at"]) <= published)
        for fence in fences:
            key = (fence["source"], fence["operation_id"], fence["correlation_id"], fence["attempt"])
            require(key not in seen_attempts)
            seen_attempts.add(key)
    return value


def prefix(value, cursor):
    require(type(cursor) is int and 0 <= cursor <= len(value["rows"]))
    return hashlib.sha256(b"quietmesh.notification.eligible-prefix.v1\0"
                          + core.encode([value["source"], value["stream"], value["rows"][:cursor]])
                          .encode("utf-8")).hexdigest()


def candidate(value, current):
    """Select a prospective future-only cutoff; not authorization."""
    validate_snapshot(value, current)
    end = len(value["rows"])
    return {"schema": APPROVAL_SCHEMA, "source": value["source"], "stream": value["stream"],
            "initial_cursor": end, "prefix_sha256": prefix(value, end),
            "cutoff": dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat(),
            "activation_authorized": False}


def validate_candidate(value, approval, current):
    validate_snapshot(value, current)
    require(isinstance(approval, dict) and set(approval) == {"schema", "source", "stream",
                                                             "initial_cursor", "prefix_sha256", "cutoff",
                                                             "activation_authorized"}
            and approval["schema"] == APPROVAL_SCHEMA and approval["activation_authorized"] is True
            and approval["source"] == value["source"] and approval["stream"] == value["stream"]
            and approval["prefix_sha256"] == prefix(value, approval["initial_cursor"])
            and core.event_time(approval["cutoff"]) <= current + 5)


def page_slice(value, after, end, cutoff, current):
    require(type(after) is int and type(end) is int and 0 <= after <= end <= len(value["rows"])
            and end - after <= core.MAX_BATCH_EVENTS)
    items = value["rows"][after:end]
    page = {"schema": sources.SCHEMA, "source": value["source"], "stream": value["stream"],
            "after_cursor": after, "rows": [item["row"] for item in items]}
    projected, _, _, digest = sources.validate_page(page)
    events, _ = receipts.prepare({"schema": receipts.SCHEMA, "receipts": projected}, current, cutoff)
    fences = [item["fence"] for item in items if item["fence"] is not None
              and core.event_time(item["fence"]["occurred_at"]) >= core.event_time(cutoff)]
    fences = sources.paired_fences(events, fences)
    binding = {"prior_prefix": prefix(value, after), "next_prefix": prefix(value, end)}
    return page, fences, binding, sources.fenced_digest(digest, fences, **binding)


def verified_position(events, value, approval, current):
    """Read-only exact durable prefix proof, including the last committed page."""
    validate_candidate(value, approval, current)
    if not events.exists():
        raise TrustHold("source not activated")
    with closing(sqlite3.connect(events.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        stream, initial, cutoff, position, last_after, last_digest = sources.source_row(db, value["source"])
    require((stream, initial, cutoff) == (approval["stream"], approval["initial_cursor"], approval["cutoff"])
            and initial <= position <= len(value["rows"]))
    if last_after is None:
        require(position == initial and last_digest is None)
    else:
        require(initial <= last_after < position)
        _, _, _, expected = page_slice(value, last_after, position, cutoff, current)
        require(expected == last_digest)
    return position, last_digest, cutoff


def admit_verified_snapshot(events, progress_path, value, approval, current, profile="concise"):
    """Admit one exact page only under the trusted caller's shared sender lock."""
    position, last_digest, cutoff = verified_position(events, value, approval, current)
    end = min(position + core.MAX_BATCH_EVENTS, len(value["rows"]))
    while end > position:
        proposed = {"schema": sources.SCHEMA, "source": value["source"], "stream": value["stream"],
                    "after_cursor": position, "rows": [item["row"] for item in value["rows"][position:end]]}
        if len(core.encode(proposed).encode("utf-8")) <= sources.MAX_PAGE_BYTES:
            break
        end -= 1
    require(end > position or position == len(value["rows"]))
    page, fences, binding, _ = page_slice(value, position, end, cutoff, current)
    return sources.admit_page_with_fences(events, progress_path, page, fences, current, profile,
                                           prefix_binding={**binding, "expected_previous": last_digest})
