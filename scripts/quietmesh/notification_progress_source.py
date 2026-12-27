"""Read-only authenticated progress publication contract, never delivery authority.

A separate latest-observation snapshot binds to the current terminal journal
head. Poll/dispatch integration requires an explicit later owner gate.
"""
import math

import notification_core as core
import notification_progress as progress
import notification_progress_state as state
import notification_trusted_source as trusted

SCHEMA = "quietmesh.notification.progress-snapshot.v1"
MAX_ROWS = state.MAX_SCOPES

FIELDS = {"schema", "source", "stream", "published_at", "terminal_cursor",
          "terminal_prefix_sha256", "observations"}


def require(condition):
    if not condition:
        raise trusted.TrustHold("progress snapshot held")


def validate_snapshot(value, terminal, current):
    """Prove coherent terminal head, exact scope identities and bounded freshness."""
    trusted.validate_snapshot(terminal, current)
    require(isinstance(value, dict) and set(value) == FIELDS and value["schema"] == SCHEMA
            and value["source"] == terminal["source"] and value["stream"] == terminal["stream"]
            and type(current) in (int, float) and math.isfinite(current))
    cursor = value["terminal_cursor"]
    require(type(cursor) is int and cursor == len(terminal["rows"])
            and value["terminal_prefix_sha256"] == trusted.prefix(terminal, cursor))
    published = core.event_time(value["published_at"])
    terminal_published = core.event_time(terminal["published_at"])
    require(-5 <= current - published <= progress.MAX_AGE
            and published >= terminal_published - 5)
    items = value["observations"]
    require(isinstance(items, list) and len(items) <= MAX_ROWS
            and len(core.encode(value).encode("utf-8")) + 1 <= trusted.MAX_BYTES)
    fenced = {state.key(item["fence"], state.ATTEMPT_KEYS)
              for item in terminal["rows"] if item["fence"] is not None}
    scopes = set()
    fresh = stale = 0
    for item in items:
        progress.validate(item)
        scope = state.key(item, progress.IDENTITY)
        attempt = state.key(item, state.ATTEMPT_KEYS)
        observed = core.event_time(item["observed_at"])
        emitted = core.event_time(item["emitted_at"])
        require(item["source"] == terminal["source"] and scope not in scopes
                and attempt not in fenced and observed <= emitted <= published
                and current - observed >= -5)
        scopes.add(scope)
        if current - observed <= progress.MAX_AGE:
            fresh += 1
        else:
            stale += 1
    return {"state": "authenticated_contract_review", "source": value["source"], "stream": value["stream"],
            "terminal_cursor": cursor, "terminal_prefix_sha256": value["terminal_prefix_sha256"],
            "publication_age_seconds": max(0, round(current - published)),
            "observations": len(items), "fresh_observations": fresh, "stale_observations": stale,
            "producer_contract_eligible": True, "activation_authorized": False,
            "delivery_eligible": False, "events_enqueued": 0}


def review(root, producer_uid, reader_gid, expected_source, current, trusted_uid=0):
    """Both snapshots from the same fixed OS-authenticated root. No state writes."""
    terminal = trusted.read_snapshot(root, producer_uid, reader_gid, expected_source, current, trusted_uid)
    value = trusted.read_publication(root, producer_uid, reader_gid, "progress.json", trusted_uid)
    return validate_snapshot(value, terminal, current)
