"""Bounded recovery status projection and independent Gotify delivery."""

import asyncio
import datetime as dt
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

# The deployment uses Python isolated mode (-I), so import only the sibling
# module installed alongside this root-owned script, never the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import notification_activation as activation
import notification_adapters as adapters
import notification_archive as archive
import notification_core as core
import notification_gotify as gotify
import notification_journal_audit as journal_audit
import notification_policy as cadence
import notification_focus as focus
import notification_progress as progress
import notification_progress_runtime as progress_runtime
import notification_progress_source as progress_source
import notification_progress_state as progress_state
import notification_receipts as receipts
import notification_route_host as route_host
import notification_source as sources
import notification_trusted_source as trusted_source
from notification_provider import (
    DeliveryProvider,
    Presentation,
    require_acceptance,
    validate_presentation,
)
from notification_route_authority import locked_authority

BASE = Path("/srv/storage/state/services/quietmesh-notify")
SAMPLE = BASE / "feed/status.json"
SHADOW = BASE / "feed/terminal-journal-shadow.json"
JOURNAL_HEAD = BASE / "feed/terminal-journal-head.json"
STATE = BASE / "sender/state.json"
EVENTS = BASE / "sender/events-v2.sqlite3"
ARCHIVES = BASE / "sender/archives"
PROGRESS_STATE = BASE / "sender/progress-v1.sqlite3"
PROGRESS_ARCHIVES = BASE / "sender/progress-archives"
PAIR_ARCHIVES = BASE / "sender/pair-archives"
ACTIVATION_ROOT = Path("/etc/quietmesh-notify")
ELIGIBLE_ROOT = Path("/var/lib/quietmesh-notification-source")
ELIGIBLE_SOURCE = "quietmesh.recovery-terminal"
PHASES = (
    "census_required", "historical_byte_match", "archive_qualification_required",
    "capture_admission_required", "admission_observed_recheck_required",
)
MAX_AGE = 300
MAX_STATUS_BYTES = 16384


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("missing timezone")
    return parsed.timestamp()


def count(value):
    if type(value) is not int or not 0 <= value <= 100000:
        raise ValueError("invalid count")
    return value


def optional_bytes(value):
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError("invalid byte count")
    return value


def capacity_fields(raw):
    return {
        "available_bytes": optional_bytes(raw.get("capacity", {}).get("observed_available_bytes")),
        "above_buffer_bytes": (
            optional_bytes(raw["admission_preview"].get("unreserved_above_buffer_bytes"))
            if raw.get("capacity", {}).get("observed_available_bytes") is not None else None
        ),
        "preview_count": (
            count(raw["admission_preview"]["count"])
            if "count" in raw["admission_preview"] else None
        ),
    }


def projection(raw, now):
    if (
        raw.get("ok") is not True
        or raw.get("inventory_complete") is not True
        or raw.get("release_authorized") is not False
        or raw.get("vm_recoverability_proven") is not False
        or raw.get("atomic_cross_host_sample") is not False
        or raw.get("live") is not False
        or not re.fullmatch(r"[a-f0-9]{64}", raw["plan_id"])
    ):
        raise ValueError("incomplete status")
    times = [raw["pve_observed_at"], raw["pbs_observed_at"]]
    if any(not -5 <= now - timestamp(t) <= MAX_AGE for t in times):
        raise ValueError("stale observation")
    phases = raw["phases"]
    if not isinstance(phases, dict) or set(phases) - set(PHASES):
        raise ValueError("unknown phase")
    phases = {key: count(phases.get(key, 0)) for key in PHASES}
    if sum(phases.values()) != count(raw["total_queue"]):
        raise ValueError("incomplete phase counts")
    jobs = raw["native_jobs"]
    holds = {}
    for target in ("pve", "pbs"):
        job = jobs[target]
        if job["state"] not in ("observed", "not_observed", "partial", "unsupported"):
            raise ValueError("unknown job state")
        holds[target] = {
            "state": job["state"],
            "hold": count(job.get("counts", {}).get("hold", 0)),
            "accepted": count(job.get("counts", {}).get("accepted", 0)),
        }
    admission = raw["admission_preview"]
    if (type(admission["all_fit"]) is not bool
            or admission["execution_authorized"] is not False):
        raise ValueError("invalid admission preview")
    return {
        "schema": 1, "state": "observed", "sampled_at": now,
        "plan_id": raw["plan_id"], "pve_observed_at": times[0],
        "pbs_observed_at": times[1], "phases": phases, "jobs": holds,
        "admission_all_fit": admission["all_fit"],
        "capacity": capacity_fields(raw),
        "release_authorized": False,
    }


def write_json(path, data, mode):
    encoded = json.dumps(data, sort_keys=True).encode() + b"\n"
    if len(encoded) > MAX_STATUS_BYTES:
        raise ValueError("oversized status write")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), mode)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)


