"""Portable operation-correlated progress previews; no admission or delivery.

A caller must authenticate its producer and own durable per-operation state.
These observations can never establish terminal success or authorization.
"""
import datetime as dt
import json
import math

import notification_core as core
import notification_policy as policy

SCHEMA = "quietmesh.notification.progress-observation.v1"
PREVIEW_SCHEMA = "quietmesh.notification.progress-preview.v1"
MAX_COUNT = 2**63 - 1
MAX_BYTES = 16384
MAX_REQUEST_BYTES = 3 * MAX_BYTES + 4096
MAX_AGE = 300
MIN_RATE_WINDOW = 30
MAX_RATE_WINDOW = 1800
MAX_ETA = 7 * 86400
STATES = ("running", "waiting", "paused", "awaiting_verification")
UNITS = ("bytes", "items")
FIELDS = {
    "schema", "source", "operation_id", "correlation_id", "attempt", "phase", "phase_label",
    "sequence", "service", "subject", "state", "unit", "completed", "total",
    "observed_at", "emitted_at", "evidence",
}
IDENTITY = ("source", "operation_id", "correlation_id", "attempt", "phase", "unit")


def require(condition):
    if not condition:
        raise ValueError("invalid operation progress observation")


def integer(value, minimum=0):
    return type(value) is int and minimum <= value <= MAX_COUNT


def validate(observation):
    """Strict bounded observation schema; validity is not producer trust."""
    require(isinstance(observation, dict) and set(observation) == FIELDS
            and observation["schema"] == SCHEMA)
    for key in ("source", "phase"):
        core.string(observation[key], 128, r"[a-z][a-z0-9_.-]{0,127}")
    for key in ("operation_id", "correlation_id"):
        core.string(observation[key], 256)
    for key in ("service", "subject", "phase_label"):
        core.string(observation[key], 128)
    require(integer(observation["attempt"], 1) and integer(observation["sequence"], 1))
    require(observation["state"] in STATES and observation["unit"] in UNITS)
    completed, total = observation["completed"], observation["total"]
    require(integer(completed) and (total is None or (integer(total, 1) and completed <= total)))
    require(core.event_time(observation["observed_at"]) <= core.event_time(observation["emitted_at"]))
    evidence = observation["evidence"]
    require(isinstance(evidence, list) and 1 <= len(evidence) <= 16)
    for ref in evidence:
        require(isinstance(ref, dict) and set(ref) == {"source", "reference"})
        core.string(ref["source"], 128, r"[a-z][a-z0-9_.-]{0,127}")
        core.string(ref["reference"], 512)
    require(len(core.encode(observation).encode("utf-8")) <= MAX_BYTES)
    return observation


def same_scope(first, second):
    return all(first[key] == second[key] for key in IDENTITY)


def compare(previous, observation):
    """Classify an adjacent or accepted baseline, with no cross-scope arithmetic."""
    if previous is None:
        return "initial"
    if not same_scope(previous, observation):
        return "scope_changed"
    if previous["sequence"] == observation["sequence"]:
        return "replay" if previous == observation else "conflict"
    before, after = (core.event_time(item["observed_at"]) for item in (previous, observation))
    if previous["sequence"] > observation["sequence"] or before >= after:
        return "out_of_order"
    if previous["total"] != observation["total"]:
        return "denominator_changed"
    if previous["completed"] > observation["completed"]:
        return "counter_regressed"
    return "comparable"


def evaluate(observation, previous, accepted, accepted_at, current, delivery_policy="normal",
             minutes=policy.DEFAULT_MINUTES, milestone_percent=0):
    """Preview rates against previous observation and milestones against last acceptance.

    A changed scope or denominator establishes a fresh baseline, not a jump.
    Replays, regressions and conflicting sequences do not recommend delivery.
    The result is a preview; no persistence, provider call or terminal claim.
    """
    validate(observation)
    for baseline in (previous, accepted):
        if baseline is not None:
            validate(baseline)
    require(type(current) in (int, float) and math.isfinite(current))
    require((accepted is None) == (accepted_at is None))
    if accepted is not None:
        require(type(accepted_at) in (int, float) and math.isfinite(accepted_at)
                and core.event_time(accepted["emitted_at"]) - 5 <= accepted_at <= current + 5)
    policy.interval_seconds(minutes)
    policy.validate_milestone(milestone_percent)
    require(delivery_policy in policy.POLICIES)
    observed = core.event_time(observation["observed_at"])
    require(core.event_time(observation["emitted_at"]) <= current + 5)
    age = current - observed
    require(age >= -5)
    adjacent = compare(previous, observation)
    delivery_baseline = compare(accepted, observation)
    completed, total = observation["completed"], observation["total"]
    count_reached = total is not None and completed == total
    result = {
        "schema": PREVIEW_SCHEMA, "observation": observation,
        "observation_age_seconds": max(0, round(age)),
        "adjacent_comparison": adjacent, "accepted_comparison": delivery_baseline,
        "percent_floor": None if total is None else completed * 100 // total,
        "recent_rate_per_second": None, "rate_window_seconds": None, "estimated_remaining_seconds": None,
        "rate_basis": "unavailable", "milestones_crossed": [],
        "count_reached": count_reached, "terminal_confirmed": False,
        "delivery_eligible": False, "decision": "unchanged",
    }
    if age > MAX_AGE:
        result["decision"] = "stale_observation"
        return result
    if any(value in ("conflict", "out_of_order", "counter_regressed") for value in
           (adjacent, delivery_baseline)):
        result["decision"] = "hold_inconsistent_observation"
        return result
    if adjacent == "comparable" and previous["state"] == observation["state"] == "running":
        elapsed = observed - core.event_time(previous["observed_at"])
        delta = completed - previous["completed"]
        if MIN_RATE_WINDOW <= elapsed <= MAX_RATE_WINDOW and delta > 0:
            rate = delta / elapsed
            result.update(recent_rate_per_second=rate, rate_window_seconds=elapsed,
                          rate_basis="observed_sample_delta")
            if total is not None and not count_reached:
                eta = math.ceil((total - completed) / rate)
                if eta <= MAX_ETA:
                    result["estimated_remaining_seconds"] = eta
    if delivery_baseline == "replay":
        return result
    if (delivery_baseline == "comparable" and adjacent not in ("scope_changed", "denominator_changed")
            and total is not None and observation["state"] == "running"):
        result["milestones_crossed"] = policy.crossed_milestones(
            accepted["completed"], completed, total, milestone_percent)
    changed = (delivery_baseline in ("initial", "scope_changed", "denominator_changed")
               or (delivery_baseline == "comparable" and
                   (completed != accepted["completed"] or observation["state"] != accepted["state"])))
    # Paused/waiting/status-only changes are routine; terminal/action events are separate.
    result["decision"] = policy.decision(changed, False, current, accepted_at, delivery_policy, minutes,
                                         bool(result["milestones_crossed"]))
    return result


