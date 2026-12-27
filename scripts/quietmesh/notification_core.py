"""Portable, local-first delivery of explicit urgent events.

No provider, host, application, scheduler or MCP dependencies. Callers authenticate
producers and validate evidence before enqueueing; validation here is structural.
"""

import datetime as dt
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Callable

from notification_provider import SEVERITIES, Presentation, require_acceptance

SCHEMA = "quietmesh.notification.v2"
MAX_EVENT_BYTES = 16384
MAX_EVENTS = 4096  # Active pending + exhausted budget.
MAX_RETAINED_EVENTS = 8192  # All rows; no deletion or ID retirement.
RETENTION_REVIEW_SECONDS = 30 * 86400
MAX_BATCH_EVENTS = 32
MAX_ATTEMPTS = 6
MAX_BURST_EVENTS = 4
BURST_START_WINDOW_SECONDS = 15


class EventConflict(ValueError):
    """A producer reused an ID with different content."""


class LedgerFull(ValueError):
    """A bounded ledger must be maintained before further admission."""


class HistoryFull(LedgerFull):
    """Full exact retained history; never purge IDs to make room."""

PROFILES = ("concise", "detailed", "verbose", "json", "debug")
REQUIRED = {
    "schema", "event_id", "operation_id", "correlation_id", "source", "subject",
    "service", "type", "kind", "state", "verification", "severity", "headline",
    "summary", "details", "action_required", "action", "occurred_at", "observed_at",
    "emitted_at", "evidence",
}
STATES = {"terminal": ("completed", "failed"), "hold": ("held",),
          "action": ("action_required",)}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def string(value, limit, pattern=None):
    if (not isinstance(value, str) or not 1 <= len(value) <= limit
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)
            or (pattern is not None and not re.fullmatch(pattern, value))):
        raise ValueError("invalid event text")