def read_json(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        data = handle.read(MAX_STATUS_BYTES + 1)
    if len(data) > MAX_STATUS_BYTES:
        raise ValueError("oversized status")
    return json.loads(data)


def unavailable_sample(current):
    return {"schema": 1, "state": "unavailable", "sampled_at": current,
            "release_authorized": False}


async def observe_session(session, publish_status, publish_head, read_baseline, clock):
    """Publish status before a separate bounded, read-only journal-head attempt."""
    try:
        result = await session.call_tool("recovery_workplan", {"view": "status"})
        if result.isError:
            raise ValueError("status tool error")
        data = projection(result.structuredContent, clock())
    except Exception as exc:  # noqa: BLE001 - independently contain SDK errors.
        print("Recovery observer unavailable:", safe_failure(exc), file=sys.stderr)
        data = unavailable_sample(clock())
    publish_status(data)
    try:
        async with asyncio.timeout(5):
            result = await session.call_tool("recovery_workplan", {"view": "terminal_journal", "offset": 0})
    except Exception as exc:  # noqa: BLE001 - transport failure is not an empty journal.
        print("Terminal head unavailable:", safe_failure(exc), file=sys.stderr)
        head = journal_audit.head_marker("unavailable", clock())
    else:
        page = result.structuredContent
        if result.isError or (isinstance(page, dict) and page.get("ok") is False):
            head = journal_audit.head_marker("unavailable", clock())
        else:
            try:
                try:
                    previous = read_baseline()
                except FileNotFoundError:
                    previous = None
                head = journal_audit.head_projection(page, clock(), previous)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                print("Terminal head hold:", safe_failure(exc), file=sys.stderr)
                head = journal_audit.head_marker("hold", clock())
    publish_head(head)


async def query(publish_status, publish_head):
    # Imported only by the producer, using the pinned MCP release interpreter.
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command="/usr/local/sbin/quietmesh-unified-stdio", args=[]
    )
    async with (
        asyncio.timeout(90),
        stdio_client(params, errlog=sys.stderr) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        await observe_session(session, publish_status, publish_head,
                              lambda: read_shadow_checkpoint(SHADOW), now)


async def query_terminal_journal(previous=None, cutover=False):
    """Explicit diagnostic only; no sample, queue or cursor writes."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command="/usr/local/sbin/quietmesh-unified-stdio", args=[]
    )
    async with (
        asyncio.timeout(90),
        stdio_client(params, errlog=sys.stderr) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()

        async def fetch(after):
            result = await session.call_tool("recovery_workplan", {"view": "terminal_journal", "offset": after})
            if result.isError:
                raise journal_audit.AuditHold("terminal journal view unavailable")
            return result.structuredContent

        return await journal_audit.audit_pages(fetch, previous, now if cutover else None)


def shadow_file_guard(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_size > 4096):
        raise journal_audit.AuditHold("unsafe shadow checkpoint metadata")


def read_shadow_checkpoint(path):
    def unique(items):
        value = {}
        for key, item in items:
            if key in value:
                raise journal_audit.AuditHold("duplicate checkpoint field")
            value[key] = item
        return value

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        shadow_file_guard(handle.fileno())
        raw = handle.read(4097)
    if len(raw) > 4096:
        raise journal_audit.AuditHold("oversized shadow checkpoint")
    return journal_audit.validate_checkpoint(json.loads(raw, object_pairs_hook=unique))


def checkpoint_terminal_journal(path, initialize, query):
    """POSIX controller adapter: one operator-run, non-delivery checkpoint lock.

    No implicit initialization/reset. Retain prior baseline until the whole
    audit passes, then atomically replace the small private checkpoint.
    """
    import fcntl

    lock_path = path.with_suffix(".lock")
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(lock_path, flags, 0o600), "r+b") as lock:
        shadow_file_guard(lock.fileno())
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise journal_audit.AuditHold("shadow checkpoint busy") from exc
        try:
            previous = read_shadow_checkpoint(path)
        except FileNotFoundError:
            previous = None
        if initialize != (previous is None):
            raise journal_audit.AuditHold("shadow baseline initialization mismatch")
        report = asyncio.run(query(previous))
        candidate = journal_audit.checkpoint_from_report(report)
        if previous is not None:
            verified = report.get("shadow_prefix_verified_rows")
            if type(verified) is not int or verified != previous["rows_audited"]:
                raise journal_audit.AuditHold("shadow prefix verification missing")
        if previous != candidate:
            write_json(path, candidate, 0o600)
        return {
            **report,
            "shadow_checkpoint": "initialized" if previous is None else
            "unchanged" if previous == candidate else "advanced",
            "prior_rows_verified": previous["rows_audited"] if previous is not None else None,
        }


def shadow_self_test():
    """Isolated persisted empty baseline, exact replay and stream replacement hold."""
    flag_values = dict.fromkeys(journal_audit.FLAGS, False)
    page = {
        "ok": True, "canonical_ledger": "connected_snapshot", "schema": journal_audit.SCHEMA,
        "stream": "a" * 32, "published_at": "2026-01-01T00:00:00Z", "age_seconds": 0,
        "after_cursor": 0, "last_cursor": 0, "total": 0, "truncated": False,
        "rows": [], "live": False, **flag_values,
    }

    async def query(previous):
        state = journal_audit.JournalAudit(previous)
        state.accept(page)
        return state.report()

    with tempfile.TemporaryDirectory(prefix="quietmesh-shadow-test-") as directory:
        path = Path(directory) / "shadow.json"
        first = checkpoint_terminal_journal(path, True, query)
        before = path.read_bytes()
        replay = checkpoint_terminal_journal(path, False, query)
        if (first["shadow_checkpoint"] != "initialized" or replay["shadow_checkpoint"] != "unchanged"
                or path.read_bytes() != before):
            raise ValueError("shadow continuity fixture failed")
        stamp = "2026-01-01T00:00:01Z"
        row = {
            "cursor": 1, "receipt_id": "1" * 64, "producer": "fixture", "operation": "audit",
            "run_id": "synthetic", "work_id": None, "attempt": 1, "origin": "synthetic",
            "event_at": stamp, "observed_at": stamp, "outcome": "uncertain",
            "verification": "unknown", "credential_cleanup": "unknown", "scratch_cleanup": "unknown",
            "evidence_count": 1, "dependency_count": 0, **flag_values,
        }
        page.update(published_at=stamp, total=1, last_cursor=1, rows=[row])
        appended = checkpoint_terminal_journal(path, False, query)
        if appended["shadow_checkpoint"] != "advanced" or appended["rows_audited"] != 1:
            raise ValueError("shadow append fixture failed")
        before = path.read_bytes()
        for key, changed in (("scratch_cleanup", "pass"), ("stream", "b" * 32)):
            target = row if key == "scratch_cleanup" else page
            original = target[key]
            target[key] = changed
            try:
                checkpoint_terminal_journal(path, False, query)
            except journal_audit.AuditHold:
                if path.read_bytes() != before:
                    raise ValueError("shadow continuity fixture failed") from None
            else:
                raise ValueError("shadow replacement was not held")
            target[key] = original
    print("PASS isolated shadow continuity checkpoint; append, exact replay and replacement hold; no production writes")


def now():
    return dt.datetime.now(dt.timezone.utc).timestamp()


def safe_failure(exc):
    """Return only fixed categories and numeric status; never exception text."""
    provider_category = gotify.failure_category(exc)
    if provider_category is not None:
        return provider_category
    if isinstance(exc, SenderBusy):
        return "sender busy; retry later"
    if isinstance(exc, PermissionError):
        return "filesystem permission denied"
    if isinstance(exc, TimeoutError):
        return "operation timed out"
    if isinstance(exc, OSError):
        return f"I/O failure (errno={exc.errno})" if type(exc.errno) is int else "I/O failure"
    if isinstance(exc, trusted_source.TrustHold):
        return (trusted_source.failure_reason(exc)
                or "eligible producer unavailable, stale or inconsistent; no activation")
    if isinstance(exc, journal_audit.AuditHold):
        return "terminal journal unavailable, inconsistent or not in the read-only contract"
    if isinstance(exc, core.EventConflict):
        return "explicit event ID conflicts with recorded content"
    if isinstance(exc, core.HistoryFull):
        return "retained notification history full; operator maintenance required"
    if isinstance(exc, core.LedgerFull):
        return "explicit event ledger full; operator maintenance required"
    if isinstance(exc, (ValueError, TypeError)):
        return "input or status validation failed"
    return "unexpected operation failure"


def sample():
    published = {"status": False, "head": False}

    def publish_status(data):
        write_json(SAMPLE, data, 0o640)
        published["status"] = True
        print("Recovery notification sample:", data["state"])

    def publish_head(data):
        write_json(JOURNAL_HEAD, data, 0o640)
        published["head"] = True
        print("Terminal journal head:", data["state"])

    try:
        asyncio.run(query(publish_status, publish_head))
    except Exception as exc:  # noqa: BLE001 - redact and contain session failures.
        print("Recovery observer session ended:", safe_failure(exc), file=sys.stderr)
    if not published["status"]:
        publish_status(unavailable_sample(now()))
    if not published["head"]:
        publish_head(journal_audit.head_marker("unavailable", now()))


def effective(data, current):
    if (
        data.get("schema") != 1 or data.get("release_authorized") is not False
        or not -5 <= current - data["sampled_at"] <= MAX_AGE
        or data.get("state") != "observed"
    ):
        return {"state": "unavailable"}
    if any(not -5 <= current - timestamp(data[key]) <= MAX_AGE
           for key in ("pve_observed_at", "pbs_observed_at")):
        return {"state": "unavailable"}
    if not re.fullmatch(r"[a-f0-9]{64}", data["plan_id"]):
        raise ValueError("invalid plan")
    phases = data["phases"]
    if set(phases) != set(PHASES):
        raise ValueError("invalid phases")
    phases = {key: count(phases[key]) for key in PHASES}
    jobs = {}
    for target in ("pve", "pbs"):
        job = data["jobs"][target]
        if job["state"] not in ("observed", "not_observed", "partial", "unsupported"):
            raise ValueError("invalid job state")
        jobs[target] = {"state": job["state"], "hold": count(job["hold"]),
                        "accepted": count(job["accepted"])}
    if type(data["admission_all_fit"]) is not bool:
        raise ValueError("invalid admission preview")
    return {"state": "observed", "plan_id": data["plan_id"],
            "phases": phases, "jobs": jobs,
            "admission_all_fit": data["admission_all_fit"],
            "capacity": {
                "available_bytes": optional_bytes(data.get("capacity", {}).get("available_bytes")),
                "above_buffer_bytes": optional_bytes(data.get("capacity", {}).get("above_buffer_bytes")),
                "preview_count": (
                    count(data["capacity"]["preview_count"])
                    if data.get("capacity", {}).get("preview_count") is not None else None
                ),
            }}


PROFILES = core.PROFILES
POLICIES = cadence.POLICIES
PHASE_LABELS = {
    "census_required": "Census needed",
    "historical_byte_match": "Historical byte matches",
    "archive_qualification_required": "Archive qualification needed",
    "capture_admission_required": "Capture admission needed",
    "admission_observed_recheck_required": "Admission rechecks needed",
}


def observed_milestones(value, previous, step):
    """Only a forward historical-match ratio on the same observed plan."""
    cadence.validate_milestone(step)
    if (not previous or value["state"] != "observed" or previous["state"] != "observed"
            or value["plan_id"] != previous["plan_id"]):
        return []
    phases, prior = value["phases"], previous["phases"]
    total = sum(phases.values())
    if total != sum(prior.values()):
        return []
    return cadence.crossed_milestones(prior["historical_byte_match"],
                                     phases["historical_byte_match"], total, step)


def notification_event(value, data, previous=None, current=None, milestone_percent=0):
    """Recovery adapter: compose an event from the validated safe projection."""
    event = {
        "schema": "quietmesh.notification.v1",
        "event_id": str(uuid.uuid4()),
        "emitted_at": dt.datetime.fromtimestamp(now() if current is None else current, dt.timezone.utc).isoformat(),
        "source": "quietmesh.recovery-observer",
        "subject": "storage-recovery",
        "service": "QuietMesh recovery",
        "type": "recovery.status",
        "state": value["state"],
        "severity": "warning",
        "headline": "Status unavailable",
        "summary": "Recovery status is unavailable or stale.",
        "details": ["No action authorized."],
        "action": "Check observer health.",
        "observed_at": {},
    }
    if value["state"] != "observed":
        return event
    phases = value["phases"]
    matched = phases["historical_byte_match"]
    total = sum(phases.values())
    holds = sum(job["hold"] for job in value["jobs"].values())
    partial = any(job["state"] != "observed" for job in value["jobs"].values())
    previous = previous or {}
    delta = None
    if previous.get("state") == "observed" and previous.get("plan_id") == value["plan_id"]:
        prior = previous.get("phases", {}).get("historical_byte_match")
        if type(prior) is int:
            delta = matched - prior
    summary = f"{matched}/{total} volumes historically byte-matched"
    if delta:
        summary += f" ({delta:+d} since last delivered status)"
    if previous.get("state") == "observed" and previous.get("plan_id") == value["plan_id"]:
        admission_delta = (
            phases["admission_observed_recheck_required"]
            - previous["phases"]["admission_observed_recheck_required"]
        )
        if admission_delta:
            summary += f"; admission receipts {admission_delta:+d} observed since last delivery"
    details = [
        f"{PHASE_LABELS[key]}: {phases[key]}"
        for key in PHASES if key != "historical_byte_match"
    ]
    capacity = value.get("capacity", {})
    details.append(
        "Admission previews: none observed." if capacity.get("preview_count") == 0 else
        "Admission previews: all fit at observation."
        if value["admission_all_fit"] else "Admission previews: not all fit."
    )
    if capacity.get("available_bytes") is not None:
        details.append(f"PBS free: {capacity['available_bytes'] / 2**30:.1f} GiB observed.")
        if capacity.get("above_buffer_bytes") is not None:
            details.append(f"Preview headroom above buffer: {capacity['above_buffer_bytes'] / 2**30:.1f} GiB.")
    if holds or partial:
        details.append(f"Historical native receipt holds: {holds}; visibility {'partial' if partial else 'observed'}.")
    milestones = observed_milestones(value, previous, milestone_percent)
    if milestones:
        details.append("Historical byte-match milestones crossed: " +
                       ", ".join(f"{percent}%" for percent in milestones) + " (observed only).")
    details.append("Observation only; not job completion. No capture or release authorized.")
    times = {target: data[f"{target}_observed_at"] for target in ("pve", "pbs")}
    action = (
        "Review historical receipt holds or incomplete visibility before further work."
        if holds or partial else
        "Review terminal evidence before planning admissions; do not launch competing work."
        if phases["archive_qualification_required"] or phases["census_required"] else
        "Review fresh admission and terminal evidence before any separately approved action."
    )
    event.update(
        correlation_id=f"recovery-plan:{value['plan_id']}",
        action=action,
        severity="warning" if holds or partial else "info",
        headline="Attention" if holds or partial else "Progress",
        summary=summary,
        details=details,
        observed_at=times,
        extensions={"quietmesh.recovery": {
            "plan_id": value["plan_id"], "total_queue": total, "phases": phases,
            "historical_native_receipts": value["jobs"], "admission_all_fit": value["admission_all_fit"],
            "capacity": capacity,
            "atomic_cross_host_sample": False, "capture_authorized": False,
            "release_authorized": False, "vm_recoverability_proven": False,
            "job_completion_proven": False,
        }},
    )
    return event


def render_status(event, profile="concise") -> Presentation:
    """Provider-neutral v1 sampled status presentation."""
    if profile not in PROFILES:
        raise ValueError("unknown notification profile")
    if profile == "json":
        body = json.dumps(event, sort_keys=True, ensure_ascii=False, indent=2)
    else:
        lines = [event["summary"], *event.get("details", [])]
        if event.get("action"):
            lines.append("Next: " + event["action"])
        if event["observed_at"]:
            times = [
                f"{key.upper()} {dt.datetime.fromtimestamp(timestamp(value), dt.timezone.utc):%Y-%m-%d %H:%M:%SZ}"
                for key, value in event["observed_at"].items()
            ]
            lines.append("Observed: " + " | ".join(times))
        if profile in ("verbose", "debug"):
            lines.extend(("", json.dumps(event, sort_keys=True, ensure_ascii=False, indent=2)))
        body = "\n".join(lines)
    return {
        "title": f"{event['service']} · {event['headline']}",
        "body": body,
        "severity": event["severity"],
    }


def render_event(event, profile="concise"):
    """Compatibility serializer for the existing v1 persisted payload."""
    return gotify.payload(render_status(event, profile))


def important_transition(value, previous):
    """Recovery-specific policy hints; not execution or terminal assertions."""
    if not previous or value["state"] != previous["state"]:
        return True
    if value["state"] != "observed":
        return False
    if value["plan_id"] != previous["plan_id"]:
        return True
    if value["admission_all_fit"] != previous["admission_all_fit"]:
        return True
    headroom = value.get("capacity", {}).get("above_buffer_bytes")
    prior_headroom = previous.get("capacity", {}).get("above_buffer_bytes")
    if headroom is not None and prior_headroom is not None and (headroom == 0) != (prior_headroom == 0):
        return True
    for target in ("pve", "pbs"):
        a, b = value["jobs"][target], previous["jobs"][target]
        if (a["state"], a["hold"]) != (b["state"], b["hold"]):
            return True
    phases, old = value["phases"], previous["phases"]
    return (
        phases["historical_byte_match"] < old["historical_byte_match"]
        or any((phases[k] == 0) != (old[k] == 0)
               for k in ("census_required", "archive_qualification_required"))
    )


def meaningful_change(value, previous):
    if not previous or value["state"] != previous["state"]:
        return True
    if value["state"] != "observed":
        return False
    if any(value[key] != previous[key] for key in ("plan_id", "phases", "jobs", "admission_all_fit")):
        return True
    # Suppress minor capacity jitter; compare whole GiB bands, not raw bytes.
    for key in ("available_bytes", "above_buffer_bytes"):
        a = value.get("capacity", {}).get(key)
        b = previous.get("capacity", {}).get(key)
        if (None if a is None else a // 2**30) != (None if b is None else b // 2**30):
            return True
    return value.get("capacity", {}).get("preview_count") != previous.get("capacity", {}).get("preview_count")


def should_notify(changed, important, current, last_sent_at, policy, minutes=cadence.DEFAULT_MINUTES,
                  milestone=False):
    """Compatibility wrapper around the provider-neutral policy decision."""
    return cadence.decision(changed, important, current, last_sent_at, policy, minutes, milestone) in (
        "immediate", "routine_eligible", "milestone_eligible",
    )


def read_effective(sample_path, current):
    try:
        data = read_json(sample_path)
        return data, effective(data, current)
    except (OSError, ValueError, TypeError, KeyError):
        return {}, {"state": "unavailable"}


def pending_status_decision(pending, last, current, value, policy):
    """Never discard explicit events; this is the separate sampled-status slot."""
    important = important_transition(pending["value"], last)
    if important:
        return cadence.pending_decision(True, False, False, policy)
    times = pending.get("event", {}).get("observed_at", {})
    # Legacy entries lack source time; do not invent their observation age.
    stale = bool(times) and any(not -5 <= current - timestamp(t) <= MAX_AGE for t in times.values())
    superseded = meaningful_change(value, pending["value"]) or important_transition(value, pending["value"])
    return cadence.pending_decision(important, stale, superseded, policy)


def pending_format(pending):
    """Distinguish neutral v2 status presentation from both legacy forms."""
    if pending is None:
        return None
    if "presentation" in pending:
        if "payload" in pending or "message" in pending:
            raise ValueError("mixed pending status formats")
        validate_presentation(pending["presentation"])
        return "neutral"
    if "payload" in pending:
        payload = pending["payload"]
        if (not isinstance(payload, dict) or set(payload) != {"title", "message", "priority"}
                or not isinstance(payload["title"], str) or not isinstance(payload["message"], str)
                or type(payload["priority"]) is not int or not 0 <= payload["priority"] <= 10
                or ("message" in pending and pending["message"] != payload["message"])):
            raise ValueError("invalid legacy status payload")
        return "legacy_payload"
    if not isinstance(pending.get("message"), str):
        raise TypeError("missing or invalid pending status presentation")
    return "legacy_message"


def attempt_status(state_path, state, current, send, legacy_send=None):
    """Precommit attempt budget; a lost acknowledgement is not acceptance."""
    pending = state["pending"]
    format_name = pending_format(pending)
    if format_name == "neutral":
        transport, presentation = send, pending["presentation"]
    else:
        if legacy_send is None:
            raise ValueError("legacy status requires matching provider")
        transport = legacy_send
        presentation = pending.get("payload") if format_name == "legacy_payload" else {
            "title": "QuietMesh recovery", "message": pending["message"], "priority": 5}
    pending.update(cadence.record_attempt(pending, current))
    write_json(state_path, state, 0o600)
    require_acceptance(transport(presentation))
    accepted = {"last": pending["value"], "pending": None, "last_sent_at": current}
    write_json(state_path, accepted, 0o600)
    return accepted


def reconcile_focused(state_path, state, value, current, send):
    """Existing sampled slot, with independent incident semantics and retry budget."""
    before = core.encode(state)
    state["focus"], candidates = focus.observe(state.get("focus"), value, current)
    pending = state["pending"]
    if pending is not None:
        kind = pending.get("focus_kind")
        if kind not in focus.KINDS:
            # Never erase/reclassify a previously queued legacy notification.
            raise ValueError("legacy pending sampled notification; settle before focused activation")
        retry = cadence.retry_decision(pending, current)
        if retry == "exhausted":
            state["focus"] = focus.settle(state["focus"], kind, False)
            state["pending"] = None
            state["exhausted"] = {"value": pending["value"], "attempts": cadence.MAX_STATUS_ATTEMPTS,
                                  "focus_kind": kind}
            candidates = [k for k in candidates if k != kind]
        elif focus.reversed_condition(state["focus"], kind):
            # Do not send an incident that has actually reversed.
            state["pending"] = None
        elif retry == "waiting" or kind not in candidates:
            if core.encode(state) != before:
                write_json(state_path, state, 0o600)
            return False
    if state["pending"] is None and candidates:
        kind = candidates[0]
        state["pending"] = {"focus_kind": kind, "value": value,
                            "presentation": focus.presentation(kind)}
    if state["pending"] is None:
        if core.encode(state) != before:
            write_json(state_path, state, 0o600)
        return False
    pending = state["pending"]
    pending.update(cadence.record_attempt(pending, current))
    write_json(state_path, state, 0o600)
    require_acceptance(send(validate_presentation(pending["presentation"])))
    state["focus"] = focus.settle(state["focus"], pending["focus_kind"], True)
    state.update(last=pending["value"], last_sent_at=current, pending=None)
    write_json(state_path, state, 0o600)
    return True


def reconcile(state_path, sample_path, current, send, profile="concise", policy="normal",
              minutes=cadence.DEFAULT_MINUTES, legacy_send=None, milestone_percent=0):
    cadence.interval_seconds(minutes)
    cadence.validate_milestone(milestone_percent)
    if policy not in POLICIES:
        raise ValueError("unknown notification policy")
    if profile not in PROFILES:
        raise ValueError("unknown notification profile")
    try:
        state = read_json(state_path)
    except FileNotFoundError:
        state = {"last": None, "pending": None}
    delivered = False
    data, value = read_effective(sample_path, current)
    if policy == "focused":
        return reconcile_focused(state_path, state, value, current, send)
    if state["pending"] is not None and "focus_kind" in state["pending"]:
        raise ValueError("focused pending notification; settle before policy rollback")
    carry = {}
    discarded = False
    pending = state["pending"]
    if pending is not None:
        disposition = pending_status_decision(pending, state["last"], current, value, policy)
        retry = cadence.retry_decision(pending, current)
        if retry == "exhausted":
            # Preserve the failed observation as a suppression fence, not a
            # delivered baseline. The final attempt may have been ambiguous.
            state["exhausted"] = {"value": pending["value"], "attempts": cadence.MAX_STATUS_ATTEMPTS}
            state["pending"] = None
            write_json(state_path, state, 0o600)
        elif disposition != "retry_pending":
            # A replacement routine observation inherits the attempt budget
            # rather than bypassing provider backoff on every sample change.
            if not important_transition(value, state["last"]):
                attempts, next_at = cadence.retry_metadata(pending)
                carry = {"attempts": attempts, "next_at": next_at}
            state["pending"] = None
            discarded = True
        elif retry == "waiting":
            return False
        else:
            state = attempt_status(state_path, state, current, send, legacy_send)
            delivered = True
    exhausted = state.get("exhausted")
    if exhausted is not None and not meaningful_change(value, exhausted["value"]):
        if discarded:
            write_json(state_path, state, 0o600)
        return delivered
    important = important_transition(value, state["last"])
    milestones = observed_milestones(value, state["last"], milestone_percent)
    if not should_notify(meaningful_change(value, state["last"]) or important, important,
                         current, state.get("last_sent_at"), policy, minutes, bool(milestones)):
        if discarded:
            write_json(state_path, state, 0o600)
        return delivered
    event = notification_event(value, data, state["last"], current, milestone_percent)
    presentation = render_status(event, profile)
    state["pending"] = {
        "value": value, "event": event, "presentation": presentation, **carry,
    }
    write_json(state_path, state, 0o600)
    if cadence.retry_decision(state["pending"], current) == "waiting":
        return delivered
    attempt_status(state_path, state, current, send, legacy_send)
    return True


class SenderBusy(ValueError):
    """Another sender or operator retry owns the local delivery lock."""


@contextmanager
def sender_lock(state_path):
    """Controller-only POSIX lock, held through provider I/O and final commit."""
    import fcntl

    lock_path = state_path.with_name(state_path.name + ".lock")
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(lock_path, flags, 0o600), "r+b") as lock:
        info = os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_size != 0):
            raise ValueError("unsafe sender lock")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SenderBusy("sender busy") from exc
        yield


def prepare_gotify_rollback(state_path):
    """Convert only a neutral pending status for an explicitly paused rollback."""
    with sender_lock(state_path):
        try:
            state = read_json(state_path)
        except FileNotFoundError:
            return "no_pending"
        pending = state["pending"]
        if pending is None:
            return "no_pending"
        if pending_format(pending) != "neutral":
            return "already_legacy"
        cadence.retry_metadata(pending)
        wire = gotify.payload(pending.pop("presentation"))
        pending["payload"] = wire
        pending["message"] = wire["message"]
        write_json(state_path, state, 0o600)
        return "converted"


def rearm_decision(state, value, current):
    """Only a matching, fresh, still meaningful observation may be rearmed."""
    pending = state["pending"]
    if (pending is not None and "focus_kind" in pending) or "focus_kind" in (state.get("exhausted") or {}):
        return "focused_incident_managed"
    if pending is not None:
        if cadence.retry_decision(pending, current) != "exhausted":
            return "pending_active"
        exhausted = pending
    else:
        exhausted = state.get("exhausted")
    if exhausted is None:
        return "not_exhausted"
    if value["state"] != "observed":
        return "fresh_observation_required"
    if meaningful_change(value, exhausted["value"]):
        return "observation_changed"
    if not (meaningful_change(value, state["last"]) or important_transition(value, state["last"])):
        return "already_accepted"
    return "eligible"


def rearm_sampled(state_path, sample_path, current):
    """Clear only the matching exhaustion fence; the timer renders fresh data."""
    with sender_lock(state_path):
        state = read_json(state_path)
        _, value = read_effective(sample_path, current)
        decision = rearm_decision(state, value, current)
        if decision != "eligible":
            return decision
        state.pop("exhausted", None)
        state["pending"] = None
        write_json(state_path, state, 0o600)
        return "rearmed"


def delivery_health_self_test():
    """Isolated state fixture; no host sample, production ledger or provider."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        state, sample, events = root / "state", root / "sample", root / "events"
        current = 1798271000
        stamp = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
        data = {"schema": 1, "state": "observed", "release_authorized": False,
                "sampled_at": current, "pve_observed_at": stamp, "pbs_observed_at": stamp,
                "plan_id": "a" * 64, "phases": dict.fromkeys(PHASES, 0),
                "jobs": {target: {"state": "observed", "hold": 0, "accepted": 0}
                         for target in ("pve", "pbs")}, "admission_all_fit": True}
        value = effective(data, current)
        write_json(sample, data, 0o640)
        write_json(state, {"last": None, "pending": None,
                           "exhausted": {"value": value, "attempts": 6}}, 0o600)
        before = state.read_bytes()
        report = diagnose(state, sample, events, current)
        if (report["status_rearm_decision"] != "eligible" or state.read_bytes() != before
                or events.exists()):
            raise ValueError("health fixture failed")
        if rearm_sampled(state, sample, current) != "rearmed":
            raise ValueError("rearm fixture failed")
        if rearm_sampled(state, sample, current) != "not_exhausted":
            raise ValueError("repeated rearm fixture failed")
        sent = []
        if not reconcile(state, sample, current, sent.append) or len(sent) != 1:
            raise ValueError("fresh status fixture failed")
        if diagnose(state, sample, events, current)["status_decision"] != "unchanged":
            raise ValueError("accepted status fixture failed")
        core.enqueue(events, test_event(current), current)
        before = events.read_bytes()
        health = core.inspect(events, current + 1)
        if (health["ready"] != 1 or health["waiting"] != 0
                or health["oldest_pending_age_seconds"] != 1
                or health["ledger_remaining"] != core.MAX_EVENTS - 1
                or events.read_bytes() != before):
            raise ValueError("ledger health fixture failed")
    print("PASS isolated delivery health and guarded sampled rearm; no production writes or delivery")


def preview(profile):
    """Inspect the real current feed without delivery, credentials or state writes."""
    try:
        data = read_json(SAMPLE)
        value = effective(data, now())
    except (OSError, ValueError, TypeError, KeyError):
        data, value = {}, {"state": "unavailable"}
    event = notification_event(value, data)
    print(json.dumps({"event": event, "payload": render_event(event, profile)}, indent=2))


def read_journal_health(path, current):
    """Read only the explicitly redacted group-readable sampler handoff."""
    try:
        value = read_json(path)
        return journal_audit.head_health(value, current, MAX_AGE)
    except FileNotFoundError:
        return {"state": "not_observed", "delivery_eligible": False}
    except (OSError, ValueError, TypeError, KeyError):
        return {"state": "invalid_or_unreadable", "delivery_eligible": False}


def parse_sender_settings(raw):
    """Parse only fixed loaded ExecStart argv; never execute or log raw text."""
    if not isinstance(raw, str) or len(raw) > 8192 or raw.count("argv[]=") != 1:
        raise ValueError("sender settings unavailable")
    match = re.search(
        r"path=/usr/bin/python3 ; argv\[\]=/usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify\.py "
        r"send (concise|detailed|verbose|json|debug) (normal|quiet|debug|focused) (1[5-9]|2[0-9]|30)"
        r"(?: (0|10|25|50))? ;", raw)
    if match is None:
        raise ValueError("sender settings unavailable")
    profile, policy, minutes, milestone = match.groups()
    return profile, policy, int(minutes), int(milestone or 0)


def deployed_settings():
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "quietmesh-notify-send.service", "--property=ExecStart", "--value"],
        check=True, capture_output=True, text=True, timeout=5,
    )
    return parse_sender_settings(result.stdout)


