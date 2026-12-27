"""Bounded, explicit archival of the private event ledger and source cursors.

No live restore, pruning, provider access, or automatic snapshot scheduling.
The archive is sensitive: it contains event bodies and evidence references.
"""
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import ExitStack, closing
from itertools import islice
from pathlib import Path

import notification_core as core
import notification_progress as progress
import notification_progress_state as progress_state
import notification_source as sources

SCHEMA = "quietmesh.notification.ledger-archive.v1"
PROGRESS_SCHEMA = "quietmesh.notification.progress-archive.v1"
PAIR_SCHEMA = "quietmesh.notification.paired-archive.v1"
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


def progress_projection(db):
    """Hash every validated progress row, including retry/claim and suppression evidence."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    progress_state.schema_check(db, version)
    require(db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",))
    definitions = {name: " ".join(sql.split()) for name, sql in
                   db.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")}
    expected = {
        "scopes": "CREATE TABLE scopes ( scope TEXT PRIMARY KEY, attempt_key TEXT NOT NULL, "
                  "latest TEXT NOT NULL, prior TEXT, accepted TEXT, last_accepted_at REAL )",
        "fences": "CREATE TABLE fences ( attempt_key TEXT PRIMARY KEY, source_receipt TEXT NOT NULL UNIQUE, "
                  "receipt TEXT NOT NULL )",
    }
    if version >= 2:
        expected["pending"] = ("CREATE TABLE pending ( scope TEXT PRIMARY KEY, observation TEXT NOT NULL, "
                               "attempts INTEGER NOT NULL, next_at REAL NOT NULL, token TEXT, lease_until REAL )")
    if version >= 3:
        expected["retirements"] = ("CREATE TABLE retirements ( scope TEXT PRIMARY KEY, "
                                   "source_receipt TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL )")
    require(definitions == expected)
    digest = hashlib.sha256(b"quietmesh.notification.progress-archive.v1\0")
    counts = dict.fromkeys(("scopes", "fences", "pending", "retirements"), 0)

    def add(kind, row):
        digest.update(core.encode([kind, list(row)]).encode("utf-8") + b"\n")

    add("schema", [version, sorted(definitions.items())])
    latest_by_scope = {}
    for row in db.execute("SELECT * FROM scopes ORDER BY scope"):
        scope, attempt, *_ = row
        latest, _, _, _ = progress_state.row_for(db, scope, attempt)
        require(scope not in latest_by_scope)
        latest_by_scope[scope] = latest
        counts["scopes"] += 1
        add("scope", row)
    for row in db.execute("SELECT * FROM fences ORDER BY attempt_key"):
        attempt, source_receipt, raw = row
        require(isinstance(raw, str) and len(raw.encode("utf-8")) <= progress.MAX_BYTES)
        receipt = progress_state.validate_fence(json.loads(raw))
        require(core.encode(receipt) == raw and attempt == progress_state.key(receipt, progress_state.ATTEMPT_KEYS)
                and source_receipt == progress_state.key(receipt, ("source", "receipt_id")))
        counts["fences"] += 1
        add("fence", row)
    if version >= 2:
        for row in db.execute("SELECT * FROM pending ORDER BY scope"):
            scope, *raw = row
            item, *_ = progress_state.pending_row(raw)
            require(scope in latest_by_scope and scope == progress_state.key(item, progress.IDENTITY))
            latest = latest_by_scope[scope]
            require(item["sequence"] <= latest["sequence"]
                    and (item == latest if item["sequence"] == latest["sequence"] else
                         core.event_time(item["observed_at"]) < core.event_time(latest["observed_at"])))
            counts["pending"] += 1
            add("pending", row)
    if version >= 3:
        for row in db.execute("SELECT * FROM retirements ORDER BY scope"):
            scope, source_receipt, raw = row
            require(isinstance(raw, str) and len(raw.encode("utf-8")) <= progress.MAX_BYTES)
            receipt = progress_state.validate_retirement(json.loads(raw))
            require(core.encode(receipt) == raw and scope in latest_by_scope
                    and source_receipt == progress_state.key(receipt, ("source", "receipt_id")))
            progress_state.check_retirement(receipt, latest_by_scope[scope])
            counts["retirements"] += 1
            add("retirement", row)
    return {"state_version": version, "counts": counts, "logical_sha256": digest.hexdigest()}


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


def project_path(path, projection=logical_projection):
    with closing(open_readonly(path)) as db:
        db.execute("BEGIN")
        return projection(db)


def export_snapshot(source, root):
    """Create a new, private verified event archive; caller serializes provider attempts."""
    return export_bundle(source, root, SCHEMA, "ledger", logical_projection)


def export_progress(source, root):
    """Explicit separate progress archive, no activation or production restore."""
    progress_state.private_file(source)
    return export_bundle(source, root, PROGRESS_SCHEMA, "progress", progress_projection)


def export_bundle(source, root, schema, kind, projection):
    root.mkdir(mode=0o700, exist_ok=True)
    private_path(root, directory=True)
    require(len(list(islice(root.iterdir(), MAX_ARCHIVES))) < MAX_ARCHIVES)
    with closing(open_readonly(source)) as db:
        db.execute("BEGIN")
        size = bounded_size(db)
        require(shutil.disk_usage(root).free >= size + 16 * 1024 * 1024)
        before = projection(db)
        bundle = Path(tempfile.mkdtemp(prefix=kind + "-", dir=root))
        try:
            snapshot = bundle / (kind + ".sqlite3")
            copy_db(db, snapshot, time.monotonic() + MAX_SECONDS)
            require(project_path(snapshot, projection) == before)
            manifest = {"schema": schema, **before, "bytes": snapshot.stat().st_size,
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
    """Verify exact event file and logical hashes; optional disposable SQLite restore."""
    return verify_bundle(bundle, rehearse, SCHEMA, "ledger", logical_projection)


def verify_progress(bundle, rehearse=False):
    """Verify the progress archive, preserving the exact schema and claim history."""
    return verify_bundle(bundle, rehearse, PROGRESS_SCHEMA, "progress", progress_projection)


def verify_bundle(bundle, rehearse, schema, kind, projection):
    private_path(bundle, directory=True)
    require({p.name for p in islice(bundle.iterdir(), 3)} == {kind + ".sqlite3", "manifest.json"})
    manifest_path, snapshot = bundle / "manifest.json", bundle / (kind + ".sqlite3")
    private_path(manifest_path)
    require(manifest_path.stat().st_size <= 2048)
    manifest = manifest_path.read_text(encoding="utf-8")
    private_path(snapshot)
    logical = project_path(snapshot, projection)
    actual = {"schema": schema, **logical, "bytes": snapshot.stat().st_size,
              "file_sha256": file_digest(snapshot)}
    require(manifest == core.encode(actual) + "\n")
    if rehearse:
        require(shutil.disk_usage(bundle.parent).free >= actual["bytes"] + 16 * 1024 * 1024)
        with tempfile.TemporaryDirectory(prefix="restore-test-", dir=bundle.parent) as scratch:
            target = Path(scratch) / (kind + ".sqlite3")
            with closing(open_readonly(snapshot)) as db:
                copy_db(db, target, time.monotonic() + MAX_SECONDS)
            require(project_path(target, projection) == logical)
    return {"archive": bundle.name, **actual, "restore_rehearsed": rehearse,
            "production_restore": False, "pruned": False}


def paired_links(ledger, progress_db):
    """Validate every explicitly marked terminal event against its exact durable fence."""
    count = 0
    for (raw,) in ledger.execute("SELECT event FROM events"):
        fence = sources.event_fence(core.load_event(raw.encode("utf-8")))
        if fence is None:
            continue
        require(progress_db is not None)
        stored = progress_db.execute("SELECT receipt FROM fences WHERE attempt_key=?",
                                     (progress_state.key(fence, progress_state.ATTEMPT_KEYS),)).fetchone()
        require(stored == (core.encode(fence),))
        count += 1
    return count


def pair_manifest(bundle):
    event_path, progress_path = bundle / "ledger.sqlite3", bundle / "progress.sqlite3"
    with ExitStack() as stack:
        ledger = stack.enter_context(closing(open_readonly(event_path)))
        ledger.execute("BEGIN")
        event_state = logical_projection(ledger)
        progress_db = None
        if progress_path.exists() or progress_path.is_symlink():
            progress_db = stack.enter_context(closing(open_readonly(progress_path)))
            progress_db.execute("BEGIN")
            progress_data = {**progress_projection(progress_db), "bytes": progress_path.stat().st_size,
                             "file_sha256": file_digest(progress_path)}
        else:
            # Before activation a missing progress ledger is expected, not an
            # empty initialized database or permission to restore over it.
            require(event_state["source_count"] == 0)
            progress_data = None
        return {"schema": PAIR_SCHEMA, "ledger": {**event_state, "bytes": event_path.stat().st_size,
                                                  "file_sha256": file_digest(event_path)},
                "progress": progress_data, "progress_state": "present" if progress_db else "not_initialized",
                "paired_terminal_events": paired_links(ledger, progress_db)}


def export_pair(events, progress_path, root):
    """One coordinated private checkpoint; caller holds the shared sender lock.

    Reserve both rollback-journal DBs before separate read-only backup handles
    copy them. An absent progress DB is represented explicitly and never created.
    """
    require(events.resolve() == events and progress_path.resolve() == progress_path
            and events.parent == progress_path.parent and events != progress_path)
    private_path(events)
    present = progress_path.exists() or progress_path.is_symlink()
    if present:
        private_path(progress_path)
        require(events.stat().st_dev == progress_path.stat().st_dev)
    root.mkdir(mode=0o700, exist_ok=True)
    private_path(root, directory=True)
    require(len(list(islice(root.iterdir(), MAX_ARCHIVES))) < MAX_ARCHIVES)
    with closing(sqlite3.connect(events, timeout=5)) as guard, ExitStack() as stack:
        require(guard.execute("PRAGMA main.journal_mode").fetchone()[0] == "delete")
        if present:
            guard.execute("ATTACH DATABASE ? AS progress", (str(progress_path),))
            require(guard.execute("PRAGMA progress.journal_mode").fetchone()[0] == "delete")
        guard.execute("BEGIN IMMEDIATE")
        ledger = stack.enter_context(closing(open_readonly(events)))
        ledger.execute("BEGIN")
        before = logical_projection(ledger)
        prog = None
        if present:
            prog = stack.enter_context(closing(open_readonly(progress_path)))
            prog.execute("BEGIN")
            progress_before = progress_projection(prog)
        else:
            require(before["source_count"] == 0)
            progress_before = None
        links = paired_links(ledger, prog)
        size = bounded_size(ledger) + (bounded_size(prog) if prog is not None else 0)
        require(shutil.disk_usage(root).free >= size + 16 * 1024 * 1024)
        bundle = Path(tempfile.mkdtemp(prefix="pair-", dir=root))
        try:
            deadline = time.monotonic() + MAX_SECONDS
            copy_db(ledger, bundle / "ledger.sqlite3", deadline)
            if prog is not None:
                copy_db(prog, bundle / "progress.sqlite3", deadline)
            require(present == (progress_path.exists() or progress_path.is_symlink()))
            manifest = pair_manifest(bundle)
            for key, value in before.items():
                require(manifest["ledger"][key] == value)
            if progress_before is not None:
                require(all(manifest["progress"][key] == value for key, value in progress_before.items()))
            require(manifest["paired_terminal_events"] == links)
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


def verify_pair(bundle, rehearse=False):
    """Verify both file/projection hashes together; restore only to disposable files."""
    private_path(bundle, directory=True)
    entries = {p.name for p in islice(bundle.iterdir(), 4)}
    require(entries in ({"ledger.sqlite3", "manifest.json"},
                        {"ledger.sqlite3", "progress.sqlite3", "manifest.json"}))
    manifest_path = bundle / "manifest.json"
    private_path(manifest_path)
    require(manifest_path.stat().st_size <= 4096)
    manifest = pair_manifest(bundle)
    require(manifest_path.read_text(encoding="utf-8") == core.encode(manifest) + "\n")
    if rehearse:
        total = manifest["ledger"]["bytes"] + (manifest["progress"]["bytes"] if manifest["progress"] else 0)
        require(shutil.disk_usage(bundle.parent).free >= total + 16 * 1024 * 1024)
        with tempfile.TemporaryDirectory(prefix="pair-restore-", dir=bundle.parent) as scratch:
            root = Path(scratch)
            deadline = time.monotonic() + MAX_SECONDS
            for name in ("ledger.sqlite3", "progress.sqlite3"):
                if name in entries:
                    with closing(open_readonly(bundle / name)) as source:
                        copy_db(source, root / name, deadline)
            restored = pair_manifest(root)
            # SQLite backup may change physical page metadata; exact logical
            # content and the link/absence posture must be identical.
            for name in ("ledger", "progress"):
                if manifest[name] is None:
                    require(restored[name] is None)
                else:
                    require(restored[name]["logical_sha256"] == manifest[name]["logical_sha256"])
            require(restored["paired_terminal_events"] == manifest["paired_terminal_events"]
                    and restored["progress_state"] == manifest["progress_state"])
    return {"archive": bundle.name, **manifest, "restore_rehearsed": rehearse,
            "production_restore": False, "pruned": False}


def inspect(root, kind="ledger"):
    """Read-only archive presence, not content validation or backup availability."""
    require(kind in ("ledger", "progress", "pair"))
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
                require(re.fullmatch(kind + r"-[a-z0-9_]{8}", entry.name))
                names = {p.name for p in islice(entry.iterdir(), 4)}
                if kind == "pair":
                    require(names in ({"ledger.sqlite3", "manifest.json"},
                                      {"ledger.sqlite3", "progress.sqlite3", "manifest.json"}))
                    private_path(entry / "ledger.sqlite3")
                    if "progress.sqlite3" in names:
                        private_path(entry / "progress.sqlite3")
                else:
                    require(names == {kind + ".sqlite3", "manifest.json"})
                    private_path(entry / (kind + ".sqlite3"))
                private_path(entry / "manifest.json")
                result["complete_candidates"] += 1
            except (OSError, ValueError):
                result["other_entries"] += 1
        return {**result, "state": "review" if result["other_entries"] or len(entries) >= MAX_ARCHIVES else "ready"}
    except OSError:
        return {**result, "state": "hold"}
