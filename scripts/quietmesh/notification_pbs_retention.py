"""Offline review of owner-attested PBS retention evidence, never a PBS client."""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_pbs_cycle as cycle

SCHEMA = "quietmesh.notification.pbs-retention-review.v1"
OBSERVATION = "quietmesh.notification.pbs-owner-observation.v1"
POLICY = "quietmesh.notification.pbs-retention-policy.v1"
MAX_BYTES = 256 * 1024
MAX_SNAPSHOTS = 1024
MAX_OBSERVATION_AGE = 3600


def require(condition):
    if not condition:
        raise ValueError("offline retention review held")


def unique(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def read_pinned(path, digest):
    """Read only private bounded bytes pinned independently by the owner."""
    require(cycle.HEX.fullmatch(digest) and path.is_absolute() and path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
                and stat.S_IMODE(before.st_mode) in (0o400, 0o600) and before.st_nlink == 1
                and 0 < before.st_size <= MAX_BYTES)
        raw = stream.read(MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
        require(len(raw) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
                and hashlib.sha256(raw).hexdigest() == digest)
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict) and raw == cycle.encoded(value))
    return value


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def review(plan, plan_sha, receipt, receipt_sha, observation, observation_sha, policy, policy_sha, now):
    for obj, digest in ((plan, plan_sha), (receipt, receipt_sha),
                        (observation, observation_sha), (policy, policy_sha)):
        require(cycle.HEX.fullmatch(digest) and cycle.sha(obj) == digest)
    require(set(plan) == {"schema", "package", "receipt_sha256", "authority_sha256", "manifest_sha256",
                          "repository", "namespace", "backup_id", "keyfile", "keyfile_sha256",
                          "rate_mib", "runs", "backup_time"} and plan["schema"] == cycle.SCHEMA
            and cycle.REPOSITORY.fullmatch(plan["repository"])
            and plan["repository"].rsplit(":", 1)[-1].lower() != "vault-01"
            and all(cycle.HEX.fullmatch(plan[key]) for key in
                    ("receipt_sha256", "authority_sha256", "manifest_sha256", "keyfile_sha256"))
            and isinstance(plan["namespace"], str) and 1 <= len(plan["namespace"].split("/")) <= 7
            and all(cycle.IDENTIFIER.fullmatch(part) and part not in (".", "..")
                    for part in plan["namespace"].split("/"))
            and cycle.IDENTIFIER.fullmatch(plan["backup_id"]) and plan["backup_id"] not in (".", "..")
            and integer(plan["rate_mib"], 1, 16) and integer(plan["backup_time"], 1, now))
    snapshot, _ = cycle.commands(plan, Path("/offline-review"))
    require(receipt == {"plan_sha256": plan_sha, "snapshot": snapshot,
                        "receipt_sha256": plan["receipt_sha256"], "production_restore_authorized": False,
                        "state": "pbs_cycle_readback_rehearsed", "server_protection_verified": False})
    require(set(observation) == {"schema", "repository", "namespace", "backup_id", "observed_at",
                                 "attestation", "snapshots"} and observation["schema"] == OBSERVATION
            and observation["attestation"] == "owner_observed_exact_group"
            and all(observation[key] == plan[key] for key in ("repository", "namespace", "backup_id"))
            and integer(observation["observed_at"], plan["backup_time"], now)
            and now - observation["observed_at"] <= MAX_OBSERVATION_AGE
            and isinstance(observation["snapshots"], list)
            and 1 <= len(observation["snapshots"]) <= MAX_SNAPSHOTS)
    require(set(policy) == {"schema", "keep_last", "keep_daily", "keep_weekly", "min_protected_verified",
                            "max_backup_age_seconds"} and policy["schema"] == POLICY
            and all(integer(policy[key], 1, 64) for key in ("keep_last", "keep_daily", "keep_weekly"))
            and integer(policy["min_protected_verified"], 1, policy["keep_last"])
            and integer(policy["max_backup_age_seconds"], 3600, 30 * 86400))
    rows = {}
    group = "host/" + plan["backup_id"] + "/"
    for row in observation["snapshots"]:
        require(isinstance(row, dict) and set(row) == {"snapshot", "protected", "verification", "verified_at"}
                and isinstance(row["snapshot"], str) and row["snapshot"].startswith(group)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", row["snapshot"][len(group):])
                and row["snapshot"] not in rows and type(row["protected"]) is bool
                and row["verification"] in ("verified", "failed", "unknown"))
        stamp = int(cycle.datetime.datetime.strptime(row["snapshot"][len(group):], "%Y-%m-%dT%H:%M:%SZ")
                    .replace(tzinfo=cycle.datetime.UTC).timestamp())
        require(integer(stamp, 1, observation["observed_at"])
                and (integer(row["verified_at"], stamp, observation["observed_at"])
                     if row["verification"] == "verified" else row["verified_at"] is None))
        rows[row["snapshot"]] = row
    exact = rows.get(snapshot)
    protected = sum(row["protected"] and row["verification"] == "verified" for row in rows.values())
    reasons = []
    if not exact or not exact["protected"] or exact["verification"] != "verified":
        reasons.append("exact_readback_snapshot_not_attested_protected_verified")
    if protected < policy["min_protected_verified"]:
        reasons.append("protected_verified_floor_not_met")
    if now - plan["backup_time"] > policy["max_backup_age_seconds"]:
        reasons.append("readback_snapshot_too_old")
    return {"schema": SCHEMA, "state": "retention_review_held" if reasons else "owner_retention_review_ready",
            "hold_reasons": reasons, "plan_sha256": plan_sha, "cycle_receipt_sha256": receipt_sha,
            "owner_observation_sha256": observation_sha, "policy_sha256": policy_sha,
            "observed_snapshot_count": len(rows), "owner_attested_protected_verified_count": protected,
            "exact_readback_snapshot_attested_protected_verified": bool(
                exact and exact["protected"] and exact["verification"] == "verified"),
            "proposed_retention": {key: policy[key] for key in ("keep_last", "keep_daily", "keep_weekly")},
            "server_evidence_independently_verified": False, "pbs_contacted": False,
            "prune_authorized": False, "protection_change_authorized": False,
            "recurring_schedule_authorized": False, "production_restore_authorized": False}


