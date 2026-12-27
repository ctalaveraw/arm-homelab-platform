"""Prospective, independently owner-approved authenticated progress delivery."""
import datetime as dt
import fcntl
import hashlib
import os
import re

import notification_activation as activation
import notification_core as core
import notification_progress as progress
import notification_progress_source as source
import notification_progress_state as state
import notification_trusted_source as trusted

DRAFT = "progress-candidate.json"
ACTIVE = "progress-active.json"
PAUSED = "progress-paused.json"
SCHEMA = "quietmesh.notification.progress-cutover.v1"
FIELDS = {"schema", "source", "stream", "terminal_approval_sha256", "terminal_cursor",
          "terminal_prefix_sha256", "review_snapshot_sha256", "cutoff", "activation_authorized"}


def markers(fd, uid):
    values = {name: activation.read(fd, name, uid) for name in (DRAFT, ACTIVE, PAUSED)}
    trusted.require(not (values[ACTIVE] and values[PAUSED]))
    return values


def candidate(terminal, snapshot, terminal_approval, current):
    source.validate_snapshot(snapshot, terminal, current)
    trusted.validate_candidate(terminal, terminal_approval, current)
    trusted.require(terminal_approval["activation_authorized"] is True)
    return {"schema": SCHEMA, "source": terminal["source"], "stream": terminal["stream"],
            "terminal_approval_sha256": activation.digest(terminal_approval),
            "terminal_cursor": len(terminal["rows"]),
            "terminal_prefix_sha256": trusted.prefix(terminal, len(terminal["rows"])),
            "review_snapshot_sha256": hashlib.sha256(activation.encoded(snapshot)).hexdigest(),
            "cutoff": dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat(),
            "activation_authorized": False}


def validate(value, terminal_approval, terminal, snapshot, current, authorized):
    source.validate_snapshot(snapshot, terminal, current)
    trusted.validate_candidate(terminal, terminal_approval, current)
    trusted.require(isinstance(value, dict) and set(value) == FIELDS and value["schema"] == SCHEMA
                    and value["activation_authorized"] is authorized
                    and terminal_approval["activation_authorized"] is True
                    and value["terminal_approval_sha256"] == activation.digest(terminal_approval)
                    and (value["source"], value["stream"]) == (terminal["source"], terminal["stream"])
                    and type(value["terminal_cursor"]) is int
                    and 0 <= value["terminal_cursor"] <= len(terminal["rows"])
                    and value["terminal_prefix_sha256"] == trusted.prefix(terminal, value["terminal_cursor"])
                    and re.fullmatch(r"[0-9a-f]{64}", value["review_snapshot_sha256"]) is not None
                    and core.event_time(terminal_approval["cutoff"]) <= core.event_time(value["cutoff"]) <= current)


