"""Provider-neutral cadence policy for coalescible observations only.

Explicit terminal, hold and action events belong to the durable event ledger,
not this replaceable sampled-state path. Producers classify meaningful change
and important transitions; this module never infers operation completion.
"""

import math

POLICIES = ("normal", "quiet", "debug", "focused")
DEFAULT_MINUTES = 15
MAX_STATUS_ATTEMPTS = 6
MILESTONE_STEPS = (0, 10, 25, 50)
DEFAULT_MILESTONE_PERCENT = 0


def interval_seconds(minutes):
    if type(minutes) is not int or not 15 <= minutes <= 30:
        raise ValueError("progress interval must be an integer from 15 to 30 minutes")
    return minutes * 60


def validate_milestone(step):
    if type(step) is not int or step not in MILESTONE_STEPS:
        raise ValueError("milestone percent must be 0, 10, 25 or 50")
    return step


def crossed_milestones(previous, current, total, step):
    """Forward percentage crossings over a stable caller-validated scope."""
    validate_milestone(step)
    if (not step or any(type(n) is not int for n in (previous, current, total))
            or not 0 <= previous < current <= total or total <= 0):
        return []
    return [percent for percent in range(step, 101, step)
            if previous * 100 < percent * total <= current * 100]


def decision(changed, important, current, last_sent_at, policy, minutes=DEFAULT_MINUTES, milestone=False):
    interval = interval_seconds(minutes)
    if policy not in POLICIES:
        raise ValueError("unknown notification policy")
    if not math.isfinite(current) or (last_sent_at is not None and not math.isfinite(last_sent_at)):
        raise ValueError("invalid cadence time")
    if important:
        return "immediate"
    if not changed:
        return "unchanged"
    if policy == "quiet":
        return "routine_suppressed"
    if milestone:
        return "milestone_eligible"
    if policy == "debug" or last_sent_at is None or current - last_sent_at >= interval:
        return "routine_eligible"
    return "routine_suppressed"


def pending_decision(important, stale, superseded, policy):
    """Keep important sampled transitions; replace only routine observations."""
    if policy not in POLICIES:
        raise ValueError("unknown notification policy")
    if important:
        return "retry_pending"
    if stale:
        return "discard_expired"
    if superseded:
        return "discard_superseded"
    if policy == "quiet":
        return "discard_quiet"
    return "retry_pending"


def retry_metadata(pending):
    """Legacy pending entries start at zero; malformed new state fails closed."""
    attempts = pending.get("attempts", 0)
    next_at = pending.get("next_at", 0)
    if (type(attempts) is not int or not 0 <= attempts <= MAX_STATUS_ATTEMPTS
            or type(next_at) not in (int, float) or not math.isfinite(next_at) or next_at < 0):
        raise ValueError("invalid sampled retry metadata")
    if ("attempts" in pending) != ("next_at" in pending):
        raise ValueError("incomplete sampled retry metadata")
    return attempts, next_at


def retry_decision(pending, current):
    attempts, next_at = retry_metadata(pending)
    if attempts >= MAX_STATUS_ATTEMPTS:
        return "exhausted"
    return "waiting" if current < next_at else "ready"


def record_attempt(pending, current):
    """Persist the returned metadata before attempting provider I/O."""
    if retry_decision(pending, current) != "ready":
        raise ValueError("sampled retry not eligible")
    attempts = retry_metadata(pending)[0] + 1
    return {"attempts": attempts, "next_at": current + min(900, 60 * 2 ** (attempts - 1))}


def self_test():
    """Deterministic offline policy fixture; no files or provider calls."""
    assert decision(True, False, 1799, 0, "normal", 30) == "routine_suppressed"
    assert decision(True, False, 1800, 0, "normal", 30) == "routine_eligible"
    assert decision(True, True, 1, 0, "quiet") == "immediate"
    assert pending_decision(False, False, True, "normal") == "discard_superseded"
    assert pending_decision(False, False, False, "quiet") == "discard_quiet"
    assert pending_decision(True, True, True, "quiet") == "retry_pending"
    pending = record_attempt({}, 100)
    if retry_decision(pending, 159) != "waiting" or retry_decision(pending, 160) != "ready":
        raise ValueError("sampled retry fixture failed")
    print("PASS isolated cadence and pending policy fixture; no delivery attempted")
    print("PASS sampled retry boundary fixture; no delivery attempted")
    import notification_focus as focus
    state = None
    for t in range(0, 601, 120):
        state, candidates = focus.observe(state, {"state": "observed", "phases": {"census": t}}, t)
        if candidates:
            raise ValueError("routine inventory was not suppressed")
    for t in range(720, 1321, 120):
        state, candidates = focus.observe(state, {"state": "unavailable"}, t)
    if candidates != ["observer_unavailable"]:
        raise ValueError("focused outage boundary failed")
    state = focus.settle(state, candidates[0], True)
    state, candidates = focus.observe(state, {"state": "observed"}, 1440)
    if candidates:
        raise ValueError("focused recovery debounce failed")
    state, candidates = focus.observe(state, {"state": "observed"}, 1560)
    if candidates != ["observer_recovered"]:
        raise ValueError("focused recovery boundary failed")
    print("PASS focused inventory suppression and incident boundaries; no delivery attempted")