def diagnose(state_path, sample_path, event_path, current, policy="normal", minutes=cadence.DEFAULT_MINUTES,
             milestone_percent=0, journal_path=None):
    """Redacted diagnostics: bounded exhausted IDs, no credentials or payloads."""
    if policy not in POLICIES:
        raise ValueError("invalid notification policy")
    data, value = read_effective(sample_path, current)
    report = {"feed": value["state"], "policy": policy,
              "explicit_events": core.inspect(event_path, current),
              "source_cursors": sources.inspect_all(event_path),
              "milestone_percent": cadence.validate_milestone(milestone_percent),
              "progress_interval_seconds": cadence.interval_seconds(minutes)}
    if journal_path is not None:
        report["journal_head"] = read_journal_health(journal_path, current)
    sampled = data.get("sampled_at")
    if type(sampled) in (float, int):
        report["sample_age_seconds"] = round(current - sampled)
    try:
        state = read_json(state_path)
    except FileNotFoundError:
        state = {"last": None, "pending": None}
        report["status_state"] = "not_initialized"
    else:
        report["status_state"] = "initialized"
    pending = state["pending"]
    report["status_pending"] = pending is not None
    report["status_pending_format"] = pending_format(pending)
    report["urgent_burst_limit"] = core.MAX_BURST_EVENTS
    report["urgent_burst_start_window_seconds"] = core.BURST_START_WINDOW_SECONDS
    age = state.get("last_sent_at")
    report["status_last_accepted_age_seconds"] = round(current - age) if type(age) in (float, int) else None
    important = important_transition(value, state["last"])
    changed = meaningful_change(value, state["last"]) or important
    pending_decision = (
        pending_status_decision(pending, state["last"], current, value, policy)
        if pending is not None else None
    )
    report["status_pending_decision"] = pending_decision
    retry = cadence.retry_decision(pending, current) if pending is not None else None
    exhausted = state.get("exhausted")
    report["status_retry_state"] = retry
    report["status_retry_attempts"] = cadence.retry_metadata(pending)[0] if pending is not None else 0
    report["status_exhausted"] = exhausted is not None or retry == "exhausted"
    report["status_retry_in_seconds"] = (
        max(0, math.ceil(cadence.retry_metadata(pending)[1] - current))
        if retry in ("waiting", "ready") else None
    )
    report["status_rearm_decision"] = rearm_decision(state, value, current)
    blocked = (
        retry == "exhausted" and not meaningful_change(value, pending["value"])
        or exhausted is not None and not meaningful_change(value, exhausted["value"])
    )
    milestones = observed_milestones(value, state["last"], milestone_percent)
    report["status_milestones_crossed"] = milestones
    candidate = cadence.decision(changed, important, current, age, policy, minutes, bool(milestones))
    report["status_decision"] = (
        "retry_waiting" if pending_decision == "retry_pending" and retry == "waiting" else
        "retry_pending" if pending_decision == "retry_pending" and retry == "ready" else
        "status_exhausted" if blocked else
        "retry_waiting" if retry == "waiting" and candidate in ("routine_eligible", "milestone_eligible") else
        candidate
    )
    if policy == "focused":
        focus_state, candidates = focus.observe(state.get("focus"), value, current)
        report["focus"] = focus_state
        report["status_milestones_crossed"] = []
        report["status_decision"] = (
            "legacy_pending_hold" if pending is not None and "focus_kind" not in pending else
            "retry_waiting" if pending is not None and retry == "waiting" and pending.get("focus_kind") in candidates else
            candidates[0] if candidates else "focused_suppressed"
        )
        report["status_pending_decision"] = (
            None if pending is None else "retry_pending" if pending.get("focus_kind") in candidates
            else "hold_legacy" if "focus_kind" not in pending else
            "discard_superseded" if focus.reversed_condition(focus_state, pending["focus_kind"]) else "suspended"
        )
    return report


