"""Bounded, explicit archival of the private event ledger and source cursors.

No live restore, pruning, provider access, or automatic snapshot scheduling.
The archive is sensitive: it contains event bodies and evidence references.
"""
import hashlib
import math
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from itertools import islice
from pathlib import Path

import notification_core as core
import notification_source as sources

SCHEMA = "quietmesh.notification.ledger-archive.v1"
MAX_BYTES = 256 * 1024 * 1024
MAX_ARCHIVES = 4
MAX_SECONDS = 20
EVENT_COLUMNS = ("id", "event", "profile", "status", "attempts", "next_at",
                 "created_at", "accepted_at", "priority")
SOURCE_COLUMNS = ("source", "stream", "initial_cursor", "cutoff", "current_cursor",
                  "last_after", "last_digest")
EVENT_DDL = ("CREATE TABLE events ( id TEXT PRIMARY KEY, event TEXT NOT NULL, profile TEXT NOT NULL, "
             "status TEXT NOT NULL CHECK(status IN ('pending','accepted','exhausted')), "
             "attempts INTEGER NOT NULL, next_at REAL NOT NULL, created_at REAL NOT NULL, "
             "accepted_at REAL, priority INTEGER NOT NULL )")
SOURCE_DDL = ("CREATE TABLE notification_sources ( source TEXT PRIMARY KEY, stream TEXT NOT NULL, "
              "initial_cursor INTEGER NOT NULL, cutoff TEXT NOT NULL, current_cursor INTEGER NOT NULL, "
              "last_after INTEGER, last_digest TEXT )")


def require(condition):
    if not condition:
        raise ValueError("invalid or unsafe notification ledger archive")


def private_path(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600))
    if not directory:
        require(info.st_nlink == 1 and 0 < info.st_size <= MAX_BYTES)


