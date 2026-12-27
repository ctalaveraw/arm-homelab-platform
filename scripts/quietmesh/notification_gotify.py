"""Gotify adapter: transport and controller-local HTTP trust policy.

The event ledger and presentation contract have no Gotify dependency. Only the
scheduler-owned sender loads credentials and constructs this adapter.
"""

import ipaddress
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# The bounded worker is launched in isolated mode, like the controller sender.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from notification_provider import Presentation, validate_presentation

PRIORITIES = {"debug": 1, "info": 4, "warning": 6, "error": 8, "critical": 10}


def payload(presentation: Presentation):
    """Map the neutral presentation to the existing Gotify wire format."""
    return {"title": presentation["title"], "message": presentation["body"],
            "priority": PRIORITIES[presentation["severity"]]}


class TokenFormatError(ValueError):
    """Credential cannot be safely represented as one HTTP header value."""


def validate_token(token):
    # Gotify application tokens are opaque; do not assume URL-safe alphabet.
    # Accept visible ASCII only, rejecting whitespace and control characters
    # (including CR/LF) before building the HTTP header.
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,1024}", token):
        raise TokenFormatError("invalid Gotify application token")
    return token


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


def failure_category(exc):
    """Redact provider errors without including URL, credential or response."""
    if isinstance(exc, ProviderOutcomeUnknown):
        return "Gotify worker outcome unknown; no automatic retry"
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP failure (status={exc.code})"
    if isinstance(exc, urllib.error.URLError):
        return "Gotify connection failure"
    if isinstance(exc, TokenFormatError):
        return "invalid Gotify application token format"
    return None


class GotifyProvider:
    """One configured provider; normal return means HTTP acceptance only."""

    def __init__(self, origin, token):
        self._origin = origin
        self._token = token

    def send(self, presentation: Presentation) -> None:
        deliver(self._origin, self._token, payload(presentation))

    def send_legacy_sample(self, wire_payload) -> None:
        """Compatibility only: preserve the exact already-persisted wire payload."""
        deliver(self._origin, self._token, wire_payload)


# Leave five seconds of margin inside the progress dispatch minimum window.
WORKER_TIMEOUT_SECONDS = 15
MAX_WORKER_BYTES = 256 * 1024


class ProviderOutcomeUnknown(ValueError):
    """Worker failure does not establish whether Gotify accepted the request."""


def _run_worker(command, encoded, timeout):
    """One process, one attempt; subprocess.run kills and reaps on timeout."""
    try:
        result = subprocess.run(command, input=encoded, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ProviderOutcomeUnknown("Gotify worker outcome unknown") from None
    if result.returncode != 0:
        raise ProviderOutcomeUnknown("Gotify worker outcome unknown")


class BoundedGotifyProvider:
    """Dormant progress adapter with an overall worker timeout, no retries."""

    def __init__(self, origin, token):
        self._origin = origin
        self._token = validate_token(token)

    def send(self, presentation: Presentation) -> None:
        envelope = {"origin": self._origin, "token": self._token,
                    "presentation": validate_presentation(presentation)}
        encoded = json.dumps(envelope, ensure_ascii=True).encode("ascii")
        if len(encoded) > MAX_WORKER_BYTES:
            raise ValueError("oversized Gotify worker request")
        _run_worker([sys.executable, "-IB", str(Path(__file__).resolve()), "--bounded-worker"],
                    encoded, WORKER_TIMEOUT_SECONDS)


def _worker():
    """No persistence or diagnostics; secrets are passed only over stdin."""
    try:
        encoded = sys.stdin.buffer.read(MAX_WORKER_BYTES + 1)
        if len(encoded) > MAX_WORKER_BYTES:
            return 1
        request = json.loads(encoded)
        if not isinstance(request, dict) or set(request) != {"origin", "token", "presentation"}:
            return 1
        deliver(request["origin"], request["token"],
                payload(validate_presentation(request["presentation"])))
    except Exception:  # noqa: BLE001 - do not emit credential-bearing exceptions.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_worker() if sys.argv[1:] == ["--bounded-worker"] else 1)