def require_state_mount():
    result = subprocess.run(
        ["/usr/bin/findmnt", "-kn", "-M", "/srv/storage/state", "-t", "ext4", "-o", "LABEL"],
        check=True, capture_output=True, text=True, timeout=5,
    )
    if result.stdout.strip() != "storage_sdcard":
        raise ValueError("notification state mount unavailable")


def require_sender_paused():
    """Rollback preparation is an operator-only maintenance action."""
    for unit, allowed in (("quietmesh-notify-send.timer", {"inactive"}),
                          ("quietmesh-notify-send.service", {"inactive", "failed"})):
        result = subprocess.run(
            ["/usr/bin/systemctl", "show", unit, "--property=ActiveState", "--value"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        if result.stdout.strip() not in allowed:
            raise ValueError("pause timer and wait for sender before rollback")


def enqueue_event(event, profile):
    # Local, explicitly authorized producer only (sender filesystem identity).
    # Never read provider credentials or invoke delivery here.
    require_state_mount()
    os.umask(0o077)
    created = core.enqueue(EVENTS, event, now(), profile)
    print("Explicit notification:", "queued" if created else "already recorded")


def test_event(current):
    """Operator-invoked synthetic transport check, not recovery evidence."""
    instant = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
    identifier = str(uuid.uuid4())
    return {
        "schema": core.SCHEMA, "event_id": identifier, "operation_id": "notification-self-test",
        "correlation_id": identifier, "source": "quietmesh.notification-test", "subject": "delivery",
        "service": "QuietMesh notification", "type": "notification.self_test", "kind": "terminal",
        "state": "completed", "verification": "reported", "severity": "info",
        "headline": "Delivery test", "summary": "Synthetic test only. No recovery operation completed.",
        "details": [], "action_required": False, "action": None, "occurred_at": instant,
        "observed_at": instant, "emitted_at": instant,
        "evidence": [{"source": "quietmesh.notification-test", "reference": "explicit operator self-test"}],
    }


def receipt_test_batch(current):
    """Synthetic normalized receipt; never reads or claims recovery evidence."""
    instant = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
    identifier = str(uuid.uuid4())
    return {"schema": receipts.SCHEMA, "receipts": [{
        "receipt_id": identifier, "operation_id": "notification-receipt-self-test",
        "correlation_id": identifier, "source": "quietmesh.notification-test",
        "subject": "delivery", "service": "QuietMesh receipt test",
        "type": "notification.receipt_self_test", "outcome": "accepted",
        "postcondition": "not_applicable", "verification": "reported", "severity": "info",
        "summary": "Synthetic receipt bridge test only. No recovery operation completed.",
        "details": [], "action": None, "occurred_at": instant,
        "observed_at": instant, "emitted_at": instant,
        "evidence": [{"source": "quietmesh.notification-test", "reference": "explicit synthetic test"}],
    }]}


def enqueue_receipts(batch, since, profile, current):
    require_state_mount()
    os.umask(0o077)
    return receipts.admit(EVENTS, batch, current, since, profile)


def receipt_self_test(profile):
    current = now()
    batch = receipt_test_batch(current)
    since = batch["receipts"][0]["occurred_at"]
    first = enqueue_receipts(batch, since, profile, current)
    replay = enqueue_receipts(batch, since, profile, current)
    if first != {"created": 1, "duplicates": 0, "historical_skipped": 0} or replay != {
        "created": 0, "duplicates": 1, "historical_skipped": 0
    }:
        raise ValueError("unexpected synthetic receipt admission/replay")
    print("Receipt bridge synthetic first admission:", json.dumps(first, sort_keys=True))
    print("Receipt bridge synthetic replay:", json.dumps(replay, sort_keys=True))



def source_self_test():
    """Offline fixture in an isolated temporary ledger, no network or live cursor."""
    current = now()
    receipt = receipt_test_batch(current)["receipts"][0]
    cutoff = receipt["occurred_at"]
    page = {"schema": sources.SCHEMA, "source": "notification.self-test",
            "stream": "synthetic-test", "after_cursor": 0,
            "rows": [{"cursor": 1, "origin": "native", "delivery_eligible": True,
                      "receipt": receipt}]}
    with tempfile.TemporaryDirectory(prefix="quietmesh-source-test-") as directory:
        path = Path(directory) / "events.sqlite3"
        if not sources.activate(path, page["source"], page["stream"], 0, cutoff, current):
            raise ValueError("synthetic activation failed")
        first = sources.admit_page(path, page, current)
        replay = sources.admit_page(path, page, current)
        position = sources.inspect_source(path, page["source"])
        if (first != {"created": 1, "duplicates": 0, "cursor": 1,
                      "historical_skipped": 0, "excluded": 0, "replayed": False}
                or replay != {"created": 0, "duplicates": 0, "cursor": 1,
                              "historical_skipped": 0, "excluded": 0, "replayed": True}
                or position["cursor"] != 1 or core.inspect(path)["pending"] != 1):
            raise ValueError("unexpected source cursor self-test")
        print("PASS synthetic source first admission and cursor:", json.dumps(first, sort_keys=True))
        print("PASS synthetic source replay:", json.dumps(replay, sort_keys=True))
    print("PASS isolated source self-test; no production cursor or phone notification created")



def _delivery_cycle(provider: DeliveryProvider, legacy_status_send, profile, policy, minutes,
                    milestone_percent, state_path, sample_path, events_path, wall_clock, monotonic_clock,
                    *, progress_path=None, ingest=None, progress_dispatch=None):
    """Shared sender lock and terminal-first arbitration."""
    cadence.interval_seconds(minutes)
    cadence.validate_milestone(milestone_percent)
    with sender_lock(state_path):
        return _delivery_cycle_locked(provider, legacy_status_send, profile, policy, minutes,
                                      milestone_percent, state_path, sample_path, events_path,
                                      wall_clock, monotonic_clock, progress_path=progress_path,
                                      ingest=ingest, progress_dispatch=progress_dispatch)


def _delivery_cycle_locked(provider, legacy_status_send, profile, policy, minutes, milestone_percent,
                           state_path, sample_path, events_path, wall_clock, monotonic_clock,
                           *, progress_path=None, ingest=None, progress_dispatch=None):
    """Caller owns the exact sender lock through admission, I/O and settlement."""
    cycle_started = monotonic_clock() if progress_dispatch is not None else None
    terminal_result = ingest() if ingest is not None else None
    result = core.dispatch_burst(events_path, provider.send, wall_clock, monotonic_clock)
    if result["accepted"]:
        print("Explicit notifications: provider accepted", result["accepted"], "stop:", result["stop"])
        return "explicit_accepted"
    changed = reconcile(state_path, sample_path, wall_clock(), provider.send, profile, policy, minutes,
                        legacy_send=legacy_status_send, milestone_percent=milestone_percent)
    print("Recovery notification:", "delivered" if changed else "no sampled status delivery")
    if progress_path is None and progress_dispatch is None:
        return None
    if changed:
        return "sampled_accepted"
    if result["stop"] != "empty" or core.inspect(events_path)["pending"]:
        return "explicit_pending"
    try:
        state = read_json(state_path)
    except FileNotFoundError:
        return "sampled_uninitialized"
    if state["pending"] is not None and policy != "focused":
        return "sampled_pending"
    if progress_dispatch is not None:
        return progress_dispatch(terminal_result, cycle_started)
    return progress_state.dispatch_one(progress_path, provider.send, wall_clock, monotonic_clock,
                                       policy, minutes, milestone_percent, profile)


def routed_delivery_cycle(expected_authority, resolve_credential, profile, policy, minutes, milestone_percent,
                          state_path, sample_path, events_path, wall_clock, monotonic_clock,
                          *, ingest=None, trusted_progress_dispatch=None, control_guard=None):
    """Dormant host integration seam; no CLI, default sender or unit invokes it.

    The host must provide authenticated admission and progress rechecks. Pass
    the same bounded route to all delivery paths; no legacy payload fallback.
    """
    cadence.interval_seconds(minutes)
    cadence.validate_milestone(milestone_percent)
    with locked_authority(state_path, sender_lock) as authority:
        provider = authority.bind(expected_authority, resolve_credential, control_guard=control_guard)
        try:
            pending = read_json(state_path)["pending"]
        except FileNotFoundError:
            pending = None
        if pending is not None and pending_format(pending) != "neutral":
            raise ValueError("legacy status requires existing provider; routed sender held")
        callback = None
        if trusted_progress_dispatch is not None:
            def callback(result, started):
                return trusted_progress_dispatch(result, started, provider.send)
        return _delivery_cycle_locked(provider, None, profile, policy, minutes,
                                      milestone_percent, state_path, sample_path, events_path,
                                      wall_clock, monotonic_clock, ingest=ingest, progress_dispatch=callback)


def progress_callback(send, profile, policy, minutes, milestone_percent):
    def callback(result, started):
        try:
            outcome = progress_runtime.run(ACTIVATION_ROOT, EVENTS, PROGRESS_STATE,
                eligible_progress_pair, result, send, now, time.monotonic,
                started + 40, policy, minutes, milestone_percent, profile)
            if outcome not in ("dormant", "no_ready"):
                print("Trusted progress:", outcome, flush=True)
            return outcome
        except Exception as exc:  # noqa: BLE001 - keep existing delivery independent.
            print("HOLD trusted progress:", safe_failure(exc), flush=True)
            return "held"
    return callback


def delivery_cycle(provider: DeliveryProvider, legacy_status_send=None, profile="concise",
                   policy="normal", minutes=cadence.DEFAULT_MINUTES, milestone_percent=0, *, bounded_progress_send=None):
    """Production progress requires its own owner gate and bounded provider."""
    callback = (progress_callback(bounded_progress_send, profile, policy, minutes, milestone_percent)
                if bounded_progress_send is not None else None)
    _delivery_cycle(provider, legacy_status_send, profile, policy, minutes, milestone_percent,
                    STATE, SAMPLE, EVENTS, now, time.monotonic,
                    ingest=lambda: poll_trusted_source(profile), progress_dispatch=callback)


def load_provider_credentials():
    creds = Path(os.environ["CREDENTIALS_DIRECTORY"])
    return ((creds / "origin").read_text().strip(),
            (creds / "token").read_text().removesuffix("\n"))


def sender(profile="concise", policy="normal", minutes=cadence.DEFAULT_MINUTES, milestone_percent=0):
    cadence.interval_seconds(minutes)
    cadence.validate_milestone(milestone_percent)
    path = ACTIVATION_ROOT / route_host.CONTROL
    with locked_authority(STATE, sender_lock) as authority:
        provider = route_host.selection(authority, path, now, log_root=STATE.parent / "provider-log")
        legacy = None
        if provider is None:
            credentials = load_provider_credentials()
            original = gotify.GotifyProvider(*credentials)

            def guarded(send):
                def checked(presentation):
                    route_host.legacy_allowed(authority, path)
                    return send(presentation)
                return checked

            class LegacyProvider:
                send = staticmethod(guarded(original.send))

            provider = LegacyProvider()
            legacy = guarded(original.send_legacy_sample)
            progress_send = guarded(gotify.BoundedGotifyProvider(*credentials).send)
        else:
            try:
                pending = read_json(STATE)["pending"]
            except FileNotFoundError:
                pending = None
            if pending is not None and pending_format(pending) != "neutral":
                raise ValueError("legacy pending status prevents managed routing")
            progress_send = provider.send
        callback = progress_callback(progress_send, profile, policy, minutes, milestone_percent)
        return _delivery_cycle_locked(provider, legacy, profile, policy, minutes, milestone_percent,
                                      STATE, SAMPLE, EVENTS, now, time.monotonic,
                                      ingest=lambda: poll_trusted_source(profile), progress_dispatch=callback)


def route_snapshot():
    """Stable, redacted cutover evidence; no age counters or message bodies."""
    profile, policy, minutes, milestone = deployed_settings()
    current = now()
    report = diagnose(STATE, SAMPLE, EVENTS, current, policy, minutes, milestone, JOURNAL_HEAD)
    ready = progress_runtime.inventory(ACTIVATION_ROOT, EVENTS, PROGRESS_STATE, eligible_progress_pair, current)
    terminal = activation.inventory(ACTIVATION_ROOT, EVENTS, PROGRESS_STATE)
    if (report["feed"] != "observed" or not 0 <= report.get("sample_age_seconds", -1) <= MAX_AGE
            or terminal.get("state") != "active" or ready.get("state") != "active"
            or ready.get("producer_contract_eligible") is not True
            or ready.get("fresh_eligible_scopes") != 0
            or ready.get("terminal_cursor") != terminal.get("cursor")):
        raise ValueError("route review source not fresh, coupled and idle")
    progress_info = progress_state.inspect(PROGRESS_STATE)
    return {
        "profile": profile, "policy": policy, "minutes": minutes, "milestone": milestone,
        "terminal_cursor": terminal["cursor"], "source_cursors": report["source_cursors"],
        "explicit_events": {key: report["explicit_events"][key]
                            for key in ("initialized", "pending", "exhausted", "accepted")},
        "progress_state_inventory": {key: progress_info[key] for key in (
            "state", "pending_scopes", "exhausted_scopes", "fenced_pending_scopes",
            "retired_pending_scopes", "terminal_fences", "scopes", "retired_scopes")},
        **{key: report[key] for key in ("status_state", "status_pending", "status_pending_format",
                                      "status_exhausted", "status_retry_attempts")},
    }


def route_admin(action, raw):
    """Pause required; private JSON from stdin, no credentials or output destinations."""
    require_state_mount()
    require_sender_paused()
    if not 0 < len(raw) <= 65536:
        raise ValueError("route request size")
    value = json.loads(raw, object_pairs_hook=adapters.unique)
    allowed = {"target", "prior"} | ({"review"} if action == "route-apply" else set())
    if not isinstance(value, dict) or set(value) != allowed:
        raise ValueError("route request shape")
    with locked_authority(STATE, sender_lock) as authority:
        require_sender_paused()
        if value["target"].get("provider") == "local_log" and value["target"].get("destination") != {
                "directory": str(STATE.parent / "provider-log")}:
            raise ValueError("local log must use dedicated sender provider-log directory")
        if action == "route-review":
            return route_host.request_for_review(authority, value["target"], route_snapshot(),
                                                 int(now()), value["prior"])
        return route_host.apply_review(authority, ACTIVATION_ROOT / route_host.CONTROL, value["target"],
                                       value["review"], route_snapshot, now, value["prior"])


def route_inventory():
    with locked_authority(STATE, sender_lock) as authority:
        return route_host.inventory(authority, ACTIVATION_ROOT / route_host.CONTROL)


def bounded_canary(state_path, provider, *, legacy_control=None):
    """Explicit one-shot synthetic delivery; no production queue or cursor changes."""
    with locked_authority(state_path, sender_lock) as authority:
        if legacy_control is not None:
            route_host.legacy_allowed(authority, legacy_control)
        identifier = str(uuid.uuid4())
        presentation = {"title": "QuietMesh bounded provider test (synthetic only)",
                        "body": "No recovery operation completed. Canary ID: " + identifier,
                        "severity": "info"}
        print("Synthetic bounded provider attempt:", identifier, flush=True)
        if provider.send(presentation) is not None:
            raise gotify.ProviderOutcomeUnknown("unexpected provider response")
        print("PASS bounded provider HTTP acceptance:", identifier,
              "; phone receipt requires operator confirmation", flush=True)
        return identifier


def admit_terminal_page(state_path, events_path, progress_path, page, fences, current, profile="concise"):
    """Dormant trusted-adapter entrypoint: same lock as normal delivery."""
    with sender_lock(state_path):
        return sources.admit_page_with_fences(events_path, progress_path, page, fences, current, profile)


def eligible_snapshot(current):
    import grp
    import pwd

    return trusted_source.read_snapshot(ELIGIBLE_ROOT, pwd.getpwnam("runner").pw_uid,
                                        grp.getgrnam("quietmesh-notify").gr_gid, ELIGIBLE_SOURCE, current)


def cutover_snapshot(current):
    # A concurrently developed standalone admission path uses this marker.
    # Never run two ownership schemes against the same durable source cursor.
    if (ELIGIBLE_ROOT / "approval.json").exists() or (ELIGIBLE_ROOT / "approval.json").is_symlink():
        raise trusted_source.TrustHold("alternate_approval")
    return eligible_snapshot(current)


def poll_trusted_source(profile):
    try:
        result = activation.poll(ACTIVATION_ROOT, EVENTS, PROGRESS_STATE, cutover_snapshot, now(), profile)
        if result["state"] == "active":
            print("Trusted terminal source:", json.dumps(result, sort_keys=True), flush=True)
        return result
    except Exception as exc:  # noqa: BLE001 - source holds must not suppress existing delivery.
        print("HOLD trusted terminal source; existing delivery continues:", safe_failure(exc), flush=True)


def control_trusted_source(action, expected=None):
    require_state_mount()
    if os.geteuid() != 0:
        raise ValueError("owner authorization required")

    def sender_action(mode):
        subprocess.run(["/usr/sbin/runuser", "-u", "quietmesh-notify", "-g", "quietmesh-notify", "--",
                        "/usr/bin/python3", "-IB", str(Path(__file__).resolve()), mode],
                       check=True, timeout=30)

    return activation.control(ACTIVATION_ROOT, action, cutover_snapshot, now(),
                              initialize=sender_action, expected=expected)


def trusted_source_review():
    """Read-only candidate from a separate local producer, never audit v1."""
    if not ELIGIBLE_ROOT.exists() and not ELIGIBLE_ROOT.is_symlink():
        return {"state": "not_provisioned", "activation_authorized": False,
                "production_cursor_advanced": False, "events_enqueued": 0}
    current = now()
    value = eligible_snapshot(current)
    return {"state": "eligible_contract_review", "candidate": trusted_source.candidate(value, current),
            "activation_authorized": False, "production_cursor_advanced": False, "events_enqueued": 0}


def eligible_progress_pair(current):
    import grp
    import pwd

    terminal = cutover_snapshot(current)
    snapshot = trusted_source.read_publication(ELIGIBLE_ROOT, pwd.getpwnam("runner").pw_uid,
                                               grp.getgrnam("quietmesh-notify").gr_gid, "progress.json")
    return terminal, snapshot


def control_progress(action, expected=None):
    require_state_mount()

    def verify(mode):
        subprocess.run(["/usr/sbin/runuser", "-u", "quietmesh-notify", "-g", "quietmesh-notify", "--",
                        "/usr/bin/python3", "-IB", str(Path(__file__).resolve()), mode],
                       check=True, timeout=30)

    return progress_runtime.control(ACTIVATION_ROOT, action, eligible_progress_pair, now(),
                                    verify=verify, expected=expected)


def trusted_progress_review():
    """Separate authenticated progress publication; never enable dispatch."""
    import grp
    import pwd

    if not ELIGIBLE_ROOT.exists() and not ELIGIBLE_ROOT.is_symlink():
        return {"state": "producer_not_provisioned", "producer_contract_eligible": False,
                "activation_authorized": False, "delivery_eligible": False}
    path = ELIGIBLE_ROOT / "public/progress.json"
    if not path.exists() and not path.is_symlink():
        return {"state": "progress_not_provisioned", "producer_contract_eligible": False,
                "activation_authorized": False, "delivery_eligible": False}
    return progress_source.review(ELIGIBLE_ROOT, pwd.getpwnam("runner").pw_uid,
                                  grp.getgrnam("quietmesh-notify").gr_gid, ELIGIBLE_SOURCE, now())


def paired_integration_self_test():
    """Isolated eligible publisher, future-only cutoff, paired archive and replay."""
    current = 1798271000
    stamp = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="quietmesh-pair-") as directory:
        root = Path(directory)
        events, progress_path, state = (root / name for name in ("events", "progress", "state"))
        source = "fixture.source"
        snapshot = {"schema": trusted_source.SCHEMA, "source": source, "stream": "a" * 32,
                    "published_at": stamp, "rows": []}
        approval = {**trusted_source.candidate(snapshot, current), "activation_authorized": True}
        sources.activate(events, source, snapshot["stream"], 0, approval["cutoff"], current)
        events.chmod(0o600)
        receipt = receipt_test_batch(current)["receipts"][0]
        receipt["source"] = source
        fence = {name: receipt[name] for name in
                 ("source", "receipt_id", "operation_id", "correlation_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        snapshot["rows"].append({"row": {"cursor": 1, "origin": "native", "delivery_eligible": True,
                                         "receipt": receipt}, "fence": fence})
        with sender_lock(state):
            report = trusted_source.admit_verified_snapshot(events, progress_path, snapshot, approval, current)
            saved = archive.export_pair(events, progress_path, root / "archives")
        checked = archive.verify_pair(root / "archives" / saved["archive"], rehearse=True)
        if (report["created"] != 1 or report["cursor"] != 1 or checked["paired_terminal_events"] != 1
                or not checked["restore_rehearsed"] or checked["production_restore"]):
            raise ValueError("paired integration fixture failed")
        with sender_lock(state):
            if trusted_source.admit_verified_snapshot(events, progress_path, snapshot, approval, current)["created"]:
                raise ValueError("trusted source replay fixture failed")
        snapshot["rows"][0]["row"]["receipt"]["summary"] = "Changed fixture"
        try:
            with sender_lock(state):
                trusted_source.admit_verified_snapshot(events, progress_path, snapshot, approval, current)
        except trusted_source.TrustHold:
            pass
        else:
            raise ValueError("trusted source drift fixture failed")
    print("PASS isolated trusted source cutoff, prefix binding, paired terminal admission and paired restore; no production activation or delivery")


