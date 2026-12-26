"""Bounded recovery status projection and independent Gotify delivery."""

import asyncio
import datetime as dt
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path("/srv/storage/state/services/quietmesh-notify")
SAMPLE = BASE / "feed/status.json"
STATE = BASE / "sender/state.json"
PHASES = (
    "census_required", "historical_byte_match", "archive_qualification_required",
    "capture_admission_required", "admission_observed_recheck_required",
)
MAX_AGE = 300


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("missing timezone")
    return parsed.timestamp()


def count(value):
    if type(value) is not int or not 0 <= value <= 100000:
        raise ValueError("invalid count")
    return value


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
        "release_authorized": False,
    }


def write_json(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), mode)
            handle.write(json.dumps(data, sort_keys=True).encode() + b"\n")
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
        data = handle.read(16385)
    if len(data) > 16384:
        raise ValueError("oversized status")
    return json.loads(data)


async def query():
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
        result = await session.call_tool("recovery_workplan", {"view": "status"})
        if result.isError:
            raise ValueError("status tool error")
        return result.structuredContent


def now():
    return dt.datetime.now(dt.timezone.utc).timestamp()


class TokenFormatError(ValueError):
    """Credential cannot be safely represented as one HTTP header value."""


def validate_token(token):
    # Gotify application tokens are opaque; do not assume URL-safe alphabet.
    # Accept visible ASCII only, rejecting whitespace and control characters
    # (including CR/LF) before building the HTTP header.
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,1024}", token):
        raise TokenFormatError("invalid Gotify application token")
    return token


