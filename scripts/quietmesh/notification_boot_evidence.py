"""Offline review of caller-custodied pre/post boot and exact receipt evidence."""

import argparse
import hashlib
import json
import re
from pathlib import Path

SCHEMA = "quietmesh.notification.boot-evidence.v1"
CAP = 131072
UNITS = {
    "quietmesh-mcp.service",
    "quietmesh-eligible-source.timer",
    "quietmesh-notify-sample.timer",
    "quietmesh-notify-send.timer",
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_key")
        result[key] = value
    return result


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def load(path):
    with path.open("rb") as stream:
        raw = stream.read(CAP + 1)
    require(0 < len(raw) <= CAP, "input_size")
    return json.loads(raw, object_pairs_hook=unique)


def inspect(sample):
    require(
        set(sample)
        == {
            "hostname",
            "boot_id",
            "state_mount_uuid",
            "units",
            "status",
            "receipt_audit",
            "source_review",
        },
        "snapshot_shape",
    )
    require(
        isinstance(sample["hostname"], str) and bool(sample["hostname"]), "hostname"
    )
    for key in ("boot_id", "state_mount_uuid"):
        require(
            isinstance(sample[key], str)
            and re.fullmatch(r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", sample[key]),
            "identity",
        )
    units = sample["units"]
    require(
        set(units) == UNITS
        and all(
            value == {"enabled": "enabled", "active": "active"}
            for value in units.values()
        ),
        "unit_health",
    )
    status = sample["status"]
    require(
        status["trusted_source_activation"]["state"] == "active"
        and status["trusted_source_activation"]["activation_authorized"] is True,
        "terminal_activation",
    )
    progress = status["progress_dispatch_readiness"]
    require(
        progress["state"] == "active"
        and progress["activation_authorized"] is True
        and progress["producer_contract_eligible"] is True
        and progress["live_dispatch_enabled"] is True,
        "progress_activation",
    )
    require(
        type(status["sample_age_seconds"]) is int
        and 0 <= status["sample_age_seconds"] <= 300,
        "sample_stale",
    )
    cursors = status["source_cursors"]["cursors"]
    require(
        status["source_cursors"]["state"] == "activated"
        and len(cursors) == 1
        and cursors[0]["source"] == "quietmesh.recovery-terminal",
        "source_cursor",
    )
    cursor = cursors[0]["current"]
    require(
        type(cursor) is int
        and cursor >= 1
        and cursor == status["trusted_source_activation"]["cursor"]
        and cursor == progress["terminal_cursor"],
        "cursor_mismatch",
    )
    events = status["explicit_events"]
    require(
        all(
            type(events[key]) is int and events[key] >= 0
            for key in ("accepted", "pending", "exhausted")
        ),
        "event_counts",
    )
    require(events["pending"] == events["exhausted"] == 0, "unsettled_events")
    receipt = sample["receipt_audit"]
    require(
        receipt["terminal_provider_accepted"] is True
        and receipt["terminal_status"] == "accepted"
        and receipt["exact_terminal_fence"] is True
        and receipt["progress_replay_eligible"] is False
        and receipt["delivery_attempted"] is False
        and type(receipt["accepted_progress_baselines"]) is int
        and receipt["accepted_progress_baselines"] > 0,
        "receipt_not_settled",
    )
    require(
        isinstance(receipt["receipt_id"], str)
        and re.fullmatch(r"[a-f0-9]{64}", receipt["receipt_id"])
        and isinstance(receipt["event_id"], str)
        and re.fullmatch(
            r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", receipt["event_id"]
        ),
        "receipt_identity",
    )
    source = sample["source_review"]
    require(
        source["state"] == "authenticated_contract_review"
        and source["source"] == "quietmesh.recovery-terminal"
        and source["producer_contract_eligible"] is True
        and source["terminal_cursor"] == cursor
        and type(source["publication_age_seconds"]) is int
        and 0 <= source["publication_age_seconds"] <= 300
        and re.fullmatch(r"[a-f0-9]{32}", source["stream"])
        and re.fullmatch(r"[a-f0-9]{64}", source["terminal_prefix_sha256"]),
        "source_review_invalid",
    )
    return (
        cursor,
        events["accepted"],
        digest(receipt),
        source["stream"],
        source["terminal_prefix_sha256"],
    )


def reconcile(before, after, phone_evidence):
    old, new = inspect(before), inspect(after)
    require(
        before["hostname"] == after["hostname"]
        and before["state_mount_uuid"] == after["state_mount_uuid"],
        "host_or_state_mount_changed",
    )
    require(before["boot_id"] != after["boot_id"], "boot_not_changed")
    require(old == new, "receipt_or_cursor_changed_reconcile_new_events")
    require(
        phone_evidence["schema"] == "quietmesh.notification.acceptance-evidence.v1"
        and phone_evidence["state"] == "evidence_complete_for_owner_review"
        and phone_evidence["phone"] == "operator_attested"
        and phone_evidence["native_progress_observed"] is True
        and phone_evidence["terminal_fence"] == "exact"
        and phone_evidence["settlement_unchanged"] is True
        and phone_evidence["terminal_receipt_id"]
        == before["receipt_audit"]["receipt_id"]
        and phone_evidence["terminal_event_id"] == before["receipt_audit"]["event_id"],
        "phone_or_fence_not_bound",
    )
    return {
        "schema": SCHEMA,
        "state": "consistent_for_owner_review",
        "before_sha256": digest(before),
        "after_sha256": digest(after),
        "phone_evidence_sha256": digest(phone_evidence),
        "receipt_id": before["receipt_audit"]["receipt_id"],
        "boot_id_changed": True,
        "same_state_mount_uuid": True,
        "cursor": old[0],
        "accepted_events": old[1],
        "receipt_unchanged": True,
        "source_authentication": "caller_custody_required",
        "physical_boot_proven": False,
        "remote_exactly_once_proven": False,
        "delivery_attempted": False,
        "execution_authorized": False,
        "release_authorized": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "phone-evidence"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                reconcile(
                    load(args.before), load(args.after), load(args.phone_evidence)
                ),
                sort_keys=True,
            )
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        parser.exit(
            1,
            "HOLD: invalid or changed boot evidence; retain current production state\n",
        )


if __name__ == "__main__":
    main()