def activation_self_test():
    """Exercise the real local control/poll path with an isolated memory provider."""
    current = 1798271000
    stamp = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
    uid = os.geteuid()
    with tempfile.TemporaryDirectory(prefix="quietmesh-activation-") as directory:
        root = Path(directory)
        config, events, progress_path, state = (root / name for name in ("config", "events", "progress", "state"))
        source = "fixture.source"
        snapshot = {"schema": trusted_source.SCHEMA, "source": source, "stream": "a" * 32,
                    "published_at": stamp, "rows": []}

        def load_snapshot(_):
            return snapshot

        def initialize(mode):
            with sender_lock(state):
                activation.initialize_source(config, mode, events, progress_path, load_snapshot, current, uid)

        def control(action, expected=None):
            return activation.control(config, action, load_snapshot, current, initialize, expected, uid)

        def poll():
            return activation.poll(config, events, progress_path, load_snapshot, current, uid=uid)

        with closing(core.connect(events)):
            pass
        events.chmod(0o600)
        if poll()["state"] != "not_authorized":
            raise ValueError("unauthorized source fixture failed")
        candidate = control("prepare")
        if poll()["state"] != "not_authorized" or sources.inspect_all(events)["count"]:
            raise ValueError("review changed state")
        control("activate", candidate["candidate_sha256"])
        receipt = receipt_test_batch(current)["receipts"][0]
        receipt["source"] = source
        fence = {name: receipt[name] for name in
                 ("source", "receipt_id", "operation_id", "correlation_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        snapshot["rows"].append({"row": {"cursor": 1, "origin": "native", "delivery_eligible": True,
                                         "receipt": receipt}, "fence": fence})

        class MemoryProvider:
            def __init__(self):
                self.accepted = []

            def send(self, presentation):
                self.accepted.append(presentation)

        provider = MemoryProvider()
        _delivery_cycle(provider, None, "concise", "normal", 15, 0, state, root / "sample", events,
                        lambda: current, lambda: 100, ingest=poll)
        if len(provider.accepted) != 1 or core.inspect(events)["accepted"] != 1 or poll()["created"]:
            raise ValueError("trusted poll delivery or dedup fixture failed")
        control("pause")
        if poll()["state"] != "paused":
            raise ValueError("pause fixture failed")
        control("resume")
        if poll()["cursor"] != 1:
            raise ValueError("resume cursor fixture failed")
        progress_path.unlink()
        try:
            poll()
        except (ValueError, OSError):
            pass
        else:
            raise ValueError("lost progress half was not held")
        if progress_path.exists():
            raise ValueError("scheduled polling recreated a missing half")
    print("PASS isolated owner approval, sender poll, replay-safe local admission, pause/resume and missing-half hold; no production delivery")