def control(root, action, get_pair, current, verify=None, expected=None, uid=0):
    trusted.require(os.geteuid() == uid)
    with activation.directory(root, uid) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        values = markers(fd, uid)
        if action == "pause":
            trusted.require(values[ACTIVE] is not None)
            os.rename(ACTIVE, PAUSED, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
            return {"state": "paused", "pending_preserved": True}
        terminal_approval = activation.load_states(fd, uid)[activation.ACTIVE]
        trusted.require(terminal_approval is not None, "terminal_activation_required")
        terminal, snapshot = get_pair(current)
        if action == "prepare":
            trusted.require(values[ACTIVE] is None and values[PAUSED] is None)
            value = candidate(terminal, snapshot, terminal_approval, current)
            activation.publish(root, fd, DRAFT, value)
            return {"state": "review_required", "candidate": value, "candidate_sha256": activation.digest(value)}
        if action == "activate":
            value = values[DRAFT]
            trusted.require(values[ACTIVE] is None and values[PAUSED] is None and value is not None
                            and expected == activation.digest(value)
                            and 0 <= current - core.event_time(value["cutoff"]) <= activation.REVIEW_SECONDS)
            validate(value, terminal_approval, terminal, snapshot, current, False)
            verify("verify-progress-candidate")
            activation.publish(root, fd, ACTIVE, {**value, "activation_authorized": True})
        else:
            trusted.require(action == "resume" and values[PAUSED] is not None)
            value = values[PAUSED]
            validate(value, terminal_approval, terminal, snapshot, current, True)
            verify("verify-progress-paused")
            os.rename(PAUSED, ACTIVE, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        return {"state": "active", "cutoff": value["cutoff"], "delivery_attempted": False}


def checked_items(root, events, progress_path, get_pair, current, name=ACTIVE, uid=0, check_pair=True):
    with activation.directory(root, uid) as fd:
        approval = markers(fd, uid)[name]
        terminal_approval = activation.load_states(fd, uid)[activation.ACTIVE]
    trusted.require(approval is not None and terminal_approval is not None)
    terminal, snapshot = get_pair(current)
    validate(approval, terminal_approval, terminal, snapshot, current, name != DRAFT)
    if check_pair:
        activation.validate_pair(events, progress_path)
    position, _, _ = trusted.verified_position(events, terminal, terminal_approval, current)
    trusted.require(position == len(terminal["rows"]), "terminal_cursor_not_caught_up")
    cutoff = core.event_time(approval["cutoff"])
    return approval, position, [
        item for item in snapshot["observations"]
        if core.event_time(item["observed_at"]) >= cutoff
        and -5 <= current - core.event_time(item["observed_at"]) <= progress.MAX_AGE]


def local_state(root, uid=0):
    try:
        with activation.directory(root, uid) as fd:
            values = markers(fd, uid)
            terminal = activation.load_states(fd, uid)[activation.ACTIVE]
        if values[ACTIVE]:
            return "active" if terminal else "held"
        return "paused" if values[PAUSED] else "review_required" if values[DRAFT] else "dormant"
    except FileNotFoundError:
        if not root.exists() and not root.is_symlink():
            return "dormant"
        raise


def inventory(root, events, progress_path, get_pair, current, uid=0):
    report = {"state": "held", "activation_authorized": False, "producer_contract_eligible": False,
              "live_dispatch_enabled": False}
    try:
        report["state"] = local_state(root, uid)
        if report["state"] == "active":
            report["activation_authorized"] = True
            _, cursor, items = checked_items(root, events, progress_path, get_pair, current, uid=uid)
            report.update(producer_contract_eligible=True, live_dispatch_enabled=True,
                          terminal_cursor=cursor, fresh_eligible_scopes=len(items))
    except Exception:  # noqa: BLE001 - redacted readiness, never report upstream payloads.
        report["state"] = "held"
    return report


def run(root, events, progress_path, get_pair, terminal_result, send, wall_clock, monotonic_clock,
        deadline, delivery_policy, minutes, milestone_percent, profile, uid=0):
    """Only after terminal and sampled arbitration, under the shared sender lock."""
    local = local_state(root, uid)
    if local != "active":
        return local
    if not terminal_result or terminal_result["state"] != "active":
        return "terminal_held"
    if deadline - monotonic_clock() < state.MIN_DISPATCH_SECONDS:
        return "budget_held"
    approval, cursor, items = checked_items(root, events, progress_path, get_pair, wall_clock(), uid=uid)
    if cursor != terminal_result["cursor"]:
        return "terminal_held"
    allowed = state.queue_batch(progress_path, items, wall_clock(), delivery_policy, minutes, milestone_percent)
    if not allowed or deadline - monotonic_clock() < state.MIN_DISPATCH_SECONDS:
        return "no_ready"

    def still_current(item):
        try:
            latest, latest_cursor, fresh = checked_items(
                root, events, progress_path, get_pair, wall_clock(), uid=uid, check_pair=False)
            return (approval == latest and latest_cursor == cursor and item in fresh
                    and deadline - monotonic_clock() >= state.MIN_DISPATCH_SECONDS)
        except Exception:  # noqa: BLE001 - fail closed before provider I/O.
            return False

    return state.dispatch_one(progress_path, send, wall_clock, monotonic_clock, delivery_policy,
                              minutes, milestone_percent, profile, allowed=allowed, still_current=still_current)


def self_test():
    """Exercise the deployed code with isolated state and a mock provider."""
    import tempfile
    from contextlib import closing
    from pathlib import Path

    import notification_source as terminal_source

    current = 1798271000
    uid = os.geteuid()
    stamp = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
    old_stamp = dt.datetime.fromtimestamp(current - 60, dt.timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="quietmesh-live-progress-") as directory:
        root = Path(directory)
        config, events, progress_path = (root / name for name in ("approval", "events", "progress"))
        terminal = {"schema": trusted.SCHEMA, "source": "fixture.progress", "stream": "a" * 32,
                    "published_at": stamp, "rows": []}
        approval = {**trusted.candidate(terminal, current - 1), "activation_authorized": True}
        terminal_source.activate(events, terminal["source"], terminal["stream"], 0, approval["cutoff"], current)
        events.chmod(0o600)
        with closing(state.connect(progress_path)):
            pass
        with activation.directory(config, uid, create=True) as fd:
            activation.publish(config, fd, activation.ACTIVE, approval)
        item = {"schema": progress.SCHEMA, "source": terminal["source"], "operation_id": "copy-one",
                "correlation_id": "fixture-correlation", "attempt": 1, "phase": "copy",
                "phase_label": "Copying", "sequence": 1, "service": "Fixture", "subject": "Synthetic data",
                "state": "running", "unit": "items", "completed": 10, "total": 100,
                "observed_at": stamp, "emitted_at": stamp,
                "evidence": [{"source": terminal["source"], "reference": "isolated fixture"}]}
        old = dict(item, operation_id="old", observed_at=old_stamp, emitted_at=old_stamp)
        snapshot = {"schema": source.SCHEMA, "source": terminal["source"], "stream": terminal["stream"],
                    "published_at": stamp, "terminal_cursor": 0, "terminal_prefix_sha256": trusted.prefix(terminal, 0),
                    "observations": [item, old]}
        sent = []

        def get_pair(_current):
            return terminal, snapshot

        def verify(mode):
            checked_items(config, events, progress_path, get_pair, current,
                          name=DRAFT if mode.endswith("candidate") else PAUSED, uid=uid)

        def dispatch(result=None, pair=get_pair):
            return run(config, events, progress_path, pair, result or {"state": "active", "cursor": 0},
                       sent.append, lambda: current, lambda: 100, 140, "normal", 15, 10, "concise", uid)

        trusted.require(dispatch() == "dormant")
        draft = control(config, "prepare", get_pair, current, uid=uid)
        trusted.require(dispatch() == "review_required")
        try:
            control(config, "activate", get_pair, current, verify, "0" * 64, uid)
        except trusted.TrustHold:
            pass
        else:
            raise ValueError("wrong approval digest accepted")
        control(config, "activate", get_pair, current, verify, draft["candidate_sha256"], uid)
        trusted.require(len(checked_items(config, events, progress_path, get_pair, current, uid=uid)[2]) == 1)
        trusted.require(dispatch({"state": "paused"}) == "terminal_held")
        trusted.require(dispatch({"state": "active", "cursor": 1}) == "terminal_held")
        try:
            dispatch(pair=lambda _: (terminal, {**snapshot, "terminal_prefix_sha256": "0" * 64}))
        except trusted.TrustHold:
            pass
        else:
            raise ValueError("invalid terminal prefix accepted")
        trusted.require(dispatch() == "accepted" and len(sent) == 1)
        trusted.require(dispatch() == "no_ready" and len(sent) == 1)
        pending = dict(item, operation_id="pending")
        state.queue(progress_path, pending, current)
        snapshot["observations"] = []
        trusted.require(dispatch() == "no_ready" and len(sent) == 1)
        snapshot["observations"] = [pending]
        reads = 0

        def changed_pair(_current):
            nonlocal reads
            reads += 1
            if reads > 1:
                return terminal, {**snapshot, "observations": []}
            return get_pair(_current)

        trusted.require(dispatch(pair=changed_pair) == "claim_source_held" and len(sent) == 1)
        control(config, "pause", get_pair, current, uid=uid)
        trusted.require(dispatch() == "paused")
        control(config, "resume", get_pair, current, verify, uid=uid)
        trusted.require(dispatch() == "no_ready" and len(sent) == 1)
        trusted.require(inventory(config, events, progress_path, get_pair, current, uid)["live_dispatch_enabled"])
        progress_path.unlink()
        trusted.require(inventory(config, events, progress_path, get_pair, current, uid)["state"] == "held")
        trusted.require(not progress_path.exists())
    print("PASS isolated prospective progress cutover, replay, omission, pre-send recheck and pause/resume; no production delivery")