def open_readonly(path):
    private_path(path)
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def bounded_size(db):
    size = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
    require(0 < size <= MAX_BYTES)
    return size


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def logical_projection(db):
    """Hash all rows and retry/replay metadata in a single consistent transaction."""
    bounded_size(db)
    objects = db.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
    require(all(kind == "table" for kind, _, _ in objects))
    definitions = {name: " ".join(sql.split()) for _, name, sql in objects}
    require(definitions in ({"events": EVENT_DDL},
                            {"events": EVENT_DDL, "notification_sources": SOURCE_DDL}))
    require(tuple(x[1] for x in db.execute("PRAGMA table_info(events)")) == EVENT_COLUMNS)
    require(db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",))
    require(db.execute("SELECT count(*) FROM events").fetchone()[0] <= core.MAX_RETAINED_EVENTS)
    require(not db.execute("SELECT 1 FROM events WHERE length(CAST(event AS BLOB))>? LIMIT 1",
                           (core.MAX_EVENT_BYTES,)).fetchone())
    digest = hashlib.sha256(b"quietmesh.notification.ledger-archive.v1\0")
    counts = dict.fromkeys(("pending", "accepted", "exhausted"), 0)

    def add(kind, row):
        digest.update(core.encode([kind, list(row)]).encode("utf-8") + b"\n")

    add("tables", sorted(definitions.items()))
    ids = set()
    for row in db.execute("SELECT * FROM events ORDER BY id"):
        event_id, raw, profile, status, attempts, next_at, created_at, accepted_at, priority = row
        require(isinstance(raw, str))
        event = core.load_event(raw.encode("utf-8"))
        require(event_id == event["event_id"] and event_id not in ids and core.validate(event) == raw)
        require(profile in core.PROFILES and status in counts
                and type(attempts) is int and 0 <= attempts <= core.MAX_ATTEMPTS
                and type(priority) is int and priority == core.SEVERITIES.index(event["severity"])
                and finite(next_at) and finite(created_at))
        require((status == "accepted" and attempts > 0 and finite(accepted_at))
                or (status != "accepted" and accepted_at is None))
        require(status != "exhausted" or attempts == core.MAX_ATTEMPTS)
        require(status != "pending" or attempts < core.MAX_ATTEMPTS)
        ids.add(event_id)
        counts[status] += 1
        add("event", row)
    require(counts["pending"] + counts["exhausted"] <= core.MAX_EVENTS)
    source_count = 0
    if sources.has_table(db):
        require(tuple(x[1] for x in db.execute("PRAGMA table_info(notification_sources)")) == SOURCE_COLUMNS)
        require(db.execute("SELECT count(*) FROM notification_sources").fetchone()[0] <= sources.MAX_SOURCES)
        seen = set()
        for row in db.execute("SELECT * FROM notification_sources ORDER BY source"):
            source, stream, initial, cutoff, current, last_after, last_digest = row
            sources.identity(source, stream)
            require(source not in seen and sources.cursor(initial) <= sources.cursor(current))
            core.event_time(cutoff)
            require((last_after is None and last_digest is None and initial == current)
                    or (type(last_after) is int and initial <= last_after < current
                        and isinstance(last_digest, str) and re.fullmatch("[0-9a-f]{64}", last_digest)))
            seen.add(source)
            source_count += 1
            add("source", row)
    return {"counts": counts, "source_count": source_count, "logical_sha256": digest.hexdigest()}


def file_digest(path):
    private_path(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fsync_path(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_db(source, target, deadline):
    # Create with restrictive permissions before SQLite starts writing.
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(target, timeout=5)) as destination:
        def progress(_status, _remaining, _total):
            if time.monotonic() > deadline:
                raise TimeoutError("archive copy time budget exceeded")
        source.backup(destination, pages=128, progress=progress, sleep=0.05)
    fsync_path(target)


def project_path(path):
    with closing(open_readonly(path)) as db:
        db.execute("BEGIN")
        return logical_projection(db)


def export_snapshot(source, root):
    """Create a new, private verified archive; caller serializes provider attempts."""
    root.mkdir(mode=0o700, exist_ok=True)
    private_path(root, directory=True)
    require(len(list(islice(root.iterdir(), MAX_ARCHIVES))) < MAX_ARCHIVES)
    with closing(open_readonly(source)) as db:
        db.execute("BEGIN")
        size = bounded_size(db)
        require(shutil.disk_usage(root).free >= size + 16 * 1024 * 1024)
        before = logical_projection(db)
        bundle = Path(tempfile.mkdtemp(prefix="ledger-", dir=root))
        try:
            snapshot = bundle / "ledger.sqlite3"
            copy_db(db, snapshot, time.monotonic() + MAX_SECONDS)
            require(project_path(snapshot) == before)
            manifest = {"schema": SCHEMA, **before, "bytes": snapshot.stat().st_size,
                        "file_sha256": file_digest(snapshot)}
            fd = os.open(bundle / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(core.encode(manifest) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            fsync_dir(bundle)
            fsync_dir(root)
        except BaseException:
            shutil.rmtree(bundle)
            raise
    return {"archive": bundle.name, **manifest, "production_restore": False, "pruned": False}


def verify_archive(bundle, rehearse=False):
    """Verify exact file + logical hashes; optional disposable SQLite restore."""
    private_path(bundle, directory=True)
    require({p.name for p in islice(bundle.iterdir(), 3)} == {"ledger.sqlite3", "manifest.json"})
    manifest_path, snapshot = bundle / "manifest.json", bundle / "ledger.sqlite3"
    private_path(manifest_path)
    require(manifest_path.stat().st_size <= 2048)
    manifest = manifest_path.read_text(encoding="utf-8")
    private_path(snapshot)
    actual = {"schema": SCHEMA, **project_path(snapshot), "bytes": snapshot.stat().st_size,
              "file_sha256": file_digest(snapshot)}
    require(manifest == core.encode(actual) + "\n")
    if rehearse:
        require(shutil.disk_usage(bundle.parent).free >= actual["bytes"] + 16 * 1024 * 1024)
        with tempfile.TemporaryDirectory(prefix="restore-test-", dir=bundle.parent) as scratch:
            target = Path(scratch) / "ledger.sqlite3"
            with closing(open_readonly(snapshot)) as db:
                copy_db(db, target, time.monotonic() + MAX_SECONDS)
            require(project_path(target) == {k: actual[k] for k in ("counts", "source_count", "logical_sha256")})
    return {"archive": bundle.name, **actual, "restore_rehearsed": rehearse,
            "production_restore": False, "pruned": False}


def inspect(root):
    """Read-only archive presence, not content validation or backup availability."""
    result = {"state": "not_initialized", "capacity": MAX_ARCHIVES, "complete_candidates": 0,
              "other_entries": 0, "content_verified": False}
    try:
        private_path(root, directory=True)
    except FileNotFoundError:
        return result
    except (OSError, ValueError):
        return {**result, "state": "hold"}
    try:
        entries = list(islice(root.iterdir(), MAX_ARCHIVES + 1))
        if len(entries) > MAX_ARCHIVES:
            return {**result, "state": "hold"}
        for entry in entries:
            try:
                private_path(entry, directory=True)
                require(re.fullmatch(r"ledger-[a-z0-9_]{8}", entry.name))
                require({p.name for p in islice(entry.iterdir(), 3)} == {"ledger.sqlite3", "manifest.json"})
                private_path(entry / "ledger.sqlite3")
                private_path(entry / "manifest.json")
                result["complete_candidates"] += 1
            except (OSError, ValueError):
                result["other_entries"] += 1
        return {**result, "state": "review" if result["other_entries"] or len(entries) >= MAX_ARCHIVES else "ready"}
    except OSError:
        return {**result, "state": "hold"}