def provider_self_test():
    """Offline alternate provider and Gotify serialization; no network or credentials."""
    class MemoryProvider:
        def __init__(self):
            self.accepted = []

        def send(self, presentation):
            self.accepted.append(presentation)

    current = 1798271000
    event = test_event(current)
    provider = MemoryProvider()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "events"
        core.enqueue(path, event, current, "json")
        if core.dispatch_one(path, current, provider.send) != "accepted":
            raise ValueError("provider contract fixture failed")
        if (len(provider.accepted) != 1
                or json.loads(provider.accepted[0]["body"]) != event
                or core.inspect(path)["accepted"] != 1):
            raise ValueError("alternate provider fixture failed")
        presentation = provider.accepted[0]
        wire = gotify.payload(presentation)
        if wire != {"title": presentation["title"], "message": presentation["body"],
                    "priority": 4}:
            raise ValueError("Gotify mapping fixture failed")
    print("PASS isolated provider contract and Gotify mapping; no network, credentials or delivery")


def wave_self_test():
    """Isolated neutral sample, rollback and urgent burst; no external I/O."""
    current = 1798271000
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        state, sample, events = root / "state", root / "sample", root / "events"
        # Missing feed yields a genuine synthetic observer-unavailable status,
        # not a terminal operation claim.
        def fail(_):
            raise TimeoutError("fixture ambiguity")

        try:
            reconcile(state, sample, current, fail)
        except TimeoutError:
            pass
        else:
            raise ValueError("neutral retry fixture failed")
        pending = read_json(state)["pending"]
        if pending_format(pending) != "neutral" or pending["attempts"] != 1:
            raise ValueError("neutral persistence fixture failed")
        expected = gotify.payload(pending["presentation"])
        if prepare_gotify_rollback(state) != "converted":
            raise ValueError("rollback fixture failed")
        legacy = read_json(state)["pending"]
        if (pending_format(legacy) != "legacy_payload" or legacy["payload"] != expected
                or legacy["attempts"] != 1 or legacy["next_at"] != pending["next_at"]):
            raise ValueError("rollback retry metadata fixture failed")
        sent = []
        if not reconcile(state, sample, current + 60, fail, legacy_send=sent.append) or sent != [expected]:
            raise ValueError("legacy replay fixture failed")
        for _ in range(core.MAX_BURST_EVENTS + 1):
            core.enqueue(events, test_event(current), current)
        accepted = []
        first = core.dispatch_burst(events, accepted.append, lambda: current, lambda: 0)
        second = core.dispatch_burst(events, accepted.append, lambda: current, lambda: 0)
        if (first != {"accepted": core.MAX_BURST_EVENTS, "stop": "event_limit"}
                or second != {"accepted": 1, "stop": "empty"}
                or len(accepted) != core.MAX_BURST_EVENTS + 1
                or core.inspect(events)["pending"] != 0):
            raise ValueError("bounded urgent drain fixture failed")
    print("PASS isolated neutral sampled persistence, legacy rollback and bounded urgent drain; no production delivery")


def lifecycle_self_test():
    """Temporary ledger and cursor facts; no archive, upstream call or network."""
    current = 1798271000
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "events"
        if sources.inspect_all(path)["state"] != "not_activated" or path.exists():
            raise ValueError("inactive source fixture failed")
        event = test_event(current)
        core.enqueue(path, event, current)
        if core.dispatch_one(path, current, lambda _: None) != "accepted":
            raise ValueError("accepted lifecycle fixture failed")
        health = core.inspect(path, current + core.RETENTION_REVIEW_SECONDS)
        if (health["active_remaining"] != core.MAX_EVENTS
                or health["retained_remaining"] != core.MAX_RETAINED_EVENTS - 1
                or health["accepted_older_than_30d"] != 1
                or core.enqueue(path, event, current)):
            raise ValueError("retention and dedup fixture failed")
        stamp = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
        sources.activate(path, "fixture.lifecycle", "fixture-stream", 0, stamp, current)
        before = path.read_bytes()
        report = sources.inspect_all(path)
        if (report["count"] != 1 or report["cursors"][0]["current"] != 0
                or report["upstream_freshness"] != "not_checked" or path.read_bytes() != before):
            raise ValueError("source inventory fixture failed")
        if (cadence.crossed_milestones(4, 6, 54, 10) != [10]
                or cadence.decision(True, False, current, current, "normal", milestone=True) != "milestone_eligible"
                or cadence.decision(True, False, current, current, "quiet", milestone=True) != "routine_suppressed"):
            raise ValueError("milestone fixture failed")
    print("PASS isolated ledger lifecycle, cursor inventory and milestone policy; no production writes or delivery")


def archive_self_test():
    """Private isolated ledger export, verification and disposable restore."""
    current = 1798271000
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / "events"
        event = test_event(current)
        core.enqueue(path, event, current)
        path.chmod(0o600)
        core.dispatch_one(path, current, lambda _: None)
        stamp = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
        sources.activate(path, "fixture.archive", "fixture-stream", 0, stamp, current)
        before = path.read_bytes()
        saved = archive.export_snapshot(path, root / "archives")
        report = archive.verify_archive(root / "archives" / saved["archive"], rehearse=True)
        if (report["counts"]["accepted"] != 1 or report["source_count"] != 1
                or not report["restore_rehearsed"] or path.read_bytes() != before
                or core.enqueue(path, event, current)):
            raise ValueError("archive fixture failed")
    print("PASS isolated ledger export and restore rehearsal; no production writes or delivery")


def integration_self_test():
    """Synthetic lifecycle across source, retry, archive, restore and provider boundary."""
    current = 1798271000
    cutoff = dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat()
    source = "notification.integration-fixture"
    stream = "synthetic-integration"
    accepted = receipt_test_batch(current)["receipts"][0]
    failed = receipt_test_batch(current)["receipts"][0]
    failed.update(outcome="failed", postcondition="failed", severity="error")
    held = receipt_test_batch(current)["receipts"][0]
    held.update(postcondition="unknown")
    old = receipt_test_batch(current - 60)["receipts"][0]
    rows = [{"cursor": index, "origin": "native", "delivery_eligible": True, "receipt": item}
            for index, item in enumerate((old, accepted, failed, held), 1)]
    rows.append({"cursor": 5, "origin": "historical", "delivery_eligible": False,
                 "receipt_id": "fixture-historical"})
    page = {"schema": sources.SCHEMA, "source": source, "stream": stream, "after_cursor": 0, "rows": rows}

    def fail(_presentation):
        raise OSError("isolated provider failure")

    with tempfile.TemporaryDirectory(prefix="quietmesh-integration-") as directory:
        root = Path(directory)
        path = root / "events.sqlite3"
        sources.activate(path, source, stream, 0, cutoff, current)
        path.chmod(0o600)
        first = sources.admit_page(path, page, current)
        if first != {"created": 3, "duplicates": 0, "cursor": 5, "historical_skipped": 1,
                     "excluded": 1, "replayed": False}:
            raise ValueError("integration cutoff fixture failed")
        try:
            core.dispatch_one(path, current, fail)
        except OSError:
            pass
        else:
            raise ValueError("integration retry fixture did not fail")
        before = core.inspect(path, current)
        if before["waiting"] != 1 or before["ready"] != 2:
            raise ValueError("integration retry state failed")
        saved = archive.export_snapshot(path, root / "archives")
        bundle = root / "archives" / saved["archive"]
        if not archive.verify_archive(bundle, rehearse=True)["restore_rehearsed"]:
            raise ValueError("integration archive verification failed")
        restored = root / "restored.sqlite3"
        # Rehearse using the same exact SQLite backup copy into a disposable ledger.
        with closing(archive.open_readonly(bundle / "ledger.sqlite3")) as db:
            archive.copy_db(db, restored, time.monotonic() + archive.MAX_SECONDS)
        if not sources.admit_page(restored, page, current)["replayed"]:
            raise ValueError("integration restored cursor replay failed")
        sent = []
        result = core.dispatch_burst(restored, sent.append, lambda: current, lambda: 0)
        if result != {"accepted": 2, "stop": "waiting"}:
            raise ValueError("integration ready drain failed")
        result = core.dispatch_burst(restored, sent.append, lambda: current + 60, lambda: 0)
        if result != {"accepted": 1, "stop": "empty"} or len(sent) != 3:
            raise ValueError("integration retry drain failed")
        if not sources.admit_page(restored, page, current + 60)["replayed"]:
            raise ValueError("integration terminal replay failed")
        titles = {item["title"].split(" · ")[-1] for item in sent}
        if titles != {"Operation accepted", "Operation failed", "Completion held"}:
            raise ValueError("integration rendered outcome mismatch")
        if core.inspect(restored)["accepted"] != 3 or core.inspect(path, current) != before:
            raise ValueError("integration original ledger or acceptance mismatch")
    print("PASS isolated source cutoff, retry, archive/restore, replay and provider-neutral drain; no production delivery")


