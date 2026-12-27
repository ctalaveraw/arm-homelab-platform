"""Opt-in notification adapters; no live sender selection or configuration loading.

All transports consume the existing neutral presentation. No automatic retry,
fan-out, provider fallback, or delivery of an event during import or inspection.
"""
import json
import os
import re
import stat
import subprocess
import sys
import urllib.parse
import urllib.request
import uuid
from itertools import islice
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from notification_provider import Presentation, validate_presentation

SCHEMA = "quietmesh.notification.presentation.v1"
MAX_BYTES = 64 * 1024
MAX_WORKER_BYTES = 256 * 1024
TIMEOUT = 15
MAX_LOCAL_RECORDS = 1024
PRIORITIES = {"debug": 1, "info": 3, "warning": 4, "error": 5, "critical": 5}


class AdapterHold(ValueError):
    """Fixed diagnostic; never contain credential, destination or content."""


class OutcomeUnknown(AdapterHold):
    """No reliable acknowledgement; caller owns the durable retry decision."""


def need(condition):
    if not condition:
        raise AdapterHold("notification adapter held")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def envelope(presentation):
    value = {"schema": SCHEMA, "presentation": validate_presentation(presentation)}
    need(len(encode(value)) <= MAX_BYTES)
    return value


def https_endpoint(url, *, root=False):
    need(isinstance(url, str) and 1 <= len(url) <= 2048
         and all(33 <= ord(c) <= 126 for c in url) and "\\" not in url
         and "?" not in url and "#" not in url)
    try:
        parsed = urllib.parse.urlsplit(url)
        need(parsed.scheme == "https" and parsed.hostname and parsed.netloc
             and parsed.username is None and parsed.password is None
             and not parsed.query and not parsed.fragment
             and (parsed.port is None or 1 <= parsed.port <= 65535)
             and "%" not in parsed.netloc
             and (not root or parsed.path in ("", "/")))
    except ValueError:
        raise AdapterHold("notification adapter held") from None
    return url.rstrip("/") + "/" if root else url


def token_value(token):
    # Required explicit bearer token for both new remote transports. No
    # public/anonymous ntfy topics, embedded credentials, or URL query tokens.
    need(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,1024}", token))
    return token


def topic_value(topic):
    need(isinstance(topic, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", topic))
    return topic


def payload(kind, presentation, topic=None):
    value = envelope(presentation)
    if kind == "webhook":
        need(topic is None)
        return value
    need(kind == "ntfy")
    return {"topic": topic_value(topic), "title": presentation["title"],
            "message": presentation["body"], "priority": PRIORITIES[presentation["severity"]]}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def https_send(kind, endpoint, token, presentation, topic=None):
    """Worker-only transport; TLS verification default, no ambient proxies."""
    need(kind in ("webhook", "ntfy"))
    url = https_endpoint(endpoint, root=kind == "ntfy")
    body = encode(payload(kind, presentation, topic))
    need(len(body) <= MAX_BYTES)
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + token_value(token),
    })
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=10) as response:
        # Webhook contract: 2xx is endpoint acceptance, not downstream
        # processing. ntfy JSON publish is expected to return HTTP 200.
        status = response.status
        need(200 <= status < 300 if kind == "webhook" else status == 200)


def worker_run(args):
    encoded = encode(args)
    need(len(encoded) <= MAX_WORKER_BYTES)
    try:
        finished = subprocess.run(
            [sys.executable, "-IB", str(Path(__file__).resolve()), "--worker"],
            input=encoded, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=TIMEOUT, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise OutcomeUnknown("notification adapter outcome unknown") from None
    if finished.returncode:
        raise OutcomeUnknown("notification adapter outcome unknown")


class HTTPSProvider:
    """Explicit HTTPS JSON webhook or ntfy adapter; single bounded attempt."""

    def __init__(self, kind, endpoint, token, *, topic=None):
        need(kind in ("webhook", "ntfy"))
        self._kind = kind
        self._url = https_endpoint(endpoint, root=kind == "ntfy")
        self._token = token_value(token)
        if kind == "ntfy":
            topic_value(topic)
        else:
            need(topic is None)
        self._topic = topic

    def send(self, presentation: Presentation) -> None:
        # Validate before spawning; secrets never become args, logs, or env.
        payload(self._kind, presentation, self._topic)
        worker_run({"kind": self._kind, "endpoint": self._url, "token": self._token,
                    "topic": self._topic, "presentation": presentation})


def local_send(root, presentation):
    """POSIX only: bounded private append-only file sink, no implicit mkdir.

    The caller supplies a dedicated, pre-existing local directory. Commit a
    unique attempt with a no-replace hardlink, not a claimed event ID. A lost
    acknowledgement may create another record on retry. Never prune.
    """
    import fcntl  # POSIX-only adapter, not required by HTTPS providers.

    raw = encode(envelope(presentation)) + b"\n"
    need(len(raw) <= MAX_BYTES)
    root = Path(root)
    need(root.is_absolute() and root.resolve(strict=True) == root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = None
    try:
        root_info = os.fstat(fd)
        need(root_info.st_uid == os.geteuid() and stat.S_IMODE(root_info.st_mode) == 0o700)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with os.scandir(fd) as entries:
            count = 0
            for item in islice(entries, MAX_LOCAL_RECORDS):
                count += 1
                info = item.stat(follow_symlinks=False)
                need(re.fullmatch(r"[a-f0-9]{32}\.json", item.name)
                     and stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                     and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                     and 0 < info.st_size <= MAX_BYTES)
            need(count < MAX_LOCAL_RECORDS)
        name = uuid.uuid4().hex + ".json"
        staged = ".pending-" + name
        handle = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        temporary = staged
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        observed = os.stat(root, follow_symlinks=False)
        need((observed.st_dev, observed.st_ino) == (root_info.st_dev, root_info.st_ino))
        os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(temporary, dir_fd=fd)
        temporary = None
        os.fsync(fd)
    finally:
        try:
            if temporary is not None:
                os.unlink(temporary, dir_fd=fd)
        finally:
            os.close(fd)


class LocalLogProvider:
    """Bounded POSIX local acceptance, not external delivery or phone receipt."""

    def __init__(self, root):
        self._root = Path(root)
        need(self._root.is_absolute())

    def send(self, presentation: Presentation) -> None:
        envelope(presentation)
        worker_run({"kind": "local_log", "root": str(self._root), "presentation": presentation})


def unique(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result)
        result[key] = value
    return result


def worker():
    try:
        raw = sys.stdin.buffer.read(MAX_WORKER_BYTES + 1)
        need(0 < len(raw) <= MAX_WORKER_BYTES)
        item = json.loads(raw, object_pairs_hook=unique)
        need(isinstance(item, dict))
        if item["kind"] == "local_log":
            need(set(item) == {"kind", "root", "presentation"})
            local_send(item["root"], item["presentation"])
        else:
            need(set(item) == {"kind", "endpoint", "token", "topic", "presentation"})
            https_send(item["kind"], item["endpoint"], item["token"], item["presentation"], item["topic"])
    except Exception:  # noqa: BLE001 - do not print destinations, secrets, paths, or message bodies.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(worker() if sys.argv[1:] == ["--worker"] else 1)
