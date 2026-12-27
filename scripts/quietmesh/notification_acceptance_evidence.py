"""Offline acceptance evidence from private paired archive copies.

No live DB, provider, network, service, source admission or storage operation.
A caller must preserve and authenticate source artifacts independently.
"""
import argparse
import hashlib
import json
import re
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import notification_archive as archive
import notification_core as core
import notification_progress_state as progress_state
import notification_receipts as receipts
import notification_source as sources
import notification_trusted_source as trusted

SCHEMA = "quietmesh.notification.acceptance-evidence.v1"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(value):
    return hashlib.sha256(core.encode(value).encode("utf-8")).hexdigest()


def private_json(path, limit):
    archive.private_path(path)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "input_size")
    return json.loads(raw, object_pairs_hook=trusted.unique)


def check_pair(path):
    require(path.is_absolute() and path.resolve() == path
            and re.fullmatch(r"pair-[a-z0-9_]{8}", path.name), "private_pair_path")
    return archive.verify_pair(path, rehearse=False)


def publication_receipt(publication, receipt_id):
    # Validate historical content at publication time, not freshness now.
    current = core.event_time(publication["published_at"])
    trusted.validate_snapshot(publication, current)
    matches = [item for item in publication["rows"]
               if item["fence"] is not None and item["fence"]["receipt_id"] == receipt_id]
    require(len(matches) == 1, "exact_terminal_receipt_missing")
    item = matches[0]
    row, fence = item["row"], item["fence"]
    require(row["origin"] == "native" and row["delivery_eligible"] is True, "not_eligible_native")
    event = receipts.project(row["receipt"])
    sources.mark_paired_events([event], [fence])
    require(sources.event_fence(event) == fence, "event_fence_mismatch")
    return row["cursor"], event, fence


def pair_details(path, publication, event, fence):
    before = check_pair(path)
    require(before["progress_state"] == "present", "progress_missing")
    with closing(archive.open_readonly(path / "ledger.sqlite3")) as ledger, closing(
        archive.open_readonly(path / "progress.sqlite3")
    ) as progress:
        ledger.execute("BEGIN")
        progress.execute("BEGIN")
        source = sources.source_row(ledger, publication["source"])
        stream, initial, cutoff, cursor, last_after, last_digest = source
        require(stream == publication["stream"] and cursor <= len(publication["rows"]),
                "stream_or_publication_mismatch")
        if last_after is not None:
            _, _, _, expected = trusted.page_slice(
                publication, last_after, cursor, cutoff, core.event_time(publication["published_at"])
            )
            require(last_digest == expected, "source_prefix_page_mismatch")
        else:
            require(cursor == initial and last_digest is None, "initial_cursor_invalid")
        stored = ledger.execute(
            "SELECT event,status,attempts,accepted_at FROM events WHERE id=?", (event["event_id"],)
        ).fetchone()
        attempt = progress_state.key(fence, progress_state.ATTEMPT_KEYS)
        terminal = progress.execute("SELECT receipt FROM fences WHERE attempt_key=?", (attempt,)).fetchone()
        observations = []
        for scope, raw_attempt, _, _, _, _ in progress.execute(
            "SELECT * FROM scopes WHERE attempt_key=? ORDER BY scope", (attempt,)
        ):
            _, _, accepted, accepted_at = progress_state.row_for(progress, scope, raw_attempt)
            if accepted is not None:
                observations.append({
                    "scope_sha256": digest(json.loads(scope)),
                    "observation_sha256": digest(accepted),
                    "sequence": accepted["sequence"],
                    "accepted_at": accepted_at,
                    "observed_at": accepted["observed_at"],
                    "phase": accepted["phase_label"],
                    "completed": accepted["completed"],
                    "total": accepted["total"],
                    "unit": accepted["unit"],
                })
        if stored is not None:
            require(stored[0] == core.encode(event), "event_content_mismatch")
        if terminal is not None:
            require(terminal == (core.encode(fence),), "terminal_fence_mismatch")
    require(check_pair(path) == before, "archive_changed")
    return {
        "manifest_sha256": digest(before), "stream": stream, "initial": initial, "cutoff": cutoff,
        "cursor": cursor, "event": stored[1:] if stored else None,
        "fenced": terminal is not None, "observations": observations,
    }