def progress_state_self_test():
    """Temporary durable operation state, restart replay and terminal fence."""
    current = 1798271000
    first = {"schema": progress.SCHEMA, "source": "fixture.progress", "operation_id": "copy-one",
             "correlation_id": "fixture-correlation", "attempt": 1, "phase": "copy",
             "phase_label": "Copying", "sequence": 1, "service": "Fixture",
             "subject": "Synthetic data", "state": "running", "unit": "items",
             "completed": 10, "total": 100,
             "observed_at": dt.datetime.fromtimestamp(current - 60, dt.timezone.utc).isoformat(),
             "emitted_at": dt.datetime.fromtimestamp(current - 60, dt.timezone.utc).isoformat(),
             "evidence": [{"source": "fixture.progress", "reference": "isolated fixture"}]}
    second = dict(first, completed=30, sequence=2,
                  observed_at=dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat(),
                  emitted_at=dt.datetime.fromtimestamp(current, dt.timezone.utc).isoformat())
    other = dict(first, operation_id="copy-two")
    with tempfile.TemporaryDirectory(prefix="quietmesh-progress-state-") as directory:
        path = Path(directory) / "progress.sqlite3"
        if progress_state.inspect(path)["state"] != "not_initialized" or path.exists():
            raise ValueError("progress state initialization fixture failed")
        progress_state.record(path, first, current - 60)
        if not progress_state.record_acceptance(path, first, current - 60, current):
            raise ValueError("progress acceptance fixture failed")
        progress_state.record(path, other, current)
        recorded = progress_state.record(path, second, current, milestone_percent=10)
        replay = progress_state.record(path, second, current, milestone_percent=10)
        if (recorded["preview"] != replay["preview"] or replay["state"] != "replayed"
                or replay["preview"]["milestones_crossed"] != [20, 30]):
            raise ValueError("durable progress replay fixture failed")
        receipt = {name: first[name] for name in progress_state.ATTEMPT_KEYS}
        receipt.update(receipt_id="fixture-terminal", outcome="completed", occurred_at=second["observed_at"])
        progress_state.fence_attempt(path, receipt, current)
        if (progress_state.record(path, second, current)["state"] != "terminal_fenced"
                or progress_state.record(path, other, current)["state"] != "replayed"
                or progress_state.record(path, dict(second, attempt=2), current)["state"] != "recorded"):
            raise ValueError("progress terminal fence fixture failed")
        report = progress_state.inspect(path)
        if report["scopes"] != 3 or report["fenced_scopes"] != 1 or report["delivery_eligible"]:
            raise ValueError("progress state inspection fixture failed")
        # Same disposable database: exact claim, coalescing, persisted backoff,
        # and terminal suppression; no network or provider invoked.
        if progress_state.queue(path, other, current)["pending"] != "queued":
            raise ValueError("progress pending fixture failed")
        claim = progress_state.claim(path, current)
        if claim is None or claim["attempt"] != 1 or claim["delivery_eligible"]:
            raise ValueError("progress claim fixture failed")
        progress_state.settle(path, other, claim["token"], current + 1, False)
        newer = dict(second, operation_id="copy-two")
        progress_state.queue(path, newer, current + 1)
        if progress_state.claim(path, current + 59) is not None:
            raise ValueError("progress retry boundary fixture failed")
        retry = progress_state.claim(path, current + 60)
        if retry is None or retry["attempt"] != 2 or retry["observation"] != newer:
            raise ValueError("progress coalescing fixture failed")
        if not progress_state.settle(path, newer, retry["token"], current + 61, True):
            raise ValueError("progress exact claim acceptance fixture failed")
        if progress_state.inspect(path)["pending_scopes"] != 0:
            raise ValueError("progress pending cleanup fixture failed")

        phase = dict(second, phase="verify", operation_id="copy-two")
        progress_state.queue(path, phase, current + 61)
        retirement = {**{field: phase[field] for field in progress.IDENTITY},
                      "sequence": phase["sequence"], "observation_sha256": progress_state.observation_digest(phase),
                      "receipt_id": "fixture-retired-phase", "occurred_at": phase["emitted_at"]}
        if not progress_state.retire_scope(path, retirement, current + 61):
            raise ValueError("progress retirement fixture failed")
        if progress_state.queue(path, phase, current + 61)["state"] != "phase_retired":
            raise ValueError("progress retirement replay fixture failed")
        root = Path(directory) / "progress-archives"
        saved = archive.export_progress(path, root)
        restored = archive.verify_progress(root / saved["archive"], rehearse=True)
        if (saved["counts"]["retirements"] != 1 or saved["counts"]["fences"] != 1
                or not restored["restore_rehearsed"] or restored["production_restore"]):
            raise ValueError("progress archive fixture failed")

        # A second isolated scope exercises the serialized transport boundary.
        dispatch_sample = dict(second, operation_id="copy-three")
        progress_state.queue(path, dispatch_sample, current + 61)
        sent = []
        def ambiguous(presentation):
            sent.append(presentation)
            raise TimeoutError("fixture provider acknowledgement lost")
        if progress_state.dispatch_one(path, ambiguous, lambda: current + 61, lambda: 100) != "provider_outcome_unknown":
            raise ValueError("progress ambiguous provider fixture failed")
        if progress_state.dispatch_one(path, sent.append, lambda: current + 120, lambda: 100) != "no_ready":
            raise ValueError("progress durable retry window fixture failed")
        if (progress_state.dispatch_one(path, sent.append, lambda: current + 121, lambda: 100) != "accepted"
                or len(sent) != 2 or sent[0] != sent[1]):
            raise ValueError("progress serialized provider fixture failed")
        # Rehearse the exact controller sender arbitration using only disposable files.
        sample_path, state_path, events_path = (Path(directory) / name for name in
                                               ("sample-status", "sender-status", "sender-events"))
        arbitration_sample = dict(second, operation_id="copy-four")
        progress_state.queue(path, arbitration_sample, current + 121)
        write_json(sample_path, unavailable_sample(current + 121), 0o640)
        provider = type("FixtureProvider", (), {"send": lambda self, item: sent.append(item)})()
        def cycle():
            return _delivery_cycle(provider, None, "concise", "normal", 15, 0,
                                   state_path, sample_path, events_path,
                                   lambda: current + 121, lambda: 100, progress_path=path)
        core.enqueue(events_path, test_event(current + 121), current + 121)
        if cycle() != "explicit_accepted" or cycle() != "sampled_accepted" or cycle() != "accepted":
            raise ValueError("shared sender arbitration fixture failed")
        with sender_lock(state_path):
            try:
                cycle()
            except SenderBusy:
                pass
            else:
                raise ValueError("shared sender lock fixture failed")
        try:
            # Invalid scheme rejects before network access, in a real isolated child.
            gotify.BoundedGotifyProvider("file:///invalid", "synthetic-only").send(
                {"title": "Fixture", "body": "Fixture", "severity": "info"})
        except gotify.ProviderOutcomeUnknown:
            pass
        else:
            raise ValueError("bounded worker rejection fixture failed")
        # Exact correlated terminal event + fence + source cursor commit together.
        terminal_events = Path(directory) / "terminal-events.sqlite3"
        terminal_progress = Path(directory) / "terminal-progress.sqlite3"
        stamp = dt.datetime.fromtimestamp(current + 121, dt.timezone.utc).isoformat()
        receipt = receipt_test_batch(current + 121)["receipts"][0]
        receipt.update(source=arbitration_sample["source"], operation_id=arbitration_sample["operation_id"],
                       correlation_id=arbitration_sample["correlation_id"])
        fence = {name: arbitration_sample[name] for name in progress_state.ATTEMPT_KEYS}
        fence.update(receipt_id=receipt["receipt_id"], outcome="completed", occurred_at=stamp)
        page = {"schema": sources.SCHEMA, "source": "fixture.source", "stream": "fixture-stream",
                "after_cursor": 0, "rows": [{"cursor": 1, "origin": "native",
                                             "delivery_eligible": True, "receipt": receipt}]}
        sources.activate(terminal_events, page["source"], page["stream"], 0, stamp, current + 121)
        terminal_events.chmod(0o600)
        progress_state.queue(terminal_progress, arbitration_sample, current + 121)
        result = admit_terminal_page(state_path, terminal_events, terminal_progress,
                                     page, [fence], current + 121)
        replay = admit_terminal_page(state_path, terminal_events, terminal_progress,
                                     page, [fence], current + 121)
        if (result["created"] != 1 or result["cursor"] != 1 or not replay["replayed"]
                or progress_state.inspect(terminal_progress)["terminal_fences"] != 1
                or progress_state.dispatch_one(terminal_progress, sent.append,
                                               lambda: current + 121, lambda: 100) != "no_ready"):
            raise ValueError("paired terminal admission fixture failed")
        readiness = progress_state.dispatch_readiness(progress_state.inspect(path))
        if readiness["live_dispatch_enabled"] or readiness["activation_authorized"]:
            raise ValueError("progress activation readiness fixture failed")

    print("PASS isolated durable progress baselines, concurrent scopes, replay, terminal fence, coalescing, retry, retirement, archive restore, serialized mock dispatch, shared sender arbitration, isolated worker rejection and atomic terminal fence/admission; no production delivery attempted")


