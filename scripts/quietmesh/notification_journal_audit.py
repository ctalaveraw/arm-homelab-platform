"""Read-only adapter for the current, deliberately ineligible terminal journal.

This is a shadow audit, NOT source activation, receipt normalization or
authorization. The MCP adapter supplies pages from the existing trusted
read interface; this module has no filesystem, network or queue access.
"""

import datetime as dt
import hashlib
import json
import re
from collections import Counter

SCHEMA = "quietmesh.terminal-snapshot.v1"
CHECKPOINT_SCHEMA = "quietmesh.notification.shadow-checkpoint.v1"
PAGE_SIZE = 10
MAX_ROWS = 512
MAX_PAGE_BYTES = 128 * 1024
MAX_PAGES = (MAX_ROWS + PAGE_SIZE - 1) // PAGE_SIZE
FLAGS = ("delivery_eligible", "execution_authorized", "release_authorized")
PAGE_FIELDS = {
    "ok", "canonical_ledger", "schema", "stream", "published_at", "age_seconds",
    "after_cursor", "last_cursor", "total", "truncated", "rows", "live", *FLAGS,
}
ROW_FIELDS = {
    "cursor", "receipt_id", "producer", "operation", "run_id", "work_id", "attempt",
    "origin", "event_at", "observed_at", "outcome", "verification", "credential_cleanup",
    "scratch_cleanup", "evidence_count", "dependency_count", *FLAGS,
}
ORIGINS = ("native", "historical", "synthetic")
OUTCOMES = ("accepted", "held", "failed", "uncertain")
CHECK_FIELDS = ("verification", "credential_cleanup", "scratch_cleanup")
CHECKS = ("pass", "fail", "unknown", "not_applicable")


class AuditHold(ValueError):
    """A projection is unavailable, changed or outside this read-only contract."""


def require(condition):
    if not condition:
        raise AuditHold("invalid or changed terminal journal projection")


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def integer(value, lower, upper):
    return type(value) is int and lower <= value <= upper


