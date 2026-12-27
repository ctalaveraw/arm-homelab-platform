"""Atomic local source cursor + notification admission.

This is an internal adapter boundary, not an upstream MCP wire contract or
an authenticated reader. Only a future authorized source adapter may call
activate/admit_page after verifying immutable source identity and evidence.
No external input, credentials, filesystem discovery, or network I/O here.
"""

import hashlib
import math
import sqlite3

import notification_core as core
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


def admit_page(path, page, current, profile="concise"):
    """Admit eligible events and checkpoint source progress in one transaction.

    The exact last committed page can be retried after an ambiguous response.
    Older or overlapping pages must be reread from the current cursor.
    A bad row, conflict or capacity error rolls back events AND the cursor.
    """
    if profile not in core.PROFILES or not math.isfinite(current):
        raise ValueError("invalid source admission configuration")
    projected, excluded, end, digest = validate_page(page)
    if not path.exists():
        raise SourceHold("source not activated")
    db = core.connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        source, stream = page["source"], page["stream"]
        stored_stream, _, cutoff, position, last_after, last_digest = source_row(db, source)
        if stream != stored_stream:
            raise SourceHold("source stream conflict")
        after = page["after_cursor"]
        if after != position:
            if after == last_after and end == position and digest == last_digest:
                db.commit()
                return {"cursor": position, "created": 0, "duplicates": 0,
                        "historical_skipped": 0, "excluded": 0, "replayed": True}
            raise SourceHold("source cursor conflict")
        events, skipped = receipts.prepare({"schema": receipts.SCHEMA, "receipts": projected},
                                           current, cutoff)
        prepared = core.prepare_events(events, current, profile)
        result = core.insert_prepared(db, prepared, current, profile)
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
