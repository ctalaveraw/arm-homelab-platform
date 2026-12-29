"""Pure, portable alert classification; inventory is not execution progress."""

import math

OUTAGE_SECONDS = 600
RECOVERY_SECONDS = 120
MAX_POLL_GAP = 300
HEADROOM_RECOVERY = 5 * 2**30
KINDS = ("observer_unavailable", "observer_recovered", "capacity_low", "capacity_recovered")


def initial():
    return {
        "version": 1, "observed": None, "since": None, "last_poll": None,
        "outage_announced": False, "capacity_low": None,
        "capacity_announced": False, "blocked": [],
    }


def observe(previous, value, current):
    """Return persisted incident state and currently relevant alert candidates.

    No plan ID, counters, or capacity jitter enter the decision. Missing
    capacity cannot clear a low-water incident. An observation gap restarts
    debounce, but never clears a previously announced incident.
    """
    state = initial() if previous is None else dict(previous)
    if (set(state) != set(initial()) or type(state["version"]) is not int
            or state["version"] != 1 or type(current) not in (int, float)
            or not math.isfinite(current) or current < 0):
        raise ValueError("invalid focus state")
    for key in ("observed", "capacity_low"):
        if state[key] is not None and type(state[key]) is not bool:
            raise ValueError("invalid focus observation")
    for key in ("outage_announced", "capacity_announced"):
        if type(state[key]) is not bool:
            raise ValueError("invalid focus latch")
    for key in ("since", "last_poll"):
        t = state[key]
        if t is not None and (type(t) not in (int, float) or not math.isfinite(t) or t < 0):
            raise ValueError("invalid focus timestamp")
    if (not isinstance(state["blocked"], list)
            or any(k not in KINDS for k in state["blocked"])
            or len(set(state["blocked"])) != len(state["blocked"])):
        raise ValueError("invalid focus exhaustion")
    if value["state"] not in ("observed", "unavailable"):
        raise ValueError("invalid observation")
    observed = value["state"] == "observed"
    prior = state["last_poll"]
    if (state["observed"] != observed or state["since"] is None
            or current < state["since"]
            or (prior is not None and not 0 <= current - prior <= MAX_POLL_GAP)):
        state["since"] = current
    state["observed"] = observed
    elapsed = current - (state["since"] if state["since"] is not None else current)
    # Persist last poll only while debounce actually needs continuity evidence.
    threshold = RECOVERY_SECONDS if observed else OUTAGE_SECONDS
    state["last_poll"] = current if elapsed < threshold else None

    available = value.get("capacity", {}).get("above_buffer_bytes") if observed else None
    if available is not None:
        if type(available) is not int or available < 0:
            raise ValueError("invalid headroom")
        if available == 0:
            state["capacity_low"] = True
        elif available >= HEADROOM_RECOVERY:
            state["capacity_low"] = False
    desired = []
    if observed:
        if state["outage_announced"] and elapsed >= RECOVERY_SECONDS:
            desired.append("observer_recovered")
        if available is not None:
            if state["capacity_low"] is True and not state["capacity_announced"]:
                desired.append("capacity_low")
            if state["capacity_low"] is False and state["capacity_announced"]:
                desired.append("capacity_recovered")
    elif not state["outage_announced"] and elapsed >= OUTAGE_SECONDS:
        desired.append("observer_unavailable")
    # Exhausted incidents cannot rearm merely because an unrelated field
    # changes or capacity is temporarily unknown.
    keep = []
    for k in state["blocked"]:
        if k == "observer_unavailable" and not observed:
            keep.append(k)
        elif k == "observer_recovered" and observed:
            keep.append(k)
        elif k == "capacity_low" and state["capacity_low"] is not False:
            keep.append(k)
        elif k == "capacity_recovered" and state["capacity_low"] is not True:
            keep.append(k)
    state["blocked"] = keep
    return state, [k for k in desired if k not in keep]


def settle(state, kind, accepted):
    """Latch only provider acceptance; exhaustion suppresses same incident."""
    if kind not in KINDS or type(accepted) is not bool:
        raise ValueError("invalid focus settlement")
    state = dict(state)
    if not accepted:
        state["blocked"] = sorted(set(state["blocked"]) | {kind})
        return state
    if kind.startswith("observer_"):
        state["outage_announced"] = kind == "observer_unavailable"
    else:
        state["capacity_announced"] = kind == "capacity_low"
    return state


def presentation(kind):
    messages = {
        "observer_unavailable": (
            "Recovery observations unavailable",
            "No fresh recovery observations for at least 10 minutes. Check observer health; job status is unknown.",
            "warning",
        ),
        "observer_recovered": (
            "Recovery observations restored",
            "Fresh recovery observations have resumed. This does not establish job completion.",
            "info",
        ),
        "capacity_low": (
            "Backup storage above-buffer headroom exhausted",
            "Observed headroom above the configured operational buffer is zero. Review capacity before admitting new work.",
            "warning",
        ),
        "capacity_recovered": (
            "Backup storage headroom recovered",
            "Observed headroom is at least 5 GiB above the configured buffer. No operation is authorized by this observation.",
            "info",
        ),
    }
    title, body, severity = messages[kind]
    return {"title": "QuietMesh · " + title, "body": body, "severity": severity}


def reversed_condition(state, kind):
    """A missing observation is not proof that a capacity incident cleared."""
    return (
        (kind == "observer_unavailable" and state["observed"] is True)
        or (kind == "observer_recovered" and state["observed"] is False)
        or (kind == "capacity_low" and state["capacity_low"] is False)
        or (kind == "capacity_recovered" and state["capacity_low"] is True)
    )