def utc(value):
    require(matches(value, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z"))
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise AuditHold("invalid journal timestamp") from exc


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                          allow_nan=False).encode("ascii")
    except (ValueError, TypeError, RecursionError) as exc:
        raise AuditHold("invalid journal projection JSON") from exc


def validate_row(row, expected, published):
    require(isinstance(row, dict) and set(row) == ROW_FIELDS)
    require(type(row["cursor"]) is int and row["cursor"] == expected)
    require(matches(row["receipt_id"], r"[a-f0-9]{64}"))
    for key in ("producer", "operation", "run_id"):
        require(matches(row[key], r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}"))
    require(row["work_id"] is None or matches(row["work_id"], r"[a-f0-9]{64}"))
    require(integer(row["attempt"], 1, 2**31 - 1))
    require(row["origin"] in ORIGINS and row["outcome"] in OUTCOMES)
    observed = utc(row["observed_at"])
    require(observed <= published)
    if row["event_at"] is None:
        require(row["origin"] == "historical")
    else:
        require(utc(row["event_at"]) <= observed)
    require(all(row[key] in CHECKS for key in CHECK_FIELDS))
    require(integer(row["evidence_count"], 1, 64))
    require(integer(row["dependency_count"], 0, min(64, expected - 1)))
    require(all(row[key] is False for key in FLAGS))


def validate_checkpoint(value):
    """A shadow observation baseline, never a production source cursor."""
    require(isinstance(value, dict) and set(value) == {
        "schema", "stream", "published_at", "rows_audited", "projection_sha256",
    })
    require(value["schema"] == CHECKPOINT_SCHEMA)
    require(matches(value["stream"], r"[a-f0-9]{32}"))
    utc(value["published_at"])
    require(integer(value["rows_audited"], 0, MAX_ROWS))
    require(matches(value["projection_sha256"], r"[a-f0-9]{64}"))
    return dict(value)


def checkpoint_from_report(report):
    require(report["state"] == "connected_read_only")
    require(report["delivery_eligible"] is False and report["production_cursor_advanced"] is False)
    require(type(report["events_enqueued"]) is int and report["events_enqueued"] == 0)
    return validate_checkpoint({
        "schema": CHECKPOINT_SCHEMA,
        **{key: report[key] for key in ("stream", "published_at", "rows_audited", "projection_sha256")},
    })


class JournalAudit:
    """One immutable publication per bounded traversal; no retained source cursor."""

    def __init__(self, previous=None):
        self.previous = validate_checkpoint(previous) if previous is not None else None
        self.prefix_verified = False
        self.anchor = None
        self.after = 0
        self.pages = 0
        self.complete = False
        self.receipts = set()
        self.identities = set()
        self.origins = Counter()
        self.outcomes = Counter()
        self.unknown = Counter()
        self.fingerprint = hashlib.sha256(b"quietmesh.notification.journal-audit.v1\0")
        self.age = 0

    def accept(self, page):
        require(not self.complete and self.pages < MAX_PAGES)
        require(isinstance(page, dict) and set(page) == PAGE_FIELDS)
        require(len(canonical(page)) <= MAX_PAGE_BYTES)
        require(page["ok"] is True and page["canonical_ledger"] == "connected_snapshot")
        require(page["schema"] == SCHEMA and matches(page["stream"], r"[a-f0-9]{32}"))
        require(page["live"] is False and all(page[key] is False for key in FLAGS))
        published = utc(page["published_at"])
        require(integer(page["age_seconds"], 0, 2**63 - 1))
        require(integer(page["total"], 0, MAX_ROWS))
        require(type(page["after_cursor"]) is int and page["after_cursor"] == self.after)
        require(self.after <= page["total"])
        rows = page["rows"]
        require(isinstance(rows, list) and len(rows) == min(PAGE_SIZE, page["total"] - self.after))
        end = self.after + len(rows)
        require(type(page["last_cursor"]) is int and page["last_cursor"] == end)
        require(page["truncated"] is (end < page["total"]))
        anchor = (page["stream"], page["published_at"], page["total"])
        require(self.anchor is None or self.anchor == anchor)

        # Validate the entire page before advancing the in-memory audit.
        ids, identities = set(), set()
        for index, row in enumerate(rows, self.after + 1):
            validate_row(row, index, published)
            rid = row["receipt_id"]
            identity = tuple(row[k] for k in ("producer", "operation", "run_id", "work_id", "attempt"))
            require(rid not in self.receipts and rid not in ids)
            require(identity not in self.identities and identity not in identities)
            ids.add(rid)
            identities.add(identity)
        # Compare the historical prefix, not just the new whole-report digest.
        # Work on a copy so a rejected page does not advance the audit.
        fingerprint = self.fingerprint.copy()
        prefix_verified = self.prefix_verified
        if self.anchor is None:
            fingerprint.update(page["stream"].encode("ascii") + b"\0")
            if self.previous is not None:
                previous = self.previous
                require(page["stream"] == previous["stream"])
                require(page["total"] >= previous["rows_audited"])
                require(published >= utc(previous["published_at"]))
                if page["total"] > previous["rows_audited"]:
                    require(published > utc(previous["published_at"]))
        if self.previous is not None and self.after == self.previous["rows_audited"]:
            require(fingerprint.hexdigest() == self.previous["projection_sha256"])
            prefix_verified = True
        for index, row in enumerate(rows, self.after + 1):
            fingerprint.update(canonical(row) + b"\n")
            if self.previous is not None and index == self.previous["rows_audited"]:
                require(fingerprint.hexdigest() == self.previous["projection_sha256"])
                prefix_verified = True
        if end == page["total"] and self.previous is not None:
            require(prefix_verified)
        self.anchor = anchor
        self.fingerprint = fingerprint
        self.prefix_verified = prefix_verified
        self.receipts.update(ids)
        self.identities.update(identities)
        for row in rows:
            self.origins[row["origin"]] += 1
            self.outcomes[row["outcome"]] += 1
            for key in CHECK_FIELDS:
                self.unknown[key] += row[key] == "unknown"
        self.pages += 1
        self.after = end
        self.age = max(self.age, page["age_seconds"])
        self.complete = end == page["total"]

    def report(self):
        require(self.complete and self.anchor is not None)
        stream, published, total = self.anchor
        result = {
            "state": "connected_read_only",
            "stream": stream,
            "published_at": published,
            "snapshot_age_seconds": self.age,
            "rows_audited": total,
            "pages_audited": self.pages,
            "origins": {k: self.origins[k] for k in ORIGINS},
            "reported_outcomes": {k: self.outcomes[k] for k in OUTCOMES},
            "unknown_checks": {k: self.unknown[k] for k in CHECK_FIELDS},
            "projection_sha256": self.fingerprint.hexdigest(),
            "delivery_eligible": False,
            "production_cursor_advanced": False,
            "events_enqueued": 0,
        }
        if self.previous is not None:
            result["shadow_prefix_verified_rows"] = self.previous["rows_audited"]
        return result


async def audit_pages(fetch, previous=None):
    """Fetch only successive fixed-size pages; abort on first inconsistent page."""
    audit = JournalAudit(previous)
    while not audit.complete:
        audit.accept(await fetch(audit.after))
    return audit.report()


def self_test():
    """Isolated two-page synthetic audit and explicit eligibility rejection."""
    stamp = "2026-01-01T00:00:00Z"
    state = JournalAudit()
    flags = dict.fromkeys(FLAGS, False)
    base = {
        "ok": True, "canonical_ledger": "connected_snapshot", "schema": SCHEMA,
        "stream": "a" * 32, "published_at": stamp, "age_seconds": 0,
        "total": 11, "live": False, **flags,
    }
    rows = [
        {"cursor": i, "receipt_id": f"{i:064x}", "producer": "fixture", "operation": "audit",
         "run_id": f"synthetic-{i}", "work_id": None, "attempt": 1,
         "origin": "synthetic", "event_at": stamp, "observed_at": stamp,
         "outcome": "uncertain", "verification": "unknown", "credential_cleanup": "unknown",
         "scratch_cleanup": "unknown", "evidence_count": 1, "dependency_count": 0, **flags}
        for i in range(1, 12)
    ]
    state.accept(dict(base, after_cursor=0, last_cursor=10, truncated=True, rows=rows[:10]))
    state.accept(dict(base, after_cursor=10, last_cursor=11, truncated=False, rows=rows[10:]))
    report = state.report()
    require(report["rows_audited"] == 11 and report["pages_audited"] == 2 and report["events_enqueued"] == 0)
    try:
        JournalAudit().accept(dict(base, after_cursor=0, last_cursor=10, truncated=True,
                                   rows=rows[:10], delivery_eligible=True))
    except AuditHold:
        print("PASS isolated terminal journal shadow audit; 11 synthetic rows, 2 pages, no source activation or delivery")
    else:
        raise AuditHold("unexpected eligible fixture acceptance")