def safe_failure(exc):
    """Return only fixed categories and numeric status; never exception text."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP failure (status={exc.code})"
    if isinstance(exc, urllib.error.URLError):
        return "Gotify connection failure"
    if isinstance(exc, PermissionError):
        return "filesystem permission denied"
    if isinstance(exc, TimeoutError):
        return "operation timed out"
    if isinstance(exc, OSError):
        return f"I/O failure (errno={exc.errno})" if type(exc.errno) is int else "I/O failure"
    if isinstance(exc, TokenFormatError):
        return "invalid Gotify application token format"
    if isinstance(exc, ValueError):
        return "input or status validation failed"
    return "unexpected operation failure"


def sample():
    try:
        data = projection(asyncio.run(query()), now())
    except Exception as exc:  # noqa: BLE001 - SDK failures must publish only an unavailable marker.
        # No raw exception, host payload, credential, or path goes to the feed.
        print("Recovery observer unavailable:", safe_failure(exc), file=sys.stderr)
        data = {"schema": 1, "state": "unavailable", "sampled_at": now(),
                "release_authorized": False}
    write_json(SAMPLE, data, 0o640)
    print("Recovery notification sample:", data["state"])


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
            "admission_all_fit": data["admission_all_fit"]}


PROFILES = ("concise", "verbose", "json")
PRIORITIES = {"info": 4, "warning": 6}
PHASE_LABELS = {
    "census_required": "Census needed",
    "historical_byte_match": "Historical byte matches",
    "archive_qualification_required": "Archive qualification needed",
    "capture_admission_required": "Capture admission needed",
    "admission_observed_recheck_required": "Admission rechecks needed",
}


def notification_event(value, data, previous=None):
    """Recovery adapter: compose an event from the validated safe projection."""
    event = {
        "schema": "quietmesh.notification.v1",
        "service": "QuietMesh recovery",
        "type": "recovery.status",
        "state": value["state"],
        "severity": "warning",
        "headline": "Status unavailable",
        "summary": "Recovery status is unavailable or stale.",
        "details": ["Check observer health. No action authorized."],
        "observed_at": {},
        "facts": {},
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
    details = [
        f"{PHASE_LABELS[key]}: {phases[key]}"
        for key in PHASES if key != "historical_byte_match"
    ]
    details.append(
        "Admission previews: all fit at observation."
        if value["admission_all_fit"] else "Admission previews: not all fit."
    )
    if holds or partial:
        details.append(f"Native receipt holds: {holds}; visibility {'partial' if partial else 'observed'}.")
    details.append("Observation only; not job completion. No capture or release authorized.")
    times = {target: data[f"{target}_observed_at"] for target in ("pve", "pbs")}
    event.update(
        severity="warning" if holds or partial else "info",
        headline="Attention" if holds or partial else "Progress",
        summary=summary,
        details=details,
        observed_at=times,
        facts={
            "plan_id": value["plan_id"], "total_queue": total, "phases": phases,
            "native_receipts": value["jobs"], "admission_all_fit": value["admission_all_fit"],
            "atomic_cross_host_sample": False, "capture_authorized": False,
            "release_authorized": False, "vm_recoverability_proven": False,
            "job_completion_proven": False,
        },
    )
    return event


def render_event(event, profile="concise"):
    """Transport-neutral event -> Gotify native JSON payload (no Markdown dependency)."""
    if profile not in PROFILES:
        raise ValueError("unknown notification profile")
    if profile == "json":
        body = json.dumps(event, sort_keys=True, ensure_ascii=False, indent=2)
    else:
        lines = [event["summary"], *event["details"]]
        if event["observed_at"]:
            times = [
                f"{key.upper()} {dt.datetime.fromtimestamp(timestamp(value), dt.timezone.utc):%Y-%m-%d %H:%M:%SZ}"
                for key, value in event["observed_at"].items()
            ]
            lines.append("Observed: " + " | ".join(times))
        if profile == "verbose":
            lines.extend(("", json.dumps(event, sort_keys=True, ensure_ascii=False, indent=2)))
        body = "\n".join(lines)
    return {
        "title": f"{event['service']} · {event['headline']}",
        "message": body,
        "priority": PRIORITIES[event["severity"]],
    }


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def endpoint(origin):
    url = urllib.parse.urlsplit(origin)
    if (url.username or url.password or url.query or url.fragment
            or url.path not in ("", "/") or not url.hostname):
        raise ValueError("invalid Gotify origin")
    if url.scheme == "http":
        # Existing Gotify is bound to the controller LAN address. Permit HTTP
        # only to a numeric IPv4 address that the kernel routes locally.
        ip = ipaddress.IPv4Address(url.hostname)
        if url.port != 8080:
            raise ValueError("unexpected local Gotify port")
        route = subprocess.run(
            ["/usr/sbin/ip", "-j", "route", "get", str(ip)],
            capture_output=True, check=True, timeout=5,
        )
        if json.loads(route.stdout)[0].get("type") != "local":
            raise ValueError("Gotify HTTP must stay on this host")
    elif url.scheme != "https":
        raise ValueError("Gotify requires HTTPS or local HTTP")
    return origin.rstrip("/") + "/message"


def deliver(origin, token, payload):
    token = validate_token(token)
    request = urllib.request.Request(
        endpoint(origin),
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Gotify-Key": token},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=10) as response:
        if response.status != 200:
            raise ValueError("Gotify delivery rejected")


def reconcile(state_path, sample_path, current, send, profile="concise"):
    if profile not in PROFILES:
        raise ValueError("unknown notification profile")
    try:
        state = read_json(state_path)
    except FileNotFoundError:
        state = {"last": None, "pending": None}
    if state["pending"] is not None:
        pending = state["pending"]
        # Upgrade compatibility: retry the existing payload exactly once per attempt.
        payload = pending.get("payload")
        if payload is None:
            payload = {"title": "QuietMesh recovery", "message": pending["message"], "priority": 5}
        send(payload)
        state = {"last": state["pending"]["value"], "pending": None}
        write_json(state_path, state, 0o600)
    try:
        data = read_json(sample_path)
        value = effective(data, current)
    except (OSError, ValueError, TypeError, KeyError):
        data, value = {}, {"state": "unavailable"}
    if value == state["last"]:
        return False
    event = notification_event(value, data, state["last"])
    payload = render_event(event, profile)
    state["pending"] = {
        "value": value, "event": event, "payload": payload,
        "message": payload["message"],  # Older senders can still drain the outbox.
    }
    write_json(state_path, state, 0o600)
    send(payload)
    write_json(state_path, {"last": value, "pending": None}, 0o600)
    return True


def preview(profile):
    """Inspect the real current feed without delivery, credentials or state writes."""
    try:
        data = read_json(SAMPLE)
        value = effective(data, now())
    except (OSError, ValueError, TypeError, KeyError):
        data, value = {}, {"state": "unavailable"}
    event = notification_event(value, data)
    print(json.dumps({"event": event, "payload": render_event(event, profile)}, indent=2))


def sender(profile="concise"):
    creds = Path(os.environ["CREDENTIALS_DIRECTORY"])
    origin = (creds / "origin").read_text().strip()
    token = (creds / "token").read_text().removesuffix("\n")
    changed = reconcile(STATE, SAMPLE, now(), lambda payload: deliver(origin, token, payload), profile)
    print("Recovery notification:", "delivered" if changed else "unchanged")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["sample"]:
            sample()
        elif len(sys.argv) in (2, 3) and sys.argv[1] in ("send", "preview"):
            profile = sys.argv[2] if len(sys.argv) == 3 else "concise"
            if profile not in PROFILES:
                raise ValueError("invalid profile")
            if sys.argv[1] == "send":
                sender(profile)
            else:
                preview(profile)
        else:
            raise ValueError("invalid mode")
    except Exception as exc:  # noqa: BLE001 - process boundary must not log credentials or payloads.
        action = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in ("sample", "send", "preview") else "unknown"
        print(f"HOLD: recovery notification {action}: {safe_failure(exc)}", file=sys.stderr)
        sys.exit(1)
