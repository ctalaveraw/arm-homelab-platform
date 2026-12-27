"""Bounded durable progress baselines and terminal suppression, no live routing.

Only an authenticated future adapter may call these primitives. An acceptance
call is the caller's assertion of provider acceptance, not device receipt.
There is no credential, scheduler, infrastructure or transport dependency.
"""
import hashlib
import json
import math
import os
import sqlite3
import stat
import uuid
from contextlib import closing

import notification_core as core
import notification_policy as policy
import notification_progress as progress
from notification_provider import validate_presentation

VERSION = 3
MAX_ATTEMPTS = 4
CLAIM_SECONDS = 30
MIN_DISPATCH_SECONDS = 20
ELIGIBLE = ("routine_eligible", "milestone_eligible")
MAX_SCOPES = 256
MAX_FENCES = 256
MAX_RETIREMENTS = 256
MAX_DB_BYTES = 32 * 1024 * 1024
ATTEMPT_KEYS = ("source", "operation_id", "correlation_id", "attempt")


class ProgressHold(ValueError):
    """Invalid, conflicting or exhausted progress state; do not advance."""


def require(condition):
    if not condition:
        raise ProgressHold("operation progress state held")


def key(observation, names):
    return core.encode([observation[name] for name in names])


def private_file(path):
    require(path.is_file() and not path.is_symlink())
    if os.name == "posix":
        info = path.stat()
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)