def readiness_self_test():
    """Synthetic head, shadow prefix, freshness and loaded settings only."""
    stamp = "2026-12-26T00:00:00Z"
    current = journal_audit.utc(stamp).timestamp() + 10
    page = {"ok": True, "canonical_ledger": "connected_snapshot", "schema": journal_audit.SCHEMA,
            "stream": "a" * 32, "published_at": stamp, "age_seconds": 10,
            "after_cursor": 0, "last_cursor": 0, "total": 0, "truncated": False,
            "rows": [], "live": False, **dict.fromkeys(journal_audit.FLAGS, False)}
    audit = journal_audit.JournalAudit()
    audit.accept(page)
    baseline = journal_audit.checkpoint_from_report(audit.report())
    head = journal_audit.head_projection(page, current, baseline)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "head.json"
        write_json(path, head, 0o640)
        before = path.read_bytes()
        report = read_journal_health(path, current)
        if (report["continuity"] != "prefix_verified" or report["reported_total"] != 0
                or report["delivery_eligible"] or path.read_bytes() != before
                or read_journal_health(path, current + 301)["state"] != "stale"):
            raise ValueError("head readiness fixture failed")
    raw = ("{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -IB "
           "/usr/local/libexec/quietmesh-recovery-notify.py send concise normal 15 10 ; ignore_errors=no ; }")
    if parse_sender_settings(raw) != ("concise", "normal", 15, 10):
        raise ValueError("loaded sender settings fixture failed")
    print("PASS isolated journal head readiness and loaded settings; no source activation or delivery")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["sample"]:
            sample()
        elif sys.argv[1:] == ["journal-shadow-self-test"]:
            shadow_self_test()
        elif sys.argv[1:] in (["journal-shadow-init"], ["journal-shadow-check"]):
            require_state_mount()
            print(json.dumps(checkpoint_terminal_journal(
                SHADOW, sys.argv[1] == "journal-shadow-init", query_terminal_journal
            ), indent=2))
        elif sys.argv[1:] == ["journal-cutover-review"]:
            require_state_mount()
            previous = read_shadow_checkpoint(SHADOW)
            print(json.dumps(asyncio.run(query_terminal_journal(previous, cutover=True)), indent=2))
        elif sys.argv[1:] == ["bounded-provider-canary"]:
            require_state_mount()
            bounded_canary(STATE, gotify.BoundedGotifyProvider(*load_provider_credentials()),
                           legacy_control=ACTIVATION_ROOT / route_host.CONTROL)
        elif sys.argv[1:] == ["progress-state-self-test"]:
            progress_state_self_test()
        elif sys.argv[1:] == ["progress-self-test"]:
            progress.self_test()
        elif len(sys.argv) in (2, 3) and sys.argv[1] == "preview-progress":
            profile = sys.argv[2] if len(sys.argv) == 3 else "concise"
            request = progress.load_request(sys.stdin.buffer.read(progress.MAX_REQUEST_BYTES + 1))
            report = progress.evaluate(**request, current=now())
            print(json.dumps({"preview": report, "presentation": progress.render_preview(report, profile)}, indent=2))
        elif sys.argv[1:] == ["integration-self-test"]:
            integration_self_test()
        elif sys.argv[1:] == ["journal-self-test"]:
            journal_audit.self_test()
        elif sys.argv[1:] == ["journal-audit"]:
            print(json.dumps(asyncio.run(query_terminal_journal()), indent=2))
        elif sys.argv[1:] == ["archive-self-test"]:
            archive_self_test()
        elif sys.argv[1:] == ["paired-integration-self-test"]:
            paired_integration_self_test()
        elif sys.argv[1:] == ["trusted-source-review"]:
            print(json.dumps(trusted_source_review(), indent=2))
        elif sys.argv[1:] == ["trusted-progress-review"]:
            print(json.dumps(trusted_progress_review(), indent=2))
        elif sys.argv[1:] == ["progress-live-self-test"]:
            progress_runtime.self_test()
        elif sys.argv[1:] in (["prepare-progress-activation"], ["pause-progress-activation"], ["resume-progress-activation"]):
            print(json.dumps(control_progress(sys.argv[1].split("-")[0]), indent=2))
        elif len(sys.argv) == 3 and sys.argv[1] == "activate-progress":
            print(json.dumps(control_progress("activate", sys.argv[2]), indent=2))
        elif sys.argv[1:] in (["verify-progress-candidate"], ["verify-progress-paused"]):
            require_state_mount()
            with sender_lock(STATE):
                name = progress_runtime.DRAFT if sys.argv[1].endswith("candidate") else progress_runtime.PAUSED
                _, cursor, items = progress_runtime.checked_items(
                    ACTIVATION_ROOT, EVENTS, PROGRESS_STATE, eligible_progress_pair, now(), name=name)
                print(json.dumps({"state": "verified", "terminal_cursor": cursor,
                                  "fresh_eligible_scopes": len(items), "delivery_attempted": False}))
        elif sys.argv[1:] == ["activation-self-test"]:
            activation_self_test()
        elif sys.argv[1:] in (["prepare-activation"], ["pause-activation"], ["resume-activation"]):
            print(json.dumps(control_trusted_source(sys.argv[1].split("-")[0]), indent=2))
        elif len(sys.argv) == 3 and sys.argv[1] == "activate-trusted-source":
            print(json.dumps(control_trusted_source("activate", sys.argv[2]), indent=2))
        elif sys.argv[1:] in (["initialize-pending"], ["verify-paused"]):
            require_state_mount()
            with sender_lock(STATE):
                print(json.dumps(activation.initialize_source(
                    ACTIVATION_ROOT, sys.argv[1], EVENTS, PROGRESS_STATE, cutover_snapshot, now()), indent=2))
        elif sys.argv[1:] == ["pair-archive-export"]:
            require_state_mount()
            os.umask(0o077)
            with sender_lock(STATE):
                saved = archive.export_pair(EVENTS, PROGRESS_STATE, PAIR_ARCHIVES)
            print(json.dumps({**saved, "verification": archive.verify_pair(
                PAIR_ARCHIVES / saved["archive"], rehearse=True)}, indent=2))
        elif len(sys.argv) == 3 and sys.argv[1] == "pair-archive-verify":
            require_state_mount()
            name = sys.argv[2]
            if not re.fullmatch(r"pair-[a-z0-9_]{8}", name):
                raise ValueError("invalid paired archive name")
            archive.private_path(PAIR_ARCHIVES, directory=True)
            print(json.dumps(archive.verify_pair(PAIR_ARCHIVES / name, rehearse=True), indent=2))
        elif sys.argv[1:] == ["archive-export"]:
            require_state_mount()
            os.umask(0o077)
            with sender_lock(STATE):
                print(json.dumps(archive.export_snapshot(EVENTS, ARCHIVES), indent=2))
        elif len(sys.argv) == 3 and sys.argv[1] == "archive-verify":
            require_state_mount()
            os.umask(0o077)
            name = sys.argv[2]
            if not re.fullmatch(r"ledger-[a-z0-9_]{8}", name):
                raise ValueError("invalid archive name")
            archive.private_path(ARCHIVES, directory=True)
            print(json.dumps(archive.verify_archive(ARCHIVES / name, rehearse=True), indent=2))
        elif sys.argv[1:] == ["progress-archive-export"]:
            require_state_mount()
            os.umask(0o077)
            progress_state.private_file(PROGRESS_STATE)
            with sender_lock(STATE):
                print(json.dumps(archive.export_progress(PROGRESS_STATE, PROGRESS_ARCHIVES), indent=2))
        elif len(sys.argv) == 3 and sys.argv[1] == "progress-archive-verify":
            require_state_mount()
            os.umask(0o077)
            name = sys.argv[2]
            if not re.fullmatch(r"progress-[a-z0-9_]{8}", name):
                raise ValueError("invalid progress archive name")
            archive.private_path(PROGRESS_ARCHIVES, directory=True)
            print(json.dumps(archive.verify_progress(PROGRESS_ARCHIVES / name, rehearse=True), indent=2))
        elif sys.argv[1:] == ["readiness-self-test"]:
            readiness_self_test()
        elif sys.argv[1:] == ["lifecycle-self-test"]:
            lifecycle_self_test()
        elif sys.argv[1:] == ["wave-self-test"]:
            wave_self_test()
        elif sys.argv[1:] == ["provider-self-test"]:
            provider_self_test()
        elif sys.argv[1:] == ["delivery-health-self-test"]:
            delivery_health_self_test()
        elif sys.argv[1:] == ["prepare-gotify-rollback"]:
            require_state_mount()
            require_sender_paused()
            print("Sampled rollback:", prepare_gotify_rollback(STATE))
        elif sys.argv[1:] == ["rearm-sampled"]:
            require_state_mount()
            result = rearm_sampled(STATE, SAMPLE, now())
            print("Sampled notification:", result)
            if result != "rearmed":
                sys.exit(1)
        elif sys.argv[1:] == ["policy-self-test"]:
            cadence.self_test()
        elif sys.argv[1:] == ["source-self-test"]:
            source_self_test()
        elif len(sys.argv) in (2, 3) and sys.argv[1] == "enqueue-receipt-test":
            receipt_self_test(sys.argv[2] if len(sys.argv) == 3 else "concise")
        elif len(sys.argv) in (3, 4) and sys.argv[1] in ("preview-receipts", "enqueue-receipts"):
            batch = receipts.load_batch(sys.stdin.buffer.read(receipts.MAX_BATCH_BYTES + 1))
            current = now()
            since = sys.argv[2]
            if sys.argv[1] == "preview-receipts":
                if len(sys.argv) != 3:
                    raise ValueError("preview does not accept a profile")
                events, skipped = receipts.prepare(batch, current, since)
                counts = {}
                for event in events:
                    counts[event["state"]] = counts.get(event["state"], 0) + 1
                print(json.dumps({"eligible": len(events), "historical_skipped": skipped,
                                  "states": counts}, sort_keys=True))
            else:
                profile = sys.argv[3] if len(sys.argv) == 4 else "concise"
                print(json.dumps(enqueue_receipts(batch, since, profile, current), sort_keys=True))
        elif len(sys.argv) == 3 and sys.argv[1] == "retry":
            require_state_mount()
            with sender_lock(STATE):
                core.retry_exhausted(EVENTS, sys.argv[2], now())
            print("Explicit notification: retry queued")
        elif sys.argv[1:] in (["route-review"], ["route-apply"]):
            print(json.dumps(route_admin(sys.argv[1], sys.stdin.buffer.read(65537)), sort_keys=True))
        elif sys.argv[1:] == ["route-authority-receipt"]:
            require_state_mount()
            require_sender_paused()
            with locked_authority(STATE, sender_lock) as authority:
                report = authority.inspect()
                print(json.dumps({**report, **authority.last_record_receipt()}, sort_keys=True))
        elif sys.argv[1:] == ["route-inventory"]:
            require_state_mount()
            print(json.dumps(route_inventory(), sort_keys=True))
        elif sys.argv[1:] == ["diagnose-deployed"]:
            profile, policy, minutes, milestone = deployed_settings()
            report = diagnose(STATE, SAMPLE, EVENTS, now(), policy, minutes, milestone, JOURNAL_HEAD)
            progress_inventory = progress_state.inspect(PROGRESS_STATE)
            print(json.dumps({**report, "settings_source": "loaded_systemd_execstart",
                              "profile": profile, "archive_inventory": archive.inspect(ARCHIVES),
                              "progress_state_inventory": progress_inventory,
                              "progress_dispatch_readiness": progress_runtime.inventory(
                                  ACTIVATION_ROOT, EVENTS, PROGRESS_STATE, eligible_progress_pair, now()),
                              "progress_archive_inventory": archive.inspect(PROGRESS_ARCHIVES, "progress"),
                              "trusted_source_activation": activation.inventory(ACTIVATION_ROOT, EVENTS, PROGRESS_STATE),
                              "pair_archive_inventory": archive.inspect(PAIR_ARCHIVES, "pair")}, indent=2))
        elif len(sys.argv) in (2, 3, 4, 5) and sys.argv[1] == "diagnose":
            policy = sys.argv[2] if len(sys.argv) >= 3 else "normal"
            minutes = int(sys.argv[3]) if len(sys.argv) >= 4 else cadence.DEFAULT_MINUTES
            milestone = int(sys.argv[4]) if len(sys.argv) == 5 else 0
            print(json.dumps(diagnose(STATE, SAMPLE, EVENTS, now(), policy, minutes, milestone, JOURNAL_HEAD), indent=2))
        elif len(sys.argv) in (2, 3) and sys.argv[1] in ("enqueue", "enqueue-test"):
            profile = sys.argv[2] if len(sys.argv) == 3 else "concise"
            event = (test_event(now()) if sys.argv[1] == "enqueue-test"
                     else core.load_event(sys.stdin.buffer.read(core.MAX_EVENT_BYTES + 1)))
            enqueue_event(event, profile)
        elif len(sys.argv) in (2, 3, 4, 5, 6) and sys.argv[1] in ("send", "preview"):
            profile = sys.argv[2] if len(sys.argv) >= 3 else "concise"
            policy = sys.argv[3] if len(sys.argv) >= 4 else "normal"
            if profile not in PROFILES:
                raise ValueError("invalid profile")
            if sys.argv[1] == "send":
                sender(profile, policy, int(sys.argv[4]) if len(sys.argv) >= 5 else cadence.DEFAULT_MINUTES,
                       int(sys.argv[5]) if len(sys.argv) == 6 else 0)
            else:
                if len(sys.argv) >= 4:
                    raise ValueError("preview does not accept policy")
                preview(profile)
        else:
            raise ValueError("invalid mode")
    except Exception as exc:  # noqa: BLE001 - process boundary must not log credentials or payloads.
        action = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in ("sample", "send", "preview", "enqueue", "enqueue-test", "diagnose", "retry", "preview-receipts", "enqueue-receipts", "enqueue-receipt-test", "source-self-test", "policy-self-test", "journal-self-test", "journal-audit", "journal-shadow-self-test", "journal-shadow-init", "journal-shadow-check", "delivery-health-self-test", "rearm-sampled", "provider-self-test", "prepare-gotify-rollback", "wave-self-test", "lifecycle-self-test", "diagnose-deployed", "route-inventory", "route-authority-receipt", "route-review", "route-apply", "readiness-self-test", "archive-self-test", "archive-export", "archive-verify", "progress-archive-export", "progress-archive-verify", "journal-cutover-review", "integration-self-test", "progress-self-test", "preview-progress", "progress-state-self-test", "bounded-provider-canary", "paired-integration-self-test", "trusted-source-review", "pair-archive-export", "pair-archive-verify", "activation-self-test", "prepare-activation", "activate-trusted-source", "pause-activation", "resume-activation", "initialize-pending", "verify-paused", "trusted-progress-review", "progress-live-self-test", "prepare-progress-activation", "activate-progress", "pause-progress-activation", "resume-progress-activation", "verify-progress-candidate", "verify-progress-paused") else "unknown"
        print(f"HOLD: recovery notification {action}: {safe_failure(exc)}", file=sys.stderr)
        sys.exit(1)

