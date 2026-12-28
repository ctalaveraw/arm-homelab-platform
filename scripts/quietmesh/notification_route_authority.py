"""Private, generation-bound route persistence under the existing sender lock.

Library only: no production CLI, credential loading, service or activation.
The host supplies the lock, trusted authorization, and fresh status callbacks.
"""
import json
import os
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

import notification_adapters as adapters
import notification_routing as routing

SCHEMA = "quietmesh.notification.route-authority.v1"
MAX_RECORDS = 256
MAX_BYTES = 512 * 1024
MAX_DIRECTORY_ENTRIES = 1024
FILENAME = "provider-authority.json"


class AuthorityHold(ValueError):
    """Fixed redacted error."""


class AuthorityOutcomeUnknown(AuthorityHold):
    """Publication may have happened; reread under lock, never blindly retry."""


def require(condition):
    if not condition:
        raise AuthorityHold("notification route authority held")


def _sha(value):
    return routing.digest(value)


def _record(config, previous, plan, approval):
    return {"route": routing.route_identity(config), "previous_sha256": previous,
            "plan_sha256": plan, "approval_sha256": approval}


def _state(config, records):
    value = {"schema": SCHEMA, "current": routing.validate_config(config), "records": records}
    return {**value, "authority_sha256": _sha(value)}


def validate(value):
    try:
        require(isinstance(value, dict) and set(value) == {"schema", "current", "records", "authority_sha256"}
                and value["schema"] == SCHEMA and routing.is_digest(value["authority_sha256"]))
        current = routing.validate_config(value["current"])
        require(adapters.encode(current) == adapters.encode(value["current"]))
        records = value["records"]
        require(isinstance(records, list) and 1 <= len(records) <= MAX_RECORDS)
        previous = None
        for generation, entry in enumerate(records, 1):
            require(isinstance(entry, dict) and set(entry) == {
                "route", "previous_sha256", "plan_sha256", "approval_sha256"})
            route = entry["route"]
            require(isinstance(route, dict) and set(route) == {"generation", "provider", "configuration_sha256"}
                    and type(route["generation"]) is int and route["generation"] == generation
                    and route["provider"] in routing.KINDS and routing.is_digest(route["configuration_sha256"])
                    and entry["previous_sha256"] == previous and routing.is_digest(entry["approval_sha256"])
                    and (entry["plan_sha256"] is None if generation == 1
                         else routing.is_digest(entry["plan_sha256"])))
            previous = _sha(entry)
        require(records[-1]["route"] == routing.route_identity(current))
        expected = _state(current, records)
        require(adapters.encode(expected) == adapters.encode(value))
        return expected
    except (ValueError, TypeError, KeyError, AttributeError):
        raise AuthorityHold("notification route authority invalid") from None


def _private_file(info):
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
            and 0 < info.st_size <= MAX_BYTES)


