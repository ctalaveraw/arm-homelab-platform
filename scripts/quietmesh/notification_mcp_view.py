"""Publish redacted observations only; never invoke a sender or modify its state."""

import json
import math
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notification_policy as policy
import notification_progress_state as progress_state
import notification_route_authority as authority
import notification_view_contract as contract

BASE = Path("/srv/storage/state/services/quietmesh-notify")
DEST = Path("/run/quietmesh-notification-view/snapshot.json")
MAX_DB_BYTES = 256 * 1024 * 1024
ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    sqlite3.Error,
    OverflowError,
    RecursionError,
)


def epoch(value):
    contract.require(type(value) in (float, int) and math.isfinite(value))
    result = int(value)
    contract.integer(result, 253402300799)
    return result


def protected_file(path, limit):
    info = path.lstat()
    contract.require(
        path.resolve(strict=True) == path
        and stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and not info.st_mode & 0o022
        and 0 < info.st_size <= limit
    )
    return info


def read_json(path, limit):
    before = protected_file(path, limit)
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        contract.require((info.st_dev, info.st_ino) == (before.st_dev, before.st_ino))
        raw = stream.read(limit + 1)
        contract.require(len(raw) == info.st_size <= limit)
        contract.require(os.fstat(stream.fileno()).st_mtime_ns == info.st_mtime_ns)
    doc = json.loads(raw, object_pairs_hook=contract.unique)
    contract.require(isinstance(doc, dict))
    return doc


def ledger(path):
    empty = {"state": "hold", "rows": [], "source_count": None, "terminal_cursor": None}
    try:
        info = protected_file(path, MAX_DB_BYTES)
        contract.require(
            info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
        )
    except FileNotFoundError:
        return {**empty, "state": "not_initialized"}
    except ERRORS:
        return empty
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
        ) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            deadline = time.monotonic() + 1
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            db.execute("BEGIN")
            # Deliberately never SELECT event, profile, payload, source stream, digest or evidence.
            records = db.execute(
                "SELECT id,status,attempts,created_at,accepted_at,next_at FROM events "
                "ORDER BY created_at DESC,id LIMIT ?",
                (contract.MAX_ROWS + 1,),
            ).fetchall()
            contract.require(len(records) <= contract.MAX_ROWS)
            rows = [
                {
                    "event_id": event_id,
                    "status": status,
                    "attempts": attempts,
                    "created_at": epoch(created),
                    "accepted_at": None if accepted is None else epoch(accepted),
                    "next_at": epoch(next_at),
                }
                for event_id, status, attempts, created, accepted, next_at in records
            ]
            rows.sort(key=lambda row: (-row["created_at"], row["event_id"]))
            source_count, cursor = 0, None
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_sources'"
            ).fetchone():
                source_count = db.execute(
                    "SELECT count(*) FROM notification_sources"
                ).fetchone()[0]
                row = db.execute(
                    "SELECT current_cursor FROM notification_sources WHERE source=?",
                    ("quietmesh.recovery-terminal",),
                ).fetchone()
                cursor = row[0] if row is not None else None
            return {
                "state": "observed",
                "rows": rows,
                "source_count": source_count,
                "terminal_cursor": cursor,
            }
    except ERRORS:
        return empty


def sampled(base):
    result = {
        "state": "not_initialized",
        "sampled_at": None,
        "status_pending": None,
        "status_exhausted": None,
        "last_accepted_at": None,
    }
    try:
        sample = read_json(base / "feed/status.json", 16384)
        contract.require(sample.get("schema") == 1)
        result["state"] = (
            "observed" if sample.get("state") == "observed" else "unavailable"
        )
        result["sampled_at"] = epoch(sample["sampled_at"])
    except FileNotFoundError:
        pass
    except ERRORS:
        result["state"] = "hold"
    try:
        state = read_json(base / "sender/state.json", 16384)
        result["status_pending"] = state["pending"] is not None
        result["status_exhausted"] = state.get("exhausted") is not None or (
            state["pending"] is not None
            and policy.retry_decision(state["pending"], time.time()) == "exhausted"
        )
        if state.get("last_sent_at") is not None:
            result["last_accepted_at"] = epoch(state["last_sent_at"])
    except FileNotFoundError:
        pass
    except ERRORS:
        result.update(status_pending=None, status_exhausted=None, last_accepted_at=None)
        result["state"] = "hold"
    return result