SCHEDULE_POLICY = "quietmesh.notification.backup-schedule-policy.v1"


def schedule_proposal(plan, plan_sha, receipt, receipt_sha, observation, observation_sha,
                      policy, policy_sha, schedule, schedule_sha, now):
    """Recompute the retention gate, then describe a non-executable GitOps candidate."""
    result = review(plan, plan_sha, receipt, receipt_sha, observation, observation_sha,
                    policy, policy_sha, now)
    require(cycle.HEX.fullmatch(schedule_sha) and cycle.sha(schedule) == schedule_sha
            and set(schedule) == {"schema", "interval_seconds", "rate_mib", "minimum_free_bytes",
                                  "max_io_pressure_milli_percent"}
            and schedule["schema"] == SCHEDULE_POLICY
            and integer(schedule["interval_seconds"], 86400, 7 * 86400)
            and schedule["interval_seconds"] <= policy["max_backup_age_seconds"]
            and integer(schedule["rate_mib"], 1, plan["rate_mib"])
            and integer(schedule["minimum_free_bytes"], 2 * 1024**3, 2**50)
            and integer(schedule["max_io_pressure_milli_percent"], 1, 5000))
    return {**result, "state": "schedule_proposal_held" if result["hold_reasons"]
            else "schedule_proposal_ready", "schedule_policy_sha256": schedule_sha,
            "proposed_schedule": {key: schedule[key] for key in schedule if key != "schema"},
            "runtime_storage_admission_required": True, "independent_key_recovery_required": True,
            "fresh_checkpoint_required_each_run": True, "automatic_retry_authorized": False,
            "timer_installation_authorized": False, "recurring_schedule_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("plan", "receipt", "observation", "policy"):
        parser.add_argument(label, type=Path)
        parser.add_argument(label + "_sha256")
    parser.add_argument("--schedule-policy", type=Path)
    parser.add_argument("--schedule-policy-sha256")
    args = parser.parse_args()
    try:
        values = []
        for label in ("plan", "receipt", "observation", "policy"):
            digest = getattr(args, label + "_sha256")
            values.extend((read_pinned(getattr(args, label), digest), digest))
        require((args.schedule_policy is None) == (args.schedule_policy_sha256 is None))
        now = int(time.time())
        if args.schedule_policy is None:
            result = review(*values, now)
        else:
            schedule = read_pinned(args.schedule_policy, args.schedule_policy_sha256)
            result = schedule_proposal(*values, schedule, args.schedule_policy_sha256, now)
        print(json.dumps(result, sort_keys=True))
        if result["hold_reasons"]:
            sys.exit(1)
    except Exception:  # noqa: BLE001 - no private repository or evidence details.
        parser.exit(1, "HOLD: offline retention evidence invalid; no PBS contact or authorization\n")


if __name__ == "__main__":
    main()