class AuthoritySession:
    """Session must be created by locked_authority; expires on context exit."""

    def __init__(self, directory_fd, root):
        self._fd = directory_fd
        self._root = root

    def _active(self):
        require(self._fd is not None)
        opened = os.fstat(self._fd)
        observed = self._root.lstat()
        require(stat.S_ISDIR(observed.st_mode) and observed.st_uid == os.geteuid()
                and stat.S_IMODE(observed.st_mode) == 0o700
                and (opened.st_dev, opened.st_ino) == (observed.st_dev, observed.st_ino))

    def _read(self):
        try:
            return self._read_private()
        except (OSError, ValueError, TypeError, KeyError):
            raise AuthorityHold("notification route authority unreadable or invalid") from None

    def _read_private(self):
        self._active()
        try:
            fd = os.open(FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._fd)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            _private_file(before)
            raw = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
        observed = os.stat(FILENAME, dir_fd=self._fd, follow_symlinks=False)
        _private_file(observed)
        require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                == (observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns)
                and len(raw) == before.st_size)
        return validate(json.loads(raw, object_pairs_hook=adapters.unique))

    def _staging_clear(self):
        self._active()
        with os.scandir(self._fd) as entries:
            for index, entry in enumerate(entries):
                require(index < MAX_DIRECTORY_ENTRIES)
                if entry.name.startswith(".provider-authority-"):
                    return False
        return True

    def inspect(self):
        value = self._read()
        staged = not self._staging_clear()
        if value is None:
            return {"state": "not_initialized", "publication_review_required": staged, "delivery_attempted": False}
        return {"state": "initialized", "authority_sha256": value["authority_sha256"],
                "route": routing.route_identity(value["current"]), "generations": len(value["records"]),
                "publication_review_required": staged, "delivery_attempted": False}

    def last_record_receipt(self):
        require(self._staging_clear())
        value = self._read()
        record = value["records"][-1] if value else {}
        return {"last_approval_sha256": record.get("approval_sha256"),
                "last_plan_sha256": record.get("plan_sha256")}

    def current_config(self):
        """Private caller-only config for review, not a diagnostic or log."""
        require(self._staging_clear())
        value = self._read()
        return value["current"] if value is not None else None

    def _publish(self, value, expected):
        """Atomic file commit. Shared sender lock is required, not an OS-wide CAS."""
        self._active()
        value = validate(value)
        raw = adapters.encode(value) + b"\n"
        require(len(raw) <= MAX_BYTES)
        # A hard interruption may leave a private staged record. Preserve it
        # for explicit reconciliation; do not silently start a new transition.
        require(self._staging_clear())
        name = ".provider-authority-" + uuid.uuid4().hex
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=self._fd)
        publication_started = False
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            current = self._read()
            require((current["authority_sha256"] if current else None) == expected)
            publication_started = True
            if expected is None:
                # No overwrite during first generation admission.
                os.link(name, FILENAME, src_dir_fd=self._fd, dst_dir_fd=self._fd, follow_symlinks=False)
                os.unlink(name, dir_fd=self._fd)
            else:
                os.replace(name, FILENAME, src_dir_fd=self._fd, dst_dir_fd=self._fd)
            os.fsync(self._fd)
            require(self._read() == value)
        except Exception:  # noqa: BLE001 - report ambiguity without private paths
            if publication_started:
                raise AuthorityOutcomeUnknown("notification authority publication outcome unknown") from None
            raise AuthorityHold("notification authority publication held") from None
        finally:
            try:
                os.unlink(name, dir_fd=self._fd)
            except FileNotFoundError:
                pass
            except OSError:
                if publication_started:
                    raise AuthorityOutcomeUnknown("notification authority publication outcome unknown") from None
                raise AuthorityHold("notification authority staging cleanup held") from None
        return {"state": "initialized", "authority_sha256": value["authority_sha256"],
                "route": routing.route_identity(value["current"]), "generations": len(value["records"]),
                "publication_review_required": False, "delivery_attempted": False}

    def initialize(self, config, approval_sha256, authorize):
        """Explicit generation-one admission, not automatic discovery."""
        config = routing.validate_config(config)
        require(config["generation"] == 1 and self._read() is None and routing.is_digest(approval_sha256))
        self._authorize(authorize, {"intent": "initialize", "route": routing.route_identity(config),
                                    "approval_sha256": approval_sha256})
        return self._publish(_state(config, [_record(config, None, None, approval_sha256)]), None)

    @staticmethod
    def _authorize(authorize, request):
        try:
            require(callable(authorize) and authorize(request) is True)
        except Exception:  # noqa: BLE001 - do not disclose host authorization details
            raise AuthorityHold("notification route authorization unavailable") from None

    def transition(self, expected, target, plan, capture_status, clock, approval_sha256,
                   authorize, *, prior_config=None):
        """Bind exact fresh state and host approval before prospective publication."""
        require(routing.is_digest(expected) and routing.is_digest(approval_sha256))
        current = self._read()
        require(current is not None and current["authority_sha256"] == expected
                and len(current["records"]) < MAX_RECORDS)
        target = routing.validate_config(target)
        if prior_config is not None:
            prior = routing.route_identity(prior_config)
            require(prior in [entry["route"] for entry in current["records"][:-1]])
        try:
            status = capture_status()
            review = routing.verify_transition(plan, current["current"], target, status, clock(),
                                               prior_config=prior_config)
            self._authorize(authorize, {"intent": plan["intent"], "authority_sha256": expected,
                                        "plan_sha256": review["plan_sha256"],
                                        "target": routing.route_identity(target), "approval_sha256": approval_sha256})
            # Host capture is under the same lock. Repeat after authorization;
            # an independent observer may still have updated its publication.
            routing.verify_transition(plan, current["current"], target, capture_status(), clock(),
                                      prior_config=prior_config)
        except Exception:  # noqa: BLE001 - redact callbacks and snapshots
            raise AuthorityHold("notification route transition held") from None
        records = [*current["records"], _record(target, _sha(current["records"][-1]),
                                                review["plan_sha256"], approval_sha256)]
        return self._publish(_state(target, records), expected)

    def bind(self, expected, resolve_credential, *, control_guard=None):
        """Return a route that cannot outlive this lock session or authority head."""
        value = self._read()
        require(self._staging_clear())
        require(value is not None and value["authority_sha256"] == expected)
        if control_guard is not None:
            require(control_guard(expected) is True)
        identity = routing.route_identity(value["current"])

        def guard():
            if control_guard is not None:
                require(control_guard(expected) is True)
            current = self._read()
            require(self._staging_clear() and current is not None and current["authority_sha256"] == expected)
            return routing.route_identity(current["current"])["configuration_sha256"]

        return routing.BoundRoute(value["current"], identity["configuration_sha256"], guard, resolve_credential)


@contextmanager
def locked_authority(state_path, sender_lock):
    """Reuse the exact caller-supplied sender lock; never create a new lock domain."""
    state_path = Path(state_path)
    root = state_path.parent
    require(root.is_absolute() and root.resolve(strict=True) == root)
    with sender_lock(state_path):
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        session = AuthoritySession(fd, root)
        try:
            info = os.fstat(fd)
            require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
            yield session
        finally:
            session._fd = None
            os.close(fd)