def event_time(value):
    string(value, 64, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})")
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def validate(event):
    """Validate the strict v2 urgent-event subset; never prove evidence itself."""
    if (not isinstance(event, dict) or not REQUIRED <= event.keys()
            or event.keys() - REQUIRED - {"extensions"} or event["schema"] != SCHEMA):
        raise ValueError("invalid event envelope")
    string(event["event_id"], 36, r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    if str(uuid.UUID(event["event_id"])) != event["event_id"]:
        raise ValueError("invalid event ID")
    for key in ("source", "type"):
        string(event[key], 128, r"[a-z][a-z0-9_.-]{0,127}")
    for key in ("operation_id", "correlation_id", "subject"):
        string(event[key], 256)
    for key in ("service", "headline"):
        string(event[key], 128)
    string(event["summary"], 1024)
    if (not isinstance(event["kind"], str) or event["kind"] not in STATES
            or event["state"] not in STATES[event["kind"]]
            or event["verification"] not in ("reported", "independently_verified")
            or event["severity"] not in SEVERITIES):
        raise ValueError("invalid event semantics")
    if type(event["action_required"]) is not bool:
        raise ValueError("invalid action flag")
    if event["action_required"] or event["action"] is not None:
        string(event["action"], 512)
    if event["kind"] in ("hold", "action") and not event["action_required"]:
        raise ValueError("hold/action requires operator instruction")
    if event["state"] in ("failed", "held") and event["severity"] not in ("warning", "error", "critical"):
        raise ValueError("failure/hold requires warning or higher")
    details = event["details"]
    if not isinstance(details, list) or len(details) > 32:
        raise ValueError("invalid event details")
    for detail in details:
        string(detail, 512)
    occurred, observed, emitted = (event_time(event[k]) for k in
                                  ("occurred_at", "observed_at", "emitted_at"))
    if not occurred <= observed <= emitted:
        raise ValueError("invalid event chronology")
    evidence = event["evidence"]
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 16:
        raise ValueError("urgent events require evidence")
    for ref in evidence:
        if not isinstance(ref, dict) or set(ref) != {"source", "reference"}:
            raise ValueError("invalid evidence reference")
        string(ref["source"], 128, r"[a-z][a-z0-9_.-]{0,127}")
        string(ref["reference"], 512)
    extensions = event.get("extensions", {})
    if not isinstance(extensions, dict) or len(extensions) > 16:
        raise ValueError("invalid extensions")
    for key, value in extensions.items():
        string(key, 128, r"[a-z][a-z0-9_-]*(\.[a-z0-9_-]+)+")
        if not isinstance(value, dict) or len(value) > 64:
            raise ValueError("invalid extension")
    try:
        canonical = encode(event)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("invalid event JSON") from exc
    if len(canonical.encode("utf-8")) > MAX_EVENT_BYTES:
        raise ValueError("oversized event")
    return canonical


def load_event(raw):
    if len(raw) > MAX_EVENT_BYTES:
        raise ValueError("oversized event")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        result = json.loads(raw, object_pairs_hook=pairs)
        validate(result)
    except (TypeError, RecursionError, UnicodeError) as exc:
        raise ValueError("invalid event JSON") from exc
    return result


def render(event, profile="concise") -> Presentation:
    """Provider-neutral human/machine presentation, not a provider payload."""
    validate(event)
    if profile not in PROFILES:
        raise ValueError("invalid event profile")
    title = f"{event['service']} · {event['headline']}"
    lines = [event["summary"], f"Operation: {event['operation_id']}",
             f"Evidence: {event['verification'].replace('_', ' ')}",
             f"Occurred: {event['occurred_at']}"]
    if event["action"]:
        lines.append(("Action required: " if event["action_required"] else "Next: ") + event["action"])
    if profile in ("detailed", "verbose", "debug"):
        lines.extend(event["details"])
        lines.append(f"Observed: {event['observed_at']}")
    if profile in ("verbose", "debug"):
        lines.extend(("", encode(event)))
    body = encode(event) if profile == "json" else "\n".join(lines)
    return {"title": title, "body": body, "severity": event["severity"]}


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, event TEXT NOT NULL, profile TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','accepted','exhausted')),
            attempts INTEGER NOT NULL, next_at REAL NOT NULL,
            created_at REAL NOT NULL, accepted_at REAL, priority INTEGER NOT NULL
        )""")
        db.commit()
    except Exception:
        db.close()
        raise
    return db


def prepare_events(events, current, profile):
    """Validate the entire bounded batch before beginning a transaction."""
    if (not isinstance(events, list) or len(events) > MAX_BATCH_EVENTS
            or profile not in PROFILES or not math.isfinite(current)):
        raise ValueError("invalid queue batch")
    prepared = []
    for event in events:
        canonical = validate(event)
        if event_time(event["emitted_at"]) > current + 5:
            raise ValueError("event emission in the future")
        prepared.append((event, canonical))
    return prepared


def insert_prepared(db, prepared, current, profile):
    """Internal transaction primitive; caller owns the write lock and commit."""
    if not db.in_transaction:
        raise ValueError("queue insertion requires transaction")
    result = {"created": 0, "duplicates": 0}
    total, active = db.execute(
        "SELECT count(*), count(CASE WHEN status!='accepted' THEN 1 END) FROM events"
    ).fetchone()
    for event, canonical in prepared:
        existing = db.execute("SELECT event FROM events WHERE id=?", (event["event_id"],)).fetchone()
        if existing:
            if existing[0] != canonical:
                raise EventConflict("event ID conflict")
            result["duplicates"] += 1
            continue
        if total >= MAX_RETAINED_EVENTS:
            raise HistoryFull("retained history full")
        if active >= MAX_EVENTS:
            raise LedgerFull("active event ledger full")
        db.execute("INSERT INTO events VALUES (?,?,?,'pending',0,?,?,NULL,?)",
                   (event["event_id"], canonical, profile, current, current,
                    SEVERITIES.index(event["severity"])))
        total += 1
        active += 1
        result["created"] += 1
    return result


def enqueue_batch(path, events, current, profile="concise"):
    """Validate before writing; atomically admit the bounded batch or none."""
    prepared = prepare_events(events, current, profile)
    if not prepared:
        return {"created": 0, "duplicates": 0}
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        result = insert_prepared(db, prepared, current, profile)
        db.commit()
        return result
    finally:
        db.close()


def enqueue(path, event, current, profile="concise"):
    """Compatibility API: idempotent single-event admission."""
    return enqueue_batch(path, [event], current, profile)["created"] == 1


def dispatch_one(path, current, send: Callable[[Presentation], None]):
    """Process one eligible event. One scheduler-owned sender only.

    Provider acceptance is not device receipt. Crash after provider acceptance
    and before SQLite commit can cause repeat delivery. Exhaustion is retained.
    """
    if not path.exists():
        return "empty"
    db = connect(path)
    try:
        row = db.execute(
            """SELECT id,event,profile,attempts FROM events
               WHERE status='pending' AND next_at<=?
               ORDER BY priority DESC,next_at,created_at,id LIMIT 1""", (current,)).fetchone()
        if not row:
            return "waiting" if db.execute(
                "SELECT 1 FROM events WHERE status='pending' LIMIT 1").fetchone() else "empty"
        event_id, canonical, profile, prior_attempts = row
        event = load_event(canonical.encode("utf-8"))
        presentation = render(event, profile)
        attempts = prior_attempts + 1
        # Persist the attempt *before* network I/O. An interrupted attempt is
        # ambiguous and can be retried after backoff, never assumed accepted.
        status = "exhausted" if attempts >= MAX_ATTEMPTS else "pending"
        db.execute("UPDATE events SET attempts=?,status=?,next_at=? WHERE id=?",
                   (attempts, status, current + min(900, 60 * 2 ** (attempts - 1)), event_id))
        db.commit()
        require_acceptance(send(presentation))
        db.execute("UPDATE events SET status='accepted',accepted_at=? WHERE id=?", (current, event_id))
        db.commit()
        return "accepted"
    finally:
        db.close()


def dispatch_burst(path, send: Callable[[Presentation], None], wall_clock, monotonic_clock):
    """Drain a small urgent burst without sleeping or retrying a failed send.

    Each acceptance is committed independently. The monotonic window limits
    starting additional attempts, not an already-running provider call.
    An exception stops this tick; prior acceptances remain committed.
    """
    deadline = monotonic_clock() + BURST_START_WINDOW_SECONDS
    accepted = 0
    while accepted < MAX_BURST_EVENTS:
        if accepted and monotonic_clock() >= deadline:
            return {"accepted": accepted, "stop": "time_budget"}
        outcome = dispatch_one(path, wall_clock(), send)
        if outcome != "accepted":
            return {"accepted": accepted, "stop": outcome}
        accepted += 1
    return {"accepted": accepted, "stop": "event_limit"}


def retry_exhausted(path, event_id, current):
    """Explicit operator recovery after repairing delivery; preserve event ID."""
    string(event_id, 36, r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    if not path.exists():
        raise ValueError("no event ledger")
    db = connect(path)
    try:
        updated = db.execute(
            "UPDATE events SET status='pending',attempts=0,next_at=? WHERE id=? AND status='exhausted'",
            (current, event_id))
        if updated.rowcount != 1:
            raise ValueError("event is not exhausted")
        db.commit()
    finally:
        db.close()


def inspect(path, current=None):
    """Read-only, bounded counters; never return event bodies or references."""
    if current is not None and not math.isfinite(current):
        raise ValueError("invalid inspection time")
    health = {"ready": 0, "waiting": 0, "oldest_pending_age_seconds": None,
              "next_eligible_in_seconds": None, "ledger_capacity": MAX_EVENTS,
              "ledger_remaining": min(MAX_EVENTS, MAX_RETAINED_EVENTS),
              "active_remaining": MAX_EVENTS, "retained_capacity": MAX_RETAINED_EVENTS,
              "retained_remaining": MAX_RETAINED_EVENTS, "retention_review": "normal",
              "accepted_older_than_30d": 0, "oldest_accepted_age_seconds": None,
              "last_provider_acceptance_age_seconds": None}
    if not path.exists():
        result = {"pending": 0, "accepted": 0, "exhausted": 0, "initialized": False}
        return {**result, **health} if current is not None else result
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        db.execute("BEGIN")
        counts = dict(db.execute("SELECT status,count(*) FROM events GROUP BY status"))
        exhausted = db.execute("SELECT id FROM events WHERE status='exhausted' ORDER BY created_at LIMIT 20")
        result = {**{k: counts.get(k, 0) for k in ("pending", "accepted", "exhausted")},
                  "initialized": True, "exhausted_event_ids": [row[0] for row in exhausted]}
        if current is None:
            return result
        ready, oldest, next_at = db.execute(
            """SELECT count(CASE WHEN next_at<=? THEN 1 END),min(created_at),min(next_at)
               FROM events WHERE status='pending'""", (current,)).fetchone()
        accepted_at, oldest_accepted, aged = db.execute(
            """SELECT max(accepted_at),min(accepted_at),
                      count(CASE WHEN accepted_at<=? THEN 1 END)
               FROM events WHERE status='accepted'""",
            (current - RETENTION_REVIEW_SECONDS,)).fetchone()
        active_remaining = max(0, MAX_EVENTS - result["pending"] - result["exhausted"])
        retained_remaining = max(0, MAX_RETAINED_EVENTS - sum(counts.values()))
        health.update(
            ready=ready, waiting=result["pending"] - ready,
            oldest_pending_age_seconds=None if oldest is None else round(current - oldest),
            next_eligible_in_seconds=None if next_at is None else max(0, math.ceil(next_at - current)),
            ledger_remaining=min(active_remaining, retained_remaining),
            active_remaining=active_remaining,
            retained_remaining=retained_remaining,
            retention_review=("full" if retained_remaining == 0 else
                              "review" if retained_remaining * 4 <= MAX_RETAINED_EVENTS else "normal"),
            accepted_older_than_30d=aged,
            oldest_accepted_age_seconds=None if oldest_accepted is None else round(current - oldest_accepted),
            last_provider_acceptance_age_seconds=None if accepted_at is None else round(current - accepted_at),
        )
        return {**result, **health}
    finally:
        db.close()
