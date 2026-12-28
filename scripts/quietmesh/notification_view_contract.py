"""Strict v1 metadata-only notification snapshot contract (shared with publisher)."""

import json
import re

SCHEMA = "quietmesh.notification.mcp-view.v1"
MAX_ROWS = 8192
MAX_BYTES = 2 * 1024 * 1024
MAX_AGE = 300
STATES = ("pending", "accepted", "exhausted")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PROGRESS_FIELDS = (
    "scopes",
    "pending_scopes",
    "exhausted_scopes",
    "terminal_fences",
    "fenced_pending_scopes",
    "retired_scopes",
)
UNITS = ("publisher", "sampler", "sender")


def require(value):
    if not value:
        raise ValueError("invalid notification observation")


def shape(value, fields):
    require(isinstance(value, dict) and set(value) == set(fields))


def integer(value, maximum=2**63 - 1):
    require(type(value) is int and 0 <= value <= maximum)


def optional_time(value):
    if value is not None:
        integer(value, 253402300799)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def encode(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def validate(doc):
    shape(
        doc,
        (
            "schema",
            "captured_at",
            "ledger",
            "sample",
            "progress",
            "route",
            "archives",
            "units",
        ),
    )
    require(doc["schema"] == SCHEMA)
    integer(doc["captured_at"], 253402300799)
    ledger = doc["ledger"]
    shape(ledger, ("state", "rows", "source_count", "terminal_cursor"))
    require(ledger["state"] in ("observed", "not_initialized", "hold"))
    rows = ledger["rows"]
    require(isinstance(rows, list) and len(rows) <= MAX_ROWS)
    require(ledger["state"] == "observed" or not rows)
    if ledger["state"] == "observed":
        integer(ledger["source_count"], 32)
        if ledger["terminal_cursor"] is not None:
            integer(ledger["terminal_cursor"])
            require(ledger["source_count"] > 0)
    else:
        require(ledger["source_count"] is None and ledger["terminal_cursor"] is None)
    seen = set()
    previous = None
    for row in rows:
        shape(
            row,
            ("event_id", "status", "attempts", "created_at", "accepted_at", "next_at"),
        )
        event_id = row["event_id"]
        require(
            isinstance(event_id, str)
            and UUID.fullmatch(event_id)
            and event_id not in seen
        )
        seen.add(event_id)
        require(row["status"] in STATES)
        integer(row["attempts"], 6)
        integer(row["created_at"], 253402300799)
        integer(row["next_at"], 253402300799)
        optional_time(row["accepted_at"])
        require((row["accepted_at"] is not None) == (row["status"] == "accepted"))
        require(row["accepted_at"] is None or row["accepted_at"] >= row["created_at"])
        key = (-row["created_at"], event_id)
        require(previous is None or previous < key)
        previous = key
    sample = doc["sample"]
    shape(
        sample,
        (
            "state",
            "sampled_at",
            "status_pending",
            "status_exhausted",
            "last_accepted_at",
        ),
    )
    require(sample["state"] in ("observed", "unavailable", "hold", "not_initialized"))
    optional_time(sample["sampled_at"])
    require(sample["state"] != "observed" or sample["sampled_at"] is not None)
    optional_time(sample["last_accepted_at"])
    for key in ("status_pending", "status_exhausted"):
        require(sample[key] is None or type(sample[key]) is bool)
    progress = doc["progress"]
    shape(progress, ("state", *PROGRESS_FIELDS))
    require(
        progress["state"] in ("ready", "review", "legacy", "hold", "not_initialized")
    )
    for key in PROGRESS_FIELDS:
        if progress["state"] in ("hold", "not_initialized"):
            require(progress[key] is None)
        else:
            integer(progress[key], 256)
    route = doc["route"]
    shape(route, ("state", "provider", "generation"))
    require(route["state"] in ("reported", "not_initialized", "hold"))
    if route["state"] == "reported":
        require(route["provider"] in ("gotify", "ntfy", "webhook", "local_log"))
        integer(route["generation"], 2**31 - 1)
        require(route["generation"] >= 1)
    else:
        require(route["provider"] is None and route["generation"] is None)
    archives = doc["archives"]
    shape(archives, ("ledger", "progress", "paired"))
    for entry in archives.values():
        shape(entry, ("state", "entries"))
        require(entry["state"] in ("observed", "not_initialized", "hold"))
        if entry["state"] == "observed":
            integer(entry["entries"], 64)
        else:
            require(entry["entries"] is None)
    units = doc["units"]
    shape(units, UNITS)
    for unit in units.values():
        shape(unit, ("timer", "result"))
        require(unit["timer"] in ("active", "inactive", "failed", "unknown"))
        require(
            unit["result"] in ("success", "exit-code", "timeout", "signal", "unknown")
        )
    return doc


def decode(raw):
    require(0 < len(raw) <= MAX_BYTES)
    return validate(json.loads(raw, object_pairs_hook=unique))