def progress(path):
    observed = progress_state.inspect(path)
    state = observed["state"]
    return {
        "state": state,
        **{
            key: observed.get(key) if state not in ("hold", "not_initialized") else None
            for key in contract.PROGRESS_FIELDS
        },
    }


def route(path):
    result = {"state": "hold", "provider": None, "generation": None}
    try:
        value = authority.validate(read_json(path, authority.MAX_BYTES))
        selected = value["records"][-1]["route"]
        return {
            "state": "reported",
            "provider": selected["provider"],
            "generation": selected["generation"],
        }
    except FileNotFoundError:
        return {**result, "state": "not_initialized"}
    except ERRORS:
        return result


def archive_entries(path):
    """Inventory only; never claim archive integrity or an independent backup."""
    try:
        info = path.lstat()
        contract.require(
            path.resolve(strict=True) == path
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o022
        )
        with os.scandir(path) as entries:
            count = 0
            for _ in entries:
                count += 1
                contract.require(count <= 64)
        return {"state": "observed", "entries": count}
    except FileNotFoundError:
        return {"state": "not_initialized", "entries": None}
    except ERRORS:
        return {"state": "hold", "entries": None}


def unit(name):
    result = {"timer": "unknown", "result": "unknown"}
    # Fixed unit names only, no command output, environment or service argv.
    for suffix, prop, field, allowed in (
        ("timer", "ActiveState", "timer", ("active", "inactive", "failed")),
        ("service", "Result", "result", ("success", "exit-code", "timeout", "signal")),
    ):
        try:
            raw = subprocess.run(
                [
                    "/usr/bin/systemctl",
                    "show",
                    f"{name}.{suffix}",
                    "-p",
                    "LoadState",
                    "-p",
                    prop,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=1,
            ).stdout.strip()
            props = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
            if props.get("LoadState") == "loaded" and props.get(prop) in allowed:
                result[field] = props[prop]
        except (OSError, subprocess.SubprocessError):
            pass
    return result


def capture(base, now, unit_reader=unit):
    return contract.validate(
        {
            "schema": contract.SCHEMA,
            "captured_at": epoch(now),
            "ledger": ledger(base / "sender/events-v2.sqlite3"),
            "sample": sampled(base),
            "progress": progress(base / "sender/progress-v1.sqlite3"),
            "route": route(base / "sender/provider-authority.json"),
            "archives": {
                kind: archive_entries(base / "sender" / name)
                for kind, name in (
                    ("ledger", "archives"),
                    ("progress", "progress-archives"),
                    ("paired", "pair-archives"),
                )
            },
            "units": {
                key: unit_reader(name)
                for key, name in (
                    ("publisher", "quietmesh-eligible-source"),
                    ("sampler", "quietmesh-notify-sample"),
                    ("sender", "quietmesh-notify-send"),
                )
            },
        }
    )


def publish(doc, destination):
    data = contract.encode(contract.validate(doc))
    contract.require(len(data) <= contract.MAX_BYTES)
    root = destination.parent
    info = root.lstat()
    contract.require(
        root.resolve(strict=True) == root
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o750
    )
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as handle:
        temp = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), 0o640)
            handle.write(data)
            handle.flush()
            os.replace(temp, destination)
        finally:
            temp.unlink(missing_ok=True)


def main():
    try:
        contract.require(len(sys.argv) == 1 and os.geteuid() != 0)
        publish(capture(BASE, time.time()), DEST)
        print("PASS redacted notification observation; no delivery")
    except ERRORS:
        sys.exit("HOLD notification observation; no delivery or state mutation")


if __name__ == "__main__":
    main()
