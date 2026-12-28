"""Root-managed route grants and credential revisions; no writer or live entrypoint."""
import hashlib
import hmac
import json
import os
import stat
from pathlib import Path

import notification_adapters as adapters
import notification_routing as routing

SCHEMA = "quietmesh.notification.route-control.v1"
MAX_BYTES = 32768


class ControlHold(ValueError):
    pass


def require(condition):
    if not condition:
        raise ControlHold("notification route control held")


def read_control(path, owner=0):
    """Trust the exact root-owned directory and its non-writable ancestors."""
    try:
        path = Path(path)
        require(path.is_absolute() and path.resolve(strict=True) == path)
        for parent in path.parents:
            info = parent.stat()
            require(info.st_uid == owner and not info.st_mode & 0o022)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_uid == owner
                    and stat.S_IMODE(before.st_mode) in (0o600, 0o640, 0o440)
                    and before.st_nlink == 1 and 0 < before.st_size <= MAX_BYTES)
            raw = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
        observed = path.lstat()
        def identity(item):
            return (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns,
                    item.st_ctime_ns, item.st_mode, item.st_uid)
        require(identity(before) == identity(after) == identity(observed) and len(raw) == before.st_size)
        return validate(json.loads(raw, object_pairs_hook=adapters.unique))
    except Exception:  # noqa: BLE001 - external path and contents are private
        raise ControlHold("notification route control unavailable") from None


def validate(value):
    require(isinstance(value, dict) and set(value) == {"schema", "authority_sha256", "credentials", "grant"}
            and value["schema"] == SCHEMA
            and (value["authority_sha256"] is None or routing.is_digest(value["authority_sha256"])))
    entries = value["credentials"]
    require(isinstance(entries, list) and len(entries) <= 16)
    seen = set()
    slots = set()
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {"ref", "revision", "slot", "sha256"})
        key = (routing.identifier(entry["ref"]), routing.identifier(entry["revision"]))
        slot = routing.identifier(entry["slot"])
        require(key not in seen and slot not in slots and routing.is_digest(entry["sha256"]))
        seen.add(key)
        slots.add(slot)
    grant = value["grant"]
    if grant is not None:
        require(isinstance(grant, dict) and set(grant) == {"request", "not_before", "expires"}
                and type(grant["not_before"]) is int and type(grant["expires"]) is int
                and 0 <= grant["not_before"] < grant["expires"] <= grant["not_before"] + 300)
        request = grant["request"]
        require(isinstance(request, dict) and routing.is_digest(request.get("approval_sha256")))
        if request.get("intent") == "initialize":
            require(value["authority_sha256"] is None and set(request) == {"intent", "route", "approval_sha256"})
            route = request["route"]
        else:
            require(request.get("intent") in ("switch", "rollback")
                    and set(request) == {"intent", "authority_sha256", "plan_sha256", "target", "approval_sha256"}
                    and routing.is_digest(request["authority_sha256"])
                    and request["authority_sha256"] == value["authority_sha256"]
                    and routing.is_digest(request["plan_sha256"]))
            route = request["target"]
        require(isinstance(route, dict) and set(route) == {"generation", "provider", "configuration_sha256"}
                and type(route["generation"]) is int and 1 <= route["generation"] <= routing.MAX_GENERATION
                and route["provider"] in routing.KINDS and routing.is_digest(route["configuration_sha256"]))
    return json.loads(adapters.encode(value))


class Control:
    """Use an independently trusted reader, slot reader and clock; no token caching.

    The reader must enforce the OS trust boundary (read_control in deployment).
    A changed control document invalidates the entire bound session.
    """
    def __init__(self, reader, slot_reader, clock):
        self._reader = reader
        self._slots = slot_reader
        self._clock = clock
        self._value = validate(reader())
        self._sha = routing.digest(self._value)

    def _fresh(self):
        try:
            require(routing.digest(validate(self._reader())) == self._sha)
        except Exception:  # noqa: BLE001
            raise ControlHold("notification route control changed or unavailable") from None

    def guard(self, head):
        self._fresh()
        require(self._value["authority_sha256"] == head and routing.is_digest(head))
        return True

    def authorize(self, request):
        self._fresh()
        grant = self._value["grant"]
        now = self._clock()
        require(grant is not None and type(now) is int
                and grant["not_before"] <= now < grant["expires"]
                and adapters.encode(grant["request"]) == adapters.encode(request))
        self._fresh()
        return True

    def resolve(self, ref, revision):
        try:
            self._fresh()
            matches = [entry for entry in self._value["credentials"]
                       if (entry["ref"], entry["revision"]) == (ref, revision)]
            require(len(matches) == 1)
            item = matches[0]
            raw = self._slots(item["slot"])
            require(isinstance(raw, bytes) and 1 <= len(raw) <= 4096
                    and hmac.compare_digest(hashlib.sha256(raw).hexdigest(), item["sha256"]))
            token = raw.decode("ascii").removesuffix("\n")
            require(1 <= len(token) <= 1024 and all(33 <= ord(char) <= 126 for char in token))
            self._fresh()
            return token
        except Exception:  # noqa: BLE001 - never expose secret or credential location
            raise ControlHold("notification route credential revision unavailable") from None