def reconcile(baseline, terminal, replay, publication, receipt_id, witness=None):
    """Compare three already-created private pair archives; never create a test event."""
    require(len({baseline, terminal, replay}) == 3, "three_distinct_checkpoint_paths_required")
    position, event, fence = publication_receipt(publication, receipt_id)
    old, final, again = [pair_details(p, publication, event, fence) for p in (baseline, terminal, replay)]
    require(all((p["stream"], p["initial"], p["cutoff"])
                == (old["stream"], old["initial"], old["cutoff"]) for p in (final, again)),
            "activation_changed")
    require(old["cursor"] < position <= final["cursor"] <= again["cursor"], "not_prospective_or_cursor_regressed")
    require(core.event_time(fence["occurred_at"]) >= core.event_time(old["cutoff"]), "before_cutoff")
    require(old["event"] is None and not old["fenced"], "receipt_already_present")
    require(final["fenced"] and again["fenced"], "missing_fence")
    require(final["event"] is not None and final["event"][0] == "accepted", "terminal_provider_not_accepted")
    require(again["event"] == final["event"], "terminal_settlement_changed")
    occurred = core.event_time(fence["occurred_at"])
    require(final["event"][2] >= occurred, "terminal_acceptance_before_event")
    require(final["observations"] == again["observations"], "post_fence_progress_baseline_changed")
    require(all(p["accepted_at"] <= occurred and core.event_time(p["observed_at"]) <= occurred
                for p in final["observations"]), "progress_after_terminal")
    observed = final["observations"]
    phone = "not_witnessed"
    if witness is not None:
        require(isinstance(witness, dict) and set(witness) == {
            "schema", "event_id", "progress_observation_sha256", "terminal_seen_count",
            "progress_seen", "witnessed_at",
        } and witness["schema"] == "quietmesh.notification.phone-witness.v1"
                and witness["event_id"] == event["event_id"]
                and type(witness["terminal_seen_count"]) is int and witness["terminal_seen_count"] == 1
                and witness["progress_seen"] is True
                and witness["progress_observation_sha256"] in {p["observation_sha256"] for p in observed}
                and core.event_time(witness["witnessed_at"]) >= final["event"][2],
                "phone_witness_not_bound")
        phone = "operator_attested"
    return {
        "schema": SCHEMA, "terminal_receipt_id": receipt_id, "terminal_event_id": event["event_id"],
        "operation_id": event["operation_id"], "correlation_id": event["correlation_id"],
        "attempt": fence["attempt"], "terminal_occurred_at": fence["occurred_at"],
        "terminal_provider_accepted_at": final["event"][2],
        "terminal_attempts": final["event"][1], "terminal_fence": "exact",
        "source_cursor_before": old["cursor"], "source_cursor_terminal": final["cursor"],
        "source_cursor_recheck": again["cursor"], "settlement_unchanged": True,
        "progress_provider_acceptances": observed, "phone": phone,
        "native_progress_observed": bool(observed),
        "state": "evidence_complete_for_owner_review" if observed and phone == "operator_attested"
        else "awaiting_progress_or_phone_witness",
        "archive_manifest_sha256": [p["manifest_sha256"] for p in (old, final, again)],
        "source_authentication": "caller_custody_required",
        "replay_execution_proven": False, "remote_exactly_once_proven": False,
        "boot_proven": False, "production_restore": False, "delivery_attempted": False,
        "execution_authorized": False, "release_authorized": False,
    }


def verify_copy(path, expected_manifest, source_host, expected_host):
    """Verify exact archive bytes on an explicitly identified review host."""
    require(re.fullmatch(r"[a-f0-9]{64}", expected_manifest), "manifest_digest_invalid")
    actual = socket.gethostname()
    require(actual == expected_host and actual != source_host and bool(source_host), "host_identity_mismatch")
    verified = check_pair(path)
    require(archive.file_digest(path / "manifest.json") == expected_manifest, "manifest_digest_mismatch")
    require(check_pair(path) == verified, "archive_changed")
    return {
        "schema": SCHEMA, "state": "copy_content_verified",
        "manifest_file_sha256": expected_manifest, "local_host": actual,
        "source_host_reported": source_host, "ledger": verified["ledger"],
        "progress": verified["progress"], "paired_terminal_events": verified["paired_terminal_events"],
        "physical_failure_domain_proven": False, "source_authentication": "caller_custody_required",
        "protected_backup_policy_proven": False, "production_restore": False, "delivery_attempted": False,
        "execution_authorized": False, "release_authorized": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--terminal", type=Path)
    parser.add_argument("--recheck", type=Path)
    parser.add_argument("--publication", type=Path)
    parser.add_argument("--receipt-id")
    parser.add_argument("--witness", type=Path)
    parser.add_argument("--verify-copy", type=Path)
    parser.add_argument("--expected-manifest-sha256")
    parser.add_argument("--source-host")
    parser.add_argument("--expected-local-host")
    args = parser.parse_args()
    try:
        proof_args = (args.baseline, args.terminal, args.recheck, args.publication, args.receipt_id)
        copy_args = (args.expected_manifest_sha256, args.source_host, args.expected_local_host)
        if args.verify_copy is not None:
            require(all(copy_args) and not any(proof_args) and args.witness is None, "copy_arguments")
            result = verify_copy(args.verify_copy, *copy_args)
        else:
            require(all(proof_args) and not any(copy_args), "proof_arguments")
            result = reconcile(
                args.baseline, args.terminal, args.recheck,
                private_json(args.publication, trusted.MAX_BYTES), args.receipt_id,
                private_json(args.witness, 4096) if args.witness else None,
            )
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, OverflowError, RecursionError):
        # Untrusted source content and filesystem paths must not enter logs.
        print(core.encode({"schema": SCHEMA, "state": "hold", "error": "invalid_or_incomplete_evidence",
                           "delivery_attempted": False, "execution_authorized": False,
                           "release_authorized": False}))
        return 1
    print(core.encode(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
