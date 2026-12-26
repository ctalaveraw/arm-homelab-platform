"""Provider-neutral receipt-to-event bridge.

The input is a *notification-side normalized projection*, not the upstream
workflow receipt format. Its caller must authenticate the source, validate
evidence and redact sensitive content. No network, host, MCP, or job access.
"""

import json
import math
import uuid

import notification_core as core

SCHEMA = "quietmesh.notification.receipt-batch.v1"
MAX_BATCH_BYTES = 128 * 1024
# Stable public namespace; do not rotate across deployments or retries.
EVENT_NAMESPACE = uuid.UUID("24b6ff80-8aa4-4cb7-b787-d8885e07c620")
OUTCOMES = ("accepted", "failed", "held", "uncertain", "action_required")
POSTCONDITIONS = ("verified", "not_applicable", "unknown", "failed")
FIELDS = {
    "receipt_id", "source", "operation_id", "correlation_id", "subject", "service",
    "type", "outcome", "postcondition", "verification", "severity", "summary", "details",
    "action", "occurred_at", "observed_at", "emitted_at", "evidence",
}


def load_batch(raw):
    """Reject duplicate keys, partial envelopes and oversized input."""
    if len(raw) > MAX_BATCH_BYTES:
        raise ValueError("oversized receipt batch")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate receipt JSON key")
            result[key] = value
        return result

    try:
        batch = json.loads(raw, object_pairs_hook=pairs)
    except (TypeError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid receipt JSON") from exc
    validate_batch(batch)
    return batch


def validate_batch(batch):
    if (not isinstance(batch, dict) or set(batch) != {"schema", "receipts"}
            or batch["schema"] != SCHEMA or not isinstance(batch["receipts"], list)
            or len(batch["receipts"]) > core.MAX_BATCH_EVENTS):
        raise ValueError("invalid receipt batch")
    # Also enforce bounds for direct callers that bypass stdin parsing.
    try:
        size = len(core.encode(batch).encode("utf-8"))
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ValueError("invalid receipt JSON") from exc
    if size > MAX_BATCH_BYTES:
        raise ValueError("oversized receipt batch")


def project(receipt):
    """Pure, deterministic mapping. A postcondition hold is not completion."""
    if not isinstance(receipt, dict) or set(receipt) != FIELDS:
        raise ValueError("invalid normalized receipt")
    core.string(receipt["receipt_id"], 256, r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")
    core.string(receipt["source"], 128, r"[a-z][a-z0-9_.-]{0,127}")
    core.string(receipt["summary"], 480)
    outcome, postcondition = receipt["outcome"], receipt["postcondition"]
    if outcome not in OUTCOMES or postcondition not in POSTCONDITIONS:
        raise ValueError("unknown receipt outcome or postcondition")
    if receipt["severity"] not in core.SEVERITIES:
        raise ValueError("unknown receipt severity")
    if receipt["verification"] not in ("reported", "independently_verified"):
        raise ValueError("unknown receipt verification")
    if (not isinstance(receipt["details"], list) or len(receipt["details"]) > 30
            or not isinstance(receipt["evidence"], list) or not 1 <= len(receipt["evidence"]) <= 15):
        raise ValueError("invalid normalized receipt details or evidence")
    action = receipt["action"]
    if action is not None:
        core.string(action, 512)
    details = list(receipt["details"])
    details.append("Postcondition: " + postcondition.replace("_", " "))
    summary = receipt["summary"]
    if outcome == "accepted" and postcondition in ("verified", "not_applicable"):
        kind, state, severity, headline = "terminal", "completed", "info", "Operation accepted"
        summary += (" Required postcondition verified." if postcondition == "verified"
                    else " Postcondition not applicable.")
    elif outcome == "accepted":
        kind, state, severity, headline = "hold", "held", "warning", "Completion held"
        details.append("Producer report: " + summary)
        summary = ("Producer reports acceptance, but the required postcondition is "
                   + ("failed." if postcondition == "failed" else "unverified.")
                   + " Completion is not accepted.")
        action = action or "Review postcondition evidence before dependent work."
    elif outcome == "failed":
        kind, state, severity, headline = "terminal", "failed", "error", "Operation failed"
        action = action or "Review failure evidence before any retry."
    elif outcome in ("held", "uncertain"):
        kind, state, severity, headline = "hold", "held", "warning", "Operation held"
        if outcome == "uncertain":
            headline = "Outcome uncertain"
        action = action or "Reconcile operation evidence before proceeding."
    else:
        kind, state, severity, headline = "action", "action_required", "warning", "Action required"
        if action is None:
            raise ValueError("operator action must be explicit")
    severity = max((severity, receipt["severity"]), key=core.SEVERITIES.index)
    # Identity is based on the immutable producer receipt, not poll time,
    # current wall clock, provider, profile, or operation name alone.
    identity = core.encode([receipt["source"], receipt["receipt_id"]])
    event = {
        "schema": core.SCHEMA, "event_id": str(uuid.uuid5(EVENT_NAMESPACE, identity)),
        **{key: receipt[key] for key in ("source", "operation_id", "correlation_id", "subject",
                                         "service", "type", "verification", "occurred_at",
                                         "observed_at", "emitted_at")},
        "kind": kind, "state": state, "severity": severity, "headline": headline,
        "summary": summary, "details": details, "action": action,
        "action_required": action is not None, "evidence": [
            {"source": receipt["source"], "reference": "receipt:" + receipt["receipt_id"]},
            *receipt["evidence"],
        ],
        "extensions": {"quietmesh.receipt": {"receipt_id": receipt["receipt_id"],
                                            "outcome": outcome, "postcondition": postcondition}},
    }
    core.validate(event)
    return event


def prepare(batch, current, since):
    """Project and validate every receipt, then explicitly gate historical replay.

    since is a fixed activation timestamp chosen by the caller, not a sliding
    freshness threshold. The literal --allow-historical is explicit opt-in.
    Already-admitted events remain deliverable regardless of this cutoff.
    """
    validate_batch(batch)
    if not math.isfinite(current):
        raise ValueError("invalid admission time")
    cutoff = None if since == "--allow-historical" else core.event_time(since)
    if cutoff is not None and cutoff > current + 5:
        raise ValueError("activation cutoff in future")
    events, skipped = [], 0
    for receipt in batch["receipts"]:
        event = project(receipt)
        if core.event_time(event["emitted_at"]) > current + 5:
            raise ValueError("receipt emission in future")
        if cutoff is not None and core.event_time(event["occurred_at"]) < cutoff:
            skipped += 1
        else:
            events.append(event)
    return events, skipped


def admit(path, batch, current, since, profile="concise"):
    events, skipped = prepare(batch, current, since)
    return {**core.enqueue_batch(path, events, current, profile), "historical_skipped": skipped}
