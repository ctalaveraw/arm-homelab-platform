"""Provider-neutral cadence policy for coalescible observations only.

Explicit terminal, hold and action events belong to the durable event ledger,
not this replaceable sampled-state path. Producers classify meaningful change
and important transitions; this module never infers operation completion.
"""

import math

POLICIES = ("normal", "quiet", "debug")
DEFAULT_MINUTES = 15


def interval_seconds(minutes):
    if type(minutes) is not int or not 15 <= minutes <= 30:
        raise ValueError("progress interval must be an integer from 15 to 30 minutes")
    return minutes * 60


def decision(changed, important, current, last_sent_at, policy, minutes=DEFAULT_MINUTES):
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


def self_test():
    """Deterministic offline policy fixture; no files or provider calls."""
    assert decision(True, False, 1799, 0, "normal", 30) == "routine_suppressed"
    assert decision(True, False, 1800, 0, "normal", 30) == "routine_eligible"
    assert decision(True, True, 1, 0, "quiet") == "immediate"
    assert pending_decision(False, False, True, "normal") == "discard_superseded"
    assert pending_decision(False, False, False, "quiet") == "discard_quiet"
    assert pending_decision(True, True, True, "quiet") == "retry_pending"
    print("PASS isolated cadence and pending policy fixture; no delivery attempted")