def schema_check(db, version=VERSION):
    require(version in (1, 2, VERSION) and db.execute("PRAGMA user_version").fetchone()[0] == version)
    tables = {"scopes", "fences"} | ({"pending"} if version >= 2 else set())
    if version >= 3:
        tables.add("retirements")
    require({row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE sql IS NOT NULL")} == tables)
    require(db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
            <= MAX_DB_BYTES)
    columns_by_table = {
        "scopes": ("scope", "attempt_key", "latest", "prior", "accepted", "last_accepted_at"),
        "fences": ("attempt_key", "source_receipt", "receipt"),
    }
    if version >= 2:
        columns_by_table["pending"] = ("scope", "observation", "attempts", "next_at", "token", "lease_until")
    if version >= 3:
        columns_by_table["retirements"] = ("scope", "source_receipt", "receipt")
    for table, columns in columns_by_table.items():
        info = db.execute(f"PRAGMA table_info({table})").fetchall()
        require(tuple(row[1] for row in info) == columns and tuple(row[5] for row in info)
                == (1, *([0] * (len(columns) - 1))))
    require(db.execute("SELECT count(*) FROM scopes").fetchone()[0] <= MAX_SCOPES)
    require(db.execute("SELECT count(*) FROM fences").fetchone()[0] <= MAX_FENCES)
    if version >= 2:
        require(db.execute("SELECT count(*) FROM pending").fetchone()[0] <= MAX_SCOPES)
        require(not db.execute("SELECT 1 FROM pending LEFT JOIN scopes USING(scope) WHERE scopes.scope IS NULL").fetchone())
    if version >= 3:
        require(db.execute("SELECT count(*) FROM retirements").fetchone()[0] <= MAX_RETIREMENTS)
        require(not db.execute("SELECT 1 FROM retirements LEFT JOIN scopes USING(scope) "
                               "WHERE scopes.scope IS NULL").fetchone())


def connect(path):
    """Create only for explicit primitive calls; private caller-owned location."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    private_file(path)
    db = sqlite3.connect(path, timeout=5)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            require(not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone())
            db.execute("""CREATE TABLE scopes (
                scope TEXT PRIMARY KEY, attempt_key TEXT NOT NULL, latest TEXT NOT NULL,
                prior TEXT, accepted TEXT, last_accepted_at REAL
            )""")
            db.execute("""CREATE TABLE fences (
                attempt_key TEXT PRIMARY KEY, source_receipt TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL
            )""")
            db.execute("PRAGMA user_version=1")
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            # Additive migration; existing baselines/fences are not rewritten.
            schema_check(db, 1)
            db.execute("""CREATE TABLE pending (
                scope TEXT PRIMARY KEY, observation TEXT NOT NULL,
                attempts INTEGER NOT NULL, next_at REAL NOT NULL,
                token TEXT, lease_until REAL
            )""")
            db.execute("PRAGMA user_version=2")
        if db.execute("PRAGMA user_version").fetchone()[0] == 2:
            schema_check(db, 2)
            db.execute("""CREATE TABLE retirements (
                scope TEXT PRIMARY KEY, source_receipt TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL
            )""")
            db.execute("PRAGMA user_version=3")
        schema_check(db)
        limit = MAX_DB_BYTES // db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={limit}")
        db.commit()
    except Exception:
        db.close()
        raise
    return db


def decode(raw):
    if raw is None:
        return None
    require(isinstance(raw, str) and len(raw.encode("utf-8")) <= progress.MAX_BYTES)
    value = progress.validate(json.loads(raw))
    require(core.encode(value) == raw)
    return value


def row_for(db, scope, attempt):
    row = db.execute("SELECT attempt_key,latest,prior,accepted,last_accepted_at FROM scopes WHERE scope=?",
                     (scope,)).fetchone()
    if row is None:
        return None
    require(row[0] == attempt)
    latest, prior, accepted = (decode(raw) for raw in row[1:4])
    for item in (latest, prior, accepted):
        if item is not None:
            require(key(item, progress.IDENTITY) == scope)
    require(latest is not None and key(latest, ATTEMPT_KEYS) == attempt)
    if prior is not None:
        require(progress.compare(prior, latest) == "comparable")
    if accepted is not None:
        require(progress.compare(accepted, latest) in ("comparable", "replay"))
        require(type(row[4]) in (int, float) and math.isfinite(row[4]))
    elif row[4] is not None:
        require(type(row[4]) in (int, float) and math.isfinite(row[4]))
    return latest, prior, accepted, row[4]


def fenced(db, attempt):
    return db.execute("SELECT 1 FROM fences WHERE attempt_key=?", (attempt,)).fetchone() is not None


def retired(db, scope):
    return db.execute("SELECT 1 FROM retirements WHERE scope=?", (scope,)).fetchone() is not None


def outcome(state, preview):
    return {"state": state, "preview": preview, "delivery_eligible": False}


def suppressed(preview, reason):
    return {**preview, "decision": reason, "milestones_crossed": [],
            "recent_rate_per_second": None, "rate_window_seconds": None,
            "estimated_remaining_seconds": None, "rate_basis": "unavailable"}


def evaluate(observation, prior, accepted, last_at, current, delivery_policy, minutes, milestone_percent):
    result = progress.evaluate(observation, prior, accepted, last_at if accepted is not None else None,
                               current, delivery_policy, minutes, milestone_percent)
    # A denominator rebase invalidates the old accepted counter but not the
    # cooldown. Never resurrect an old accepted baseline by returning to its total.
    if accepted is None and last_at is not None:
        require(last_at <= current + 5)
        if result["decision"] == "routine_eligible":
            result["decision"] = policy.decision(True, False, current, last_at, delivery_policy, minutes)
    return result


def record(path, observation, current, delivery_policy="normal", minutes=policy.DEFAULT_MINUTES,
           milestone_percent=0):
    """Atomically retain the latest/adjacent samples and preview against acceptance.

    A replay uses the prior persisted sample, not the replay as a new sample.
    Different scopes are independent; a terminal fence suppresses all phases of
    that exact attempt. No implied phase transition/retirement or provider call.
    """
    initial = progress.evaluate(observation, None, None, None, current, delivery_policy, minutes,
                                milestone_percent)
    if initial["decision"] == "stale_observation":
        return outcome("stale", initial)
    scope, attempt = (key(observation, fields) for fields in (progress.IDENTITY, ATTEMPT_KEYS))
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        result = record_in_transaction(db, observation, scope, attempt, initial, current,
                                       delivery_policy, minutes, milestone_percent)
        db.commit()
        return result


def record_in_transaction(db, observation, scope, attempt, initial, current,
                          delivery_policy, minutes, milestone_percent):
    if fenced(db, attempt):
        return outcome("terminal_fenced", suppressed(initial, "terminal_fenced"))
    if retired(db, scope):
        return outcome("phase_retired", suppressed(initial, "phase_retired"))
    active = db.execute("SELECT lease_until FROM pending WHERE scope=? AND token IS NOT NULL",
                        (scope,)).fetchone()
    if active is not None:
        require(finite(active[0]))
        if current < active[0]:
            return outcome("claim_active", suppressed(initial, "claim_active"))
    row = row_for(db, scope, attempt)
    if row is None:
        require(db.execute("SELECT count(*) FROM scopes").fetchone()[0] < MAX_SCOPES)
        db.execute("INSERT INTO scopes VALUES (?,?,?,NULL,NULL,NULL)",
                   (scope, attempt, core.encode(observation)))
        return outcome("recorded", initial)
    latest, prior, accepted, last_at = row
    comparison = progress.compare(latest, observation)
    if comparison in ("conflict", "out_of_order", "counter_regressed"):
        return outcome("hold", suppressed(initial, "hold_inconsistent_observation"))
    if comparison == "replay":
        result = evaluate(latest, prior, accepted, last_at, current,
                          delivery_policy, minutes, milestone_percent)
        return outcome("replayed", result)
    if comparison == "denominator_changed":
        prior, accepted = None, None
    else:
        require(comparison == "comparable")
        prior = latest
    result = evaluate(observation, prior, accepted, last_at, current,
                      delivery_policy, minutes, milestone_percent)
    if result["decision"] == "hold_inconsistent_observation":
        return outcome("hold", result)
    db.execute("UPDATE scopes SET latest=?,prior=?,accepted=? WHERE scope=?",
               (core.encode(observation), None if prior is None else core.encode(prior),
                None if accepted is None else core.encode(accepted), scope))
    return outcome("rebased" if comparison == "denominator_changed" else "recorded", result)

def record_acceptance(path, observation, accepted_at, current):
    """Record an exact latest-sample acceptance; never sends or infers acceptance.

    A caller must serialize actual provider delivery and this acknowledgement.
    Superseded content or an existing terminal fence is a hold, not a retry.
    """
    progress.validate(observation)
    require(type(accepted_at) in (int, float) and math.isfinite(accepted_at)
            and type(current) in (int, float) and math.isfinite(current)
            and core.event_time(observation["emitted_at"]) - 5 <= accepted_at <= current + 5)
    require(path.exists())
    scope, attempt = (key(observation, fields) for fields in (progress.IDENTITY, ATTEMPT_KEYS))
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        require(not fenced(db, attempt) and not retired(db, scope))
        require(not db.execute("SELECT 1 FROM pending WHERE scope=?", (scope,)).fetchone())
        row = row_for(db, scope, attempt)
        require(row is not None and row[0] == observation)
        _, _, accepted, last_at = row
        if accepted == observation:
            return False
        require(last_at is None or accepted_at >= last_at)
        db.execute("UPDATE scopes SET accepted=?,last_accepted_at=? WHERE scope=?",
                   (core.encode(observation), accepted_at, scope))
        db.commit()
        return True


def validate_fence(receipt):
    require(isinstance(receipt, dict) and set(receipt) == {*ATTEMPT_KEYS, "receipt_id", "outcome", "occurred_at"})
    core.string(receipt["source"], 128, r"[a-z][a-z0-9_.-]{0,127}")
    for field in ("operation_id", "correlation_id"):
        core.string(receipt[field], 256)
    require(progress.integer(receipt["attempt"], 1))
    core.string(receipt["receipt_id"], 256, r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")
    require(receipt["outcome"] in ("completed", "failed"))
    core.event_time(receipt["occurred_at"])
    return receipt


def fence_in_transaction(db, receipt, current, schema="main"):
    """Exact attempt fence in a caller-owned write transaction on a fixed schema."""
    require(db.in_transaction and schema in ("main", "progress"))
    validate_fence(receipt)
    require(finite(current) and core.event_time(receipt["occurred_at"]) <= current + 5)
    attempt = key(receipt, ATTEMPT_KEYS)
    raw = core.encode(receipt)
    table = f"{schema}.fences"
    row = db.execute(f"SELECT receipt FROM {table} WHERE attempt_key=?", (attempt,)).fetchone()
    if row is not None:
        require(row[0] == raw)
        return False
    require(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] < MAX_FENCES)
    source_receipt = key(receipt, ("source", "receipt_id"))
    require(not db.execute(f"SELECT 1 FROM {table} WHERE source_receipt=?", (source_receipt,)).fetchone())
    db.execute(f"INSERT INTO {table} VALUES (?,?,?)", (attempt, source_receipt, raw))
    return True


def fence_attempt(path, receipt, current):
    """Retain an explicit terminal receipt for an exact attempt; no verification or delivery."""
    validate_fence(receipt)
    require(finite(current) and core.event_time(receipt["occurred_at"]) <= current + 5)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        created = fence_in_transaction(db, receipt, current)
        db.commit()
        return created


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def pending_row(raw):
    observation, attempts, next_at, token, lease_until = raw
    item = decode(observation)
    require(item is not None and type(attempts) is int and 0 <= attempts <= MAX_ATTEMPTS)
    require(finite(next_at) and (token is None) == (lease_until is None))
    if token is not None:
        core.string(token, 32, r"[0-9a-f]{32}")
        require(attempts > 0 and finite(lease_until) and lease_until <= next_at)
    return item, attempts, next_at, token, lease_until


def queue_in_transaction(db, observation, initial, current, delivery_policy, minutes, milestone_percent):
    """Coalesce one validated observation inside the caller's transaction."""
    scope, attempt = (key(observation, fields) for fields in (progress.IDENTITY, ATTEMPT_KEYS))
    raw = db.execute("SELECT observation,attempts,next_at,token,lease_until FROM pending WHERE scope=?",
                     (scope,)).fetchone()
    old = pending_row(raw) if raw is not None else None
    if old is not None:
        require(key(old[0], progress.IDENTITY) == scope)
    result = record_in_transaction(db, observation, scope, attempt, initial, current,
                                   delivery_policy, minutes, milestone_percent)
    if result["state"] in ("recorded", "replayed", "rebased") and result["preview"]["decision"] in ELIGIBLE:
        if old is None:
            db.execute("INSERT INTO pending VALUES (?,?,0,?,NULL,NULL)",
                       (scope, core.encode(observation), current))
        elif old[0] != observation:
            db.execute("UPDATE pending SET observation=?,token=NULL,lease_until=NULL WHERE scope=?",
                       (core.encode(observation), scope))
        result["pending"] = "exhausted" if old is not None and old[1] == MAX_ATTEMPTS else "queued"
    return result


def queue(path, observation, current, delivery_policy="normal", minutes=policy.DEFAULT_MINUTES,
          milestone_percent=0):
    """Atomically record/coalesce a single observation; never send."""
    initial = progress.evaluate(observation, None, None, None, current, delivery_policy, minutes,
                                milestone_percent)
    if initial["decision"] == "stale_observation":
        return outcome("stale", initial)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        result = queue_in_transaction(db, observation, initial, current, delivery_policy, minutes, milestone_percent)
        db.commit()
        return result


def queue_batch(path, observations, current, delivery_policy="normal", minutes=policy.DEFAULT_MINUTES,
                milestone_percent=0):
    """Atomic authenticated latest-set admission; no state initialization or retirement on omission."""
    private_file(path)
    require(isinstance(observations, list) and len(observations) <= MAX_SCOPES)
    prepared = []
    seen = set()
    for observation in observations:
        initial = progress.evaluate(observation, None, None, None, current, delivery_policy, minutes,
                                    milestone_percent)
        scope = key(observation, progress.IDENTITY)
        require(scope not in seen)
        seen.add(scope)
        if initial["decision"] != "stale_observation":
            prepared.append((observation, initial))
    if not prepared:
        return set()
    allowed = set()
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        for observation, initial in prepared:
            result = queue_in_transaction(db, observation, initial, current, delivery_policy, minutes, milestone_percent)
            require(result["state"] != "hold")
            if result.get("pending") == "queued":
                allowed.add(observation_digest(observation))
        db.commit()
    return allowed


def claim(path, current, delivery_policy="normal", minutes=policy.DEFAULT_MINUTES,
          milestone_percent=0, profile="concise", *, allowed=None):
    """Persist a bounded attempt before returning a neutral presentation.

    No provider call. A future adapter must serialize actual I/O with producer
    mutation and terminal fencing, and finish within the claim window. A lost
    acknowledgement may lead to duplicate provider acceptance after expiry.
    """
    require(finite(current) and profile in core.PROFILES and delivery_policy in policy.POLICIES)
    policy.interval_seconds(minutes)
    policy.validate_milestone(milestone_percent)
    if not path.exists() and not path.is_symlink():
        return None
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        candidates = db.execute("SELECT scope,observation,attempts,next_at,token,lease_until FROM pending "
                                "ORDER BY next_at,scope").fetchall()
        for scope, *raw in candidates:
            item, attempts, next_at, _, _ = pending_row(raw)
            require(key(item, progress.IDENTITY) == scope)
            if allowed is not None and observation_digest(item) not in allowed:
                continue
            if attempts >= MAX_ATTEMPTS or current < next_at:
                continue
            attempt = key(item, ATTEMPT_KEYS)
            if fenced(db, attempt) or retired(db, scope):
                continue
            row = row_for(db, scope, attempt)
            require(row is not None)
            latest, prior, accepted, last_at = row
            if latest != item:
                continue
            preview = evaluate(item, prior, accepted, last_at, current,
                               delivery_policy, minutes, milestone_percent)
            if preview["decision"] not in ELIGIBLE:
                continue
            token = uuid.uuid4().hex
            lease_until = current + CLAIM_SECONDS
            delay = 60 * 2**attempts
            db.execute("UPDATE pending SET attempts=?,next_at=?,token=?,lease_until=? WHERE scope=?",
                       (attempts + 1, current + delay, token, lease_until, scope))
            presentation = progress.render_preview(preview, profile)
            db.commit()
            return {"observation": item, "presentation": presentation, "token": token,
                    "lease_until": lease_until, "attempt": attempts + 1, "delivery_eligible": False}
        return None


def settle(path, observation, token, current, provider_accepted):
    """Exact claim acknowledgement or failure, atomic with the accepted baseline.

    No late or stale-token acknowledgement, no implicit rearm or terminal claim.
    Unknown outcomes consume a retry budget; the caller must not claim exactly once.
    """
    progress.validate(observation)
    require(finite(current) and type(provider_accepted) is bool and isinstance(token, str) and path.exists())
    scope, attempt = (key(observation, fields) for fields in (progress.IDENTITY, ATTEMPT_KEYS))
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        raw = db.execute("SELECT observation,attempts,next_at,token,lease_until FROM pending WHERE scope=?",
                         (scope,)).fetchone()
        require(raw is not None)
        item, _, _, active, lease_until = pending_row(raw)
        require(active is not None and active == token and item == observation
                and lease_until - CLAIM_SECONDS <= current < lease_until)
        if provider_accepted:
            accept_in_transaction(db, scope, attempt, observation, current)
        else:
            db.execute("UPDATE pending SET token=NULL,lease_until=NULL WHERE scope=?", (scope,))
        db.commit()
        return provider_accepted


def accept_in_transaction(db, scope, attempt, observation, current):
    require(not fenced(db, attempt) and not retired(db, scope))
    row = row_for(db, scope, attempt)
    require(row is not None and row[0] == observation)
    require(row[3] is None or current >= row[3])
    db.execute("UPDATE scopes SET accepted=?,last_accepted_at=? WHERE scope=?",
               (core.encode(observation), current, scope))
    db.execute("DELETE FROM pending WHERE scope=?", (scope,))


def dispatch_one(path, send, wall_clock, monotonic_clock, delivery_policy="normal",
                 minutes=policy.DEFAULT_MINUTES, milestone_percent=0, profile="concise", *,
                 allowed=None, still_current=None):
    """Trusted caller only: serialize one provider attempt with state mutations.

    The retry claim commits before transport. Reacquire the database write
    lock, revalidate the claim and current eligibility, then keep the lock
    through provider I/O and settlement. All state writers use BEGIN IMMEDIATE.
    A provider must implement bounded I/O and never internally retry or call
    state mutators. A late/failed/ambiguous result cannot mark acceptance.
    No production caller is enabled by this primitive.
    """
    require(callable(send) and callable(wall_clock) and callable(monotonic_clock))
    claimed_at = wall_clock()
    claimed_mono = monotonic_clock()
    require(finite(claimed_at) and finite(claimed_mono))
    claimed = (claim(path, claimed_at, delivery_policy, minutes, milestone_percent, profile)
               if allowed is None else claim(path, claimed_at, delivery_policy, minutes, milestone_percent, profile, allowed=allowed))
    if claimed is None:
        return "no_ready"
    observation = claimed["observation"]
    scope, attempt = (key(observation, fields) for fields in (progress.IDENTITY, ATTEMPT_KEYS))
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        raw = db.execute("SELECT observation,attempts,next_at,token,lease_until FROM pending WHERE scope=?",
                         (scope,)).fetchone()
        if raw is None or fenced(db, attempt) or retired(db, scope):
            return "claim_suppressed"
        item, attempts, _, token, lease_until = pending_row(raw)
        if (item != observation or token != claimed["token"] or attempts != claimed["attempt"]
                or lease_until != claimed["lease_until"]):
            return "claim_superseded"
        if still_current is not None and not still_current(observation):
            return "claim_source_held"
        started = wall_clock()
        started_mono = monotonic_clock()
        require(finite(started) and finite(started_mono))
        if (started < claimed_at or started_mono < claimed_mono
                or lease_until - started < MIN_DISPATCH_SECONDS
                or CLAIM_SECONDS - (started_mono - claimed_mono) < MIN_DISPATCH_SECONDS):
            return "claim_window_insufficient"
        row = row_for(db, scope, attempt)
        require(row is not None)
        latest, prior, accepted, last_at = row
        if latest != observation:
            return "claim_superseded"
        preview = evaluate(latest, prior, accepted, last_at, started,
                           delivery_policy, minutes, milestone_percent)
        if preview["decision"] not in ELIGIBLE:
            return "claim_suppressed"
        presentation = validate_presentation(progress.render_preview(preview, profile))
        try:
            response = send(presentation)
        except Exception:  # noqa: BLE001 - provider exception may contain secrets; outcome is ambiguous.
            return "provider_outcome_unknown"
        finished = wall_clock()
        finished_mono = monotonic_clock()
        if (response is not None or not finite(finished) or not finite(finished_mono) or finished < started
                or finished_mono < started_mono or finished >= lease_until
                or finished_mono - claimed_mono >= CLAIM_SECONDS):
            return "provider_outcome_unknown"
        accept_in_transaction(db, scope, attempt, observation, finished)
        db.commit()
        return "accepted"


def dispatch_readiness(inventory):
    """Read-only deployment posture; not a trusted producer or activation decision."""
    return {"state": "dormant", "producer_contract_eligible": False,
            "activation_authorized": False, "live_dispatch_enabled": False,
            "progress_state": inventory["state"],
            "pending_scopes": inventory["pending_scopes"]}


def observation_digest(item):
    return hashlib.sha256(core.encode(progress.validate(item)).encode("utf-8")).hexdigest()


def validate_retirement(receipt):
    """Explicit producer assertion about a specific phase/unit, not operation completion."""
    require(isinstance(receipt, dict) and set(receipt) == {
        *progress.IDENTITY, "sequence", "observation_sha256", "receipt_id", "occurred_at",
    })
    core.string(receipt["source"], 128, r"[a-z][a-z0-9_.-]{0,127}")
    for field in ("operation_id", "correlation_id"):
        core.string(receipt[field], 256)
    core.string(receipt["phase"], 128, r"[a-z][a-z0-9_.-]{0,127}")
    require(receipt["unit"] in progress.UNITS and progress.integer(receipt["attempt"], 1)
            and progress.integer(receipt["sequence"], 1))
    core.string(receipt["observation_sha256"], 64, r"[0-9a-f]{64}")
    core.string(receipt["receipt_id"], 256, r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")
    core.event_time(receipt["occurred_at"])
    return receipt


def check_retirement(receipt, latest):
    require(key(receipt, progress.IDENTITY) == key(latest, progress.IDENTITY)
            and receipt["sequence"] == latest["sequence"]
            and receipt["observation_sha256"] == observation_digest(latest)
            and core.event_time(receipt["occurred_at"]) >= core.event_time(latest["emitted_at"]))


def retire_scope(path, receipt, current):
    """Permanently suppress one exact phase/unit of one attempt; retain all evidence.

    Other scopes continue. An authenticated adapter must supply explicit evidence;
    arrival order or reaching 100% cannot retire a scope. An in-flight external
    request cannot be retracted. No implicit reopen, prune or provider call.
    """
    validate_retirement(receipt)
    require(finite(current) and core.event_time(receipt["occurred_at"]) <= current + 5 and path.exists())
    scope, attempt = (key(receipt, fields) for fields in (progress.IDENTITY, ATTEMPT_KEYS))
    raw = core.encode(receipt)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT receipt FROM retirements WHERE scope=?", (scope,)).fetchone()
        if existing is not None:
            require(existing[0] == raw)
            return False
        require(not fenced(db, attempt))
        row = row_for(db, scope, attempt)
        require(row is not None)
        check_retirement(receipt, row[0])
        require(db.execute("SELECT count(*) FROM retirements").fetchone()[0] < MAX_RETIREMENTS)
        source_receipt = key(receipt, ("source", "receipt_id"))
        require(not db.execute("SELECT 1 FROM retirements WHERE source_receipt=?", (source_receipt,)).fetchone())
        db.execute("INSERT INTO retirements VALUES (?,?,?)", (scope, source_receipt, raw))
        db.commit()
        return True


def inspect(path):
    """Bounded redacted state counts only; never initialize or expose evidence."""
    result = {"state": "not_initialized", "pending_scopes": 0, "exhausted_scopes": 0,
              "fenced_pending_scopes": 0, "retired_scopes": 0, "retired_pending_scopes": 0,
              "retirement_capacity": MAX_RETIREMENTS, "scope_capacity": MAX_SCOPES, "fence_capacity": MAX_FENCES,
              "scopes": 0, "fenced_scopes": 0, "terminal_fences": 0, "delivery_eligible": False}
    if not path.exists() and not path.is_symlink():
        return result
    try:
        private_file(path)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.execute("BEGIN")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            schema_check(db, version)
            scopes = db.execute("SELECT count(*) FROM scopes").fetchone()[0]
            fences = db.execute("SELECT count(*) FROM fences").fetchone()[0]
            blocked = db.execute("SELECT count(*) FROM scopes JOIN fences USING(attempt_key)").fetchone()[0]
            require(0 <= blocked <= scopes <= MAX_SCOPES and 0 <= fences <= MAX_FENCES)
            counts = {}
            if version >= 2:
                pending = db.execute("SELECT count(*) FROM pending").fetchone()[0]
                exhausted = db.execute("SELECT count(*) FROM pending WHERE attempts=?", (MAX_ATTEMPTS,)).fetchone()[0]
                fenced_pending = db.execute("SELECT count(*) FROM pending JOIN scopes USING(scope) "
                                            "JOIN fences USING(attempt_key)").fetchone()[0]
                counts = {"pending_scopes": pending, "exhausted_scopes": exhausted,
                          "fenced_pending_scopes": fenced_pending}
            if version >= 3:
                counts["retired_scopes"] = db.execute("SELECT count(*) FROM retirements").fetchone()[0]
                counts["retired_pending_scopes"] = db.execute(
                    "SELECT count(*) FROM pending JOIN retirements USING(scope)").fetchone()[0]
            at_capacity = (scopes == MAX_SCOPES or fences == MAX_FENCES
                           or counts.get("retired_scopes", 0) == MAX_RETIREMENTS)
            return {**result, **counts, "state": "review" if at_capacity else
                    ("legacy" if version < VERSION else "ready"),
                    "scopes": scopes, "fenced_scopes": blocked, "terminal_fences": fences}
    except (ValueError, OSError, sqlite3.Error):
        return {**result, "state": "hold"}