def format_quantity(value, unit):
    if unit == "items":
        return f"{value:,}" if isinstance(value, int) else f"{value:.2f}"
    for label, scale in (("TiB", 2**40), ("GiB", 2**30), ("MiB", 2**20), ("KiB", 2**10)):
        if value >= scale:
            return f"{value / scale:.2f} {label}"
    return f"{value:.2f} B"


def render_preview(preview, profile="concise"):
    """Human-friendly preview or machine-readable JSON, never a terminal notice."""
    require(profile in core.PROFILES)
    observation = preview["observation"]
    validate(observation)
    completed, unit = observation["completed"], observation["unit"]
    total = observation["total"]
    amount = format_quantity(completed, unit)
    text = (f"{amount} {unit}" if unit == "items" else amount)
    if total is not None:
        text = f"{amount} / {format_quantity(total, unit)}" + (" items" if unit == "items" else "")
        text += f" ({preview['percent_floor']}%)"
    lines = [f"{observation['subject']} — {observation['phase_label']}", text]
    if preview["decision"] == "stale_observation":
        lines.append("Observation is stale; no current progress estimate.")
    elif preview["decision"] == "hold_inconsistent_observation":
        lines.append("Progress observation is inconsistent; review the producer.")
    elif preview["count_reached"]:
        lines.append("Reported count reached; awaiting terminal evidence.")
    elif observation["state"] != "running":
        lines.append(observation["state"].replace("_", " ").capitalize() + ".")
    if preview["recent_rate_per_second"] is not None:
        rate = format_quantity(preview["recent_rate_per_second"], unit)
        lines.append(f"Recent observed rate: {rate}" + (" items/s" if unit == "items" else "/s"))
    if preview["estimated_remaining_seconds"] is not None:
        remaining = max(1, math.ceil(preview["estimated_remaining_seconds"] / 60))
        lines.append(f"Estimated remaining: about {remaining} min (recent rate).")
    if profile in ("detailed", "verbose", "debug"):
        lines.append(f"Observed: {observation['observed_at']}")
        lines.append("Not terminal evidence.")
    if profile in ("verbose", "debug"):
        lines.extend(("", core.encode(preview)))
    return {"title": f"{observation['service']} · Progress",
            "body": core.encode(preview) if profile == "json" else "\n".join(lines),
            "severity": "info"}


def load_request(raw):
    """Bounded preview request; reject duplicate properties even in nested observations."""
    require(0 < len(raw) <= MAX_REQUEST_BYTES)

    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result)
            result[key] = value
        return result

    request = json.loads(raw, object_pairs_hook=pairs)
    require(isinstance(request, dict) and set(request) == {
        "observation", "previous", "accepted", "accepted_at", "delivery_policy",
        "minutes", "milestone_percent",
    })
    return request


def self_test():
    """Deterministic progress previews, with no actual producer or delivery."""
    current = 1798271000

    def stamp(value):
        return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()

    first = {"schema": SCHEMA, "source": "fixture.progress", "operation_id": "fixture-op",
             "correlation_id": "fixture-correlation", "attempt": 1, "phase": "copy",
             "phase_label": "Copying", "sequence": 1, "service": "Fixture",
             "subject": "Synthetic data", "state": "running", "unit": "items",
             "completed": 10, "total": 100, "observed_at": stamp(current - 60),
             "emitted_at": stamp(current - 60),
             "evidence": [{"source": "fixture.progress", "reference": "isolated fixture"}]}
    second = dict(first, completed=30, sequence=2, observed_at=stamp(current), emitted_at=stamp(current))
    report = evaluate(second, first, first, current - 60, current, milestone_percent=10)
    if (report["decision"] != "milestone_eligible" or report["milestones_crossed"] != [20, 30]
            or report["estimated_remaining_seconds"] != 210 or report["delivery_eligible"]
            or report["terminal_confirmed"]):
        raise ValueError("operation progress fixture failed")
    reached = evaluate(dict(second, completed=100), first, first, current - 60, current, milestone_percent=10)
    if (reached["estimated_remaining_seconds"] is not None or reached["terminal_confirmed"]
            or "awaiting terminal evidence" not in render_preview(reached)["body"]):
        raise ValueError("operation progress terminal boundary fixture failed")
    print("PASS isolated operation progress, rate, ETA, milestones and terminal boundary; no delivery attempted")
