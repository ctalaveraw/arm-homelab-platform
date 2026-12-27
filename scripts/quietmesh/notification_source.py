"""Atomic local source cursor + notification admission.

This is an internal adapter boundary, not an upstream MCP wire contract or
an authenticated reader. Only a future authorized source adapter may call
activate/admit_page after verifying immutable source identity and evidence.
No external input, credentials, filesystem discovery, or network I/O here.
"""

import hashlib
import math
import sqlite3
from contextlib import closing

import notification_core as core
import notification_progress_state as progress_state
import notification_receipts as receipts

SCHEMA = "quietmesh.notification.source-page.v1"
MAX_SOURCES = 32
MAX_CURSOR = 2**63 - 1
MAX_PAGE_BYTES = 128 * 1024


class SourceHold(ValueError):
    """Unknown stream, noncontiguous page or conflicting replay."""


def identity(source, stream):
    core.string(source, 128, r"[a-z][a-z0-9_.-]{0,127}")
    core.string(stream, 128, r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def cursor(value):
    if type(value) is not int or not 0 <= value <= MAX_CURSOR:
        raise ValueError("invalid source cursor")
    return value


def has_table(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_sources'"
    ).fetchone() is not None


def source_row(db, source):
    if not has_table(db):
        raise SourceHold("source not activated")
    row = db.execute(
        """SELECT stream,initial_cursor,cutoff,current_cursor,last_after,last_digest
           FROM notification_sources WHERE source=?""", (source,)
    ).fetchone()
    if row is None:
        raise SourceHold("source not activated")
    return row


def activate(path, source, stream, after, cutoff, current):
    """Explicit initial trust decision; immutable stream, cursor and cutoff.

    No reset or automatic activation from the observed source head. A
    future authorized provisioner must choose the exact initial cursor and
    fixed occurrence cutoff from trusted source evidence.
    """
    identity(source, stream)
    cursor(after)
    if not math.isfinite(current) or core.event_time(cutoff) > current + 5:
        raise ValueError("invalid source activation time")
    db = core.connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS notification_sources (
            source TEXT PRIMARY KEY, stream TEXT NOT NULL,
            initial_cursor INTEGER NOT NULL, cutoff TEXT NOT NULL,
            current_cursor INTEGER NOT NULL, last_after INTEGER,
            last_digest TEXT
        )""")
        row = db.execute(
            "SELECT stream,initial_cursor,cutoff FROM notification_sources WHERE source=?",
            (source,),
        ).fetchone()
        if row is not None:
            if row != (stream, after, cutoff):
                raise SourceHold("source activation conflict")
            db.commit()
            return False
        if db.execute("SELECT count(*) FROM notification_sources").fetchone()[0] >= MAX_SOURCES:
            raise SourceHold("source limit reached")
        db.execute("INSERT INTO notification_sources VALUES (?,?,?,?,?,NULL,NULL)",
                   (source, stream, after, cutoff, after))
        db.commit()
        return True
    finally:
        db.close()


def validate_page(page):
    """Normalize a contiguous local page; unknown/ineligible native rows hold.

    Only immutable historical/synthetic rows may be explicitly excluded.
    A native row with unknown eligibility must remain before the cursor.
    """
    if (not isinstance(page, dict)
            or set(page) != {"schema", "source", "stream", "after_cursor", "rows"}
            or page["schema"] != SCHEMA):
        raise ValueError("invalid source page")
    identity(page["source"], page["stream"])
    after = cursor(page["after_cursor"])
    rows = page["rows"]
    if (not isinstance(rows, list) or len(rows) > core.MAX_BATCH_EVENTS
            or after + len(rows) > MAX_CURSOR):
        raise ValueError("invalid source page size")
    try:
        canonical = core.encode(page).encode("utf-8")
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ValueError("invalid source page JSON") from exc
    if len(canonical) > MAX_PAGE_BYTES:
        raise ValueError("oversized source page")
    projected, excluded = [], 0
    for expected, row in enumerate(rows, after + 1):
        if not isinstance(row, dict) or cursor(row.get("cursor")) != expected:
            raise SourceHold("noncontiguous source page")
        if row.get("origin") == "native" and row.get("delivery_eligible") is True:
            if set(row) != {"cursor", "origin", "delivery_eligible", "receipt"}:
                raise ValueError("invalid eligible source row")
            projected.append(row["receipt"])
        elif row.get("origin") in ("historical", "synthetic") and row.get("delivery_eligible") is False:
            if set(row) != {"cursor", "origin", "delivery_eligible", "receipt_id"}:
                raise ValueError("invalid excluded source row")
            core.string(row["receipt_id"], 256, r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")
            excluded += 1
        else:
            raise SourceHold("source row eligibility unresolved")
    digest = hashlib.sha256(b"quietmesh.notification.source-page.v1\0" + canonical).hexdigest()
    return projected, excluded, after + len(rows), digest


def paired_fences(events, fences):
    """Match each eligible terminal event to exactly one explicit attempt fence.

    The caller, not these structural checks, authenticates and binds the
    attempt number. A held/uncertain/action event is never a terminal fence.
    """
    terminal = {}
    for event in events:
        if event["kind"] == "terminal":
            receipt_id = event["extensions"]["quietmesh.receipt"]["receipt_id"]
            identity_key = (event["source"], receipt_id)
            if identity_key in terminal:
                raise SourceHold("duplicate terminal receipt in page")
            terminal[identity_key] = event
    if not isinstance(fences, list) or len(fences) != len(terminal):
        raise SourceHold("exact terminal fence coverage required")
    seen = set()
    for fence in fences:
        progress_state.validate_fence(fence)
        identity_key = (fence["source"], fence["receipt_id"])
        event = terminal.get(identity_key)
        if (event is None or identity_key in seen or fence["outcome"] != event["state"]
                or any(fence[name] != event[name] for name in
                       ("source", "operation_id", "correlation_id", "occurred_at"))):
            raise SourceHold("terminal fence does not match event")
        seen.add(identity_key)
    return sorted(fences, key=lambda item: (item["source"], item["receipt_id"]))


def event_fence(event):
    """Reconstruct the exact paired fence from a persisted terminal event."""
    marker = event.get("extensions", {}).get("quietmesh.terminal_fence")
    if marker is None:
        return None
    if not isinstance(marker, dict) or set(marker) != {"attempt"} or event["kind"] != "terminal":
        raise SourceHold("invalid paired terminal event marker")
    receipt = event["extensions"]["quietmesh.receipt"]
    fence = {name: event[name] for name in ("source", "operation_id", "correlation_id", "occurred_at")}
    fence.update(attempt=marker["attempt"], receipt_id=receipt["receipt_id"], outcome=event["state"])
    return progress_state.validate_fence(fence)


def mark_paired_events(events, fences):
    by_receipt = {(item["source"], item["receipt_id"]): item for item in fences}
    for event in events:
        if event["kind"] == "terminal":
            identity_key = (event["source"], event["extensions"]["quietmesh.receipt"]["receipt_id"])
            event["extensions"]["quietmesh.terminal_fence"] = {"attempt": by_receipt[identity_key]["attempt"]}
            if event_fence(event) != by_receipt[identity_key]:
                raise SourceHold("paired event marker mismatch")


def attach_progress(db, path, progress_path):
    """Only adjacent private rollback-journal databases, never WAL or memory."""
    if (path.resolve() != path or progress_path.resolve() != progress_path
            or path.parent != progress_path.parent or path == progress_path):
        raise SourceHold("paired ledger paths must be distinct and canonical")
    progress_state.private_file(path)
    # Initialize or validate the progress schema before attaching; no receipt
    # or cursor is written by this setup. Refuse non-default journal modes.
    if db.execute("PRAGMA main.journal_mode").fetchone()[0] != "delete":
        raise SourceHold("event ledger requires rollback journal")
    if progress_path.exists():
        progress_state.private_file(progress_path)
    with closing(progress_state.connect(progress_path)) as progress_db:
        if progress_db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise SourceHold("progress ledger requires rollback journal")
    if path.stat().st_dev != progress_path.stat().st_dev:
        raise SourceHold("paired ledgers must share one filesystem")
    db.execute("ATTACH DATABASE ? AS progress", (str(progress_path),))
    db.execute("PRAGMA progress.synchronous=FULL")
    if (db.execute("PRAGMA main.journal_mode").fetchone()[0] != "delete"
            or db.execute("PRAGMA progress.journal_mode").fetchone()[0] != "delete"
            or db.execute("PRAGMA main.synchronous").fetchone()[0] != 2
            or db.execute("PRAGMA progress.synchronous").fetchone()[0] != 2):
        raise SourceHold("paired ledgers require durable rollback journals")


def admit_page(path, page, current, profile="concise"):
    """Existing atomic cursor + event admission, without progress integration."""
    return _admit_page(path, page, current, profile)


def admit_page_with_fences(path, progress_path, page, fences, current, profile="concise", *, prefix_binding=None):
    """Dormant trusted-adapter boundary; caller must hold the common sender lock.

    One attached SQLite rollback-journal transaction commits event admission,
    cursor and terminal fences together on the same trusted local filesystem.
    Exact replay binds the explicit attempt fences as well as the source page.
    No live producer or activation is established here.
    """
    if not isinstance(fences, list) or len(fences) > core.MAX_BATCH_EVENTS:
        raise SourceHold("invalid fence batch")
    for fence in fences:
        progress_state.validate_fence(fence)
    if not path.exists() or path.resolve() != path:
        raise SourceHold("source ledger unavailable or noncanonical")
    progress_state.private_file(path)
    return _admit_page(path, page, current, profile, progress_path=progress_path, fences=fences,
                       prefix_binding=prefix_binding)


def fenced_digest(digest, fences, prior_prefix=None, next_prefix=None):
    base = hashlib.sha256(b"quietmesh.notification.fenced-page.v1\0"
                          + core.encode([digest, fences]).encode("utf-8")).hexdigest()
    if prior_prefix is None and next_prefix is None:
        return base
    for value in (prior_prefix, next_prefix):
        core.string(value, 64, r"[0-9a-f]{64}")
    return hashlib.sha256(b"quietmesh.notification.prefix-page.v1\0"
                          + core.encode([base, prior_prefix, next_prefix]).encode("utf-8")).hexdigest()


def _admit_page(path, page, current, profile, *, progress_path=None, fences=None, prefix_binding=None):
    if profile not in core.PROFILES or not math.isfinite(current):
        raise ValueError("invalid source admission configuration")
    projected, excluded, end, digest = validate_page(page)
    if not path.exists():
        raise SourceHold("source not activated")
    db = core.connect(path)
    try:
        if fences:
            attach_progress(db, path, progress_path)
        db.execute("BEGIN IMMEDIATE")
        source, stream = page["source"], page["stream"]
        stored_stream, _, cutoff, position, last_after, last_digest = source_row(db, source)
        if stream != stored_stream:
            raise SourceHold("source stream conflict")
        events, skipped = receipts.prepare({"schema": receipts.SCHEMA, "receipts": projected},
                                           current, cutoff)
        if fences is not None:
            fences = paired_fences(events, fences)
            mark_paired_events(events, fences)
            if prefix_binding is None:
                digest = fenced_digest(digest, fences)
            else:
                if set(prefix_binding) != {"prior_prefix", "next_prefix", "expected_previous"}:
                    raise SourceHold("invalid prefix binding")
                digest = fenced_digest(digest, fences, prefix_binding["prior_prefix"], prefix_binding["next_prefix"])
                if page["after_cursor"] == position and last_digest != prefix_binding["expected_previous"]:
                    raise SourceHold("source previous prefix binding changed")
        after = page["after_cursor"]
        if after != position:
            if after == last_after and end == position and digest == last_digest:
                # Revalidate exact fences even after a restore/replay; a missing
                # fence is a hold, not permission to silently recreate history.
                for fence in fences or ():
                    if progress_state.fence_in_transaction(db, fence, current, "progress"):
                        raise SourceHold("committed terminal fence missing")
                db.commit()
                return {"cursor": position, "created": 0, "duplicates": 0,
                        "historical_skipped": 0, "excluded": 0, "replayed": True}
            raise SourceHold("source cursor conflict")
        prepared = core.prepare_events(events, current, profile)
        result = core.insert_prepared(db, prepared, current, profile)
        for fence in fences or ():
            progress_state.fence_in_transaction(db, fence, current, "progress")
        if end != position:
            updated = db.execute(
                """UPDATE notification_sources SET current_cursor=?,last_after=?,last_digest=?
                   WHERE source=? AND stream=? AND current_cursor=?""",
                (end, after, digest, source, stream, position),
            )
            if updated.rowcount != 1:
                raise SourceHold("source cursor changed")
        db.commit()
        return {**result, "cursor": end, "historical_skipped": skipped,
                "excluded": excluded, "replayed": False}
    finally:
        db.close()


def inspect_source(path, source):
    """Read only; no raw receipt contents or delivery credentials."""
    core.string(source, 128, r"[a-z][a-z0-9_.-]{0,127}")
    if not path.exists():
        raise SourceHold("source not activated")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        stream, initial, cutoff, position, _, _ = source_row(db, source)
        return {"source": source, "stream": stream, "initial_cursor": initial,
                "cutoff": cutoff, "cursor": position}
    finally:
        db.close()


def inspect_all(path):
    """Local cursor inventory only; no claim of upstream freshness or trust."""
    result = {"state": "not_activated", "count": 0, "cursors": [],
              "upstream_freshness": "not_checked"}
    if not path.exists():
        return result
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        db.execute("BEGIN")
        if not has_table(db):
            return result
        rows = db.execute(
            "SELECT source,initial_cursor,current_cursor FROM notification_sources ORDER BY source LIMIT ?",
            (MAX_SOURCES + 1,)).fetchall()
        if len(rows) > MAX_SOURCES:
            raise SourceHold("source inventory exceeds limit")
        return {**result, "state": "activated" if rows else "not_activated", "count": len(rows),
                "cursors": [{"source": name, "initial": initial, "current": current}
                            for name, initial, current in rows]}
    finally:
        db.close()
