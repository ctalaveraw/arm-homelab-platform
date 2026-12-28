"""Offline review of a private independent notification checkpoint, never a restore.

No host discovery, producer polling, provider access, or activation. Historical
publication timestamps are evaluated only against an inferred capture window.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import closing
from pathlib import Path

# Explicit sibling imports also work with python -I on reviewed source.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_operational_evidence as ops
import notification_recovery_backup as backup

core = backup.core
trusted = backup.trusted
archive = backup.archive
activation = backup.activation
runtime = backup.runtime
sources = backup.sources
HEX = re.compile(r"[a-f0-9]{64}")
METADATA = {"schema", "files", "terminal_cursor", "progress_mode", "journal_records",
            "pair_restore_rehearsed", "production_restore"}
FIXED = {"pair/ledger.sqlite3", "pair/progress.sqlite3", "pair/manifest.json",
         "approvals/" + activation.ACTIVE, "terminal/stream-id", "eligible/stream-id",
         "evidence/eligible.json", "evidence/progress.json"}
# Parent receipt ledger v1 byte identity, not a second canonical receipt parser.
JOURNAL_DOMAIN = b"quietmesh.terminal-receipt.v1\0"


def require(value, code):
    if not value:
        raise ops.EvidenceHold(code)


def private_bytes(root, name, limit):
    return backup.read_private(root / name, os.geteuid(), 0o600, limit)


def canonical_json(root, name, limit):
    raw = private_bytes(root, name, limit)
    value = json.loads(raw, object_pairs_hook=trusted.unique)
    require(raw == activation.encoded(value), "noncanonical_checkpoint_json")
    return value


def journal_ids(root, names):
    ids = []
    for index, name in enumerate(sorted(names), 1):
        leaf = Path(name).name
        require(backup.RECORD.fullmatch(leaf) and int(leaf[:12]) == index,
                "journal_sequence")
        raw = private_bytes(root, name, 65536)
        record = json.loads(raw, object_pairs_hook=trusted.unique)
        canonical = json.dumps(record, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True, allow_nan=False).encode("ascii")
        rid = hashlib.sha256(JOURNAL_DOMAIN + raw).hexdigest()
        require(raw == canonical and rid == leaf[13:-5] and rid not in ids,
                "journal_byte_identity")
        # Only check dependency closure here. The parent's canonical parser and
        # independent evidence verification remain separate acceptance gates.
        dependencies = record["dependencies"]
        require(isinstance(dependencies, list) and len(dependencies) <= 64
                and all(isinstance(dep, str) and dep in ids for dep in dependencies),
                "journal_dependencies")
        ids.append(rid)
    return ids


def inspect(root, expected, rehearse=False):
    require(HEX.fullmatch(expected), "manifest_digest")
    manifest = backup.verify_bundle(root, expected, os.geteuid())
    mode = manifest.get("progress_mode")
    has_route = manifest["schema"] == backup.BACKUP_V2
    require(set(manifest) == METADATA | ({"route_authority"} if has_route else set())
            and mode in (runtime.ACTIVE, runtime.PAUSED)
            and manifest["pair_restore_rehearsed"] is True
            and manifest["production_restore"] is False, "checkpoint_metadata")
    files = set(manifest["files"])
    required = FIXED | {"approvals/" + mode}
    route = None
    if has_route:
        info = manifest["route_authority"]
        require(isinstance(info, dict) and set(info) == {"authority_sha256", "generations", "sampled_state"}
                and info["sampled_state"] in ("present", "not_initialized"), "route_metadata")
        required.add(backup.ROUTE_FILE)
        route = backup.validate_route_bytes(private_bytes(root, backup.ROUTE_FILE, 512 * 1024))
        require(info["authority_sha256"] == route["authority_sha256"]
                and type(info["generations"]) is int and info["generations"] == len(route["records"]), "route_identity")
        if info["sampled_state"] == "present":
            required.add(backup.SAMPLED_FILE)
            backup.validate_sampled_bytes(private_bytes(root, backup.SAMPLED_FILE, backup.MAX_SAMPLED_BYTES))
    journals = files - required
    require(required <= files and all(name.startswith("terminal/journal/")
            and len(Path(name).parts) == 3 for name in journals)
            and type(manifest["journal_records"]) is int
            and manifest["journal_records"] == len(journals) <= trusted.MAX_ROWS,
            "checkpoint_file_inventory")
    ids = journal_ids(root, journals)
    pair = root / "pair"
    paired = archive.verify_pair(pair)
    require(paired["progress_state"] == "present", "paired_state_missing")
    terminal = canonical_json(root, "evidence/eligible.json", trusted.MAX_BYTES)
    snapshot = canonical_json(root, "evidence/progress.json", trusted.MAX_BYTES)
    approval = canonical_json(root, "approvals/" + activation.ACTIVE, activation.MAX_APPROVAL_BYTES)
    progress = canonical_json(root, "approvals/" + mode, activation.MAX_APPROVAL_BYTES)
    for name in ("terminal/stream-id", "eligible/stream-id"):
        raw = private_bytes(root, name, 33)
        require(re.fullmatch(rb"[a-f0-9]{32}\n", raw), "stream_identity")
        if name.startswith("eligible/"):
            require(raw.decode().strip() == terminal["stream"], "eligible_stream_identity")
    # v1 bundles do not record an exact capture timestamp. Establish only
    # historical coherence, not freshness at backup creation or now.
    reference = max(core.event_time(value[field]) for value, field in (
        (terminal, "published_at"), (snapshot, "published_at"),
        (approval, "cutoff"), (progress, "cutoff")))
    runtime.validate(progress, approval, terminal, snapshot, reference, True)
    position, _, _ = trusted.verified_position(pair / "ledger.sqlite3", terminal, approval, reference)
    require(type(manifest["terminal_cursor"]) is int
            and position == manifest["terminal_cursor"] == len(terminal["rows"]), "checkpoint_cursor")
    row_ids = [item["row"].get("receipt", item["row"])["receipt_id"] for item in terminal["rows"]]
    require(all(rid in ids for rid in row_ids)
            and [rid for rid in ids if rid in row_ids] == row_ids, "journal_projection_order")
    with closing(archive.open_readonly(pair / "ledger.sqlite3")) as db:
        for index in range(approval["initial_cursor"], position):
            page, fences, _, _ = trusted.page_slice(terminal, index, index + 1, approval["cutoff"], reference)
            receipts, _, _, _ = sources.validate_page(page)
            events, _ = sources.receipts.prepare(
                {"schema": sources.receipts.SCHEMA, "receipts": receipts}, reference, approval["cutoff"])
            sources.mark_paired_events(events, fences)
            for event in events:
                row = db.execute("SELECT event FROM events WHERE id=?", (event["event_id"],)).fetchone()
                require(row is not None and core.load_event(row[0].encode()) == event, "admitted_event_binding")
    # Optional fresh restore rehearsal in disposable local scratch, never on
    # the archive filesystem. Verify copied pair bytes before any SQLite copy.
    if rehearse:
        with tempfile.TemporaryDirectory(prefix="quietmesh-checkpoint-review-") as temp:
            scratch = Path(temp) / "pair"
            scratch.mkdir(mode=0o700)
            for name in ("ledger.sqlite3", "progress.sqlite3", "manifest.json"):
                key = "pair/" + name
                raw = private_bytes(root, key, backup.MAX_FILE)
                require(hashlib.sha256(raw).hexdigest() == manifest["files"][key], "rehearsal_copy_changed")
                backup.write_item(scratch, name, raw)
            require(archive.verify_pair(scratch, rehearse=True)["restore_rehearsed"], "restore_rehearsal")
            if has_route:
                for key in required & {backup.ROUTE_FILE, backup.SAMPLED_FILE}:
                    raw = private_bytes(root, key, backup.MAX_FILE)
                    require(backup.write_item(scratch, key, raw) == manifest["files"][key], "route_copy_changed")
                backup.validate_route_bytes(private_bytes(scratch, backup.ROUTE_FILE, 512 * 1024))
                if backup.SAMPLED_FILE in required:
                    backup.validate_sampled_bytes(private_bytes(scratch, backup.SAMPLED_FILE, backup.MAX_SAMPLED_BYTES))
    # Recheck byte inventory after the logical reads and optional copy.
    require(backup.verify_bundle(root, expected, os.geteuid()) == manifest, "checkpoint_changed")
    return {"state": "offline_checkpoint_coherent", "manifest_sha256": expected,
            "terminal_cursor": position, "journal_records": len(ids),
            "paired_terminal_events": paired["paired_terminal_events"],
            "progress_mode": mode, "restore_rehearsed_here": rehearse,
            "route_authority": manifest.get("route_authority"),
            "external_route_pin_verified": False,
            "canonical_producer_schema_revalidated": False, "publication_fresh_now": False,
            "production_restore_authorized": False, "delivery_attempted": False}


def compare_generations(older, older_sha, newer, newer_sha):
    """Reconcile known state after an older backup; never authorize rollback."""
    first = inspect(older, older_sha)
    second = inspect(newer, newer_sha)
    old_mode, new_mode = first["progress_mode"], second["progress_mode"]
    for name in ("terminal/stream-id", "eligible/stream-id", "approvals/" + activation.ACTIVE):
        require(private_bytes(older, name, activation.MAX_APPROVAL_BYTES)
                == private_bytes(newer, name, activation.MAX_APPROVAL_BYTES), "generation_identity_changed")
    require(private_bytes(older, "approvals/" + old_mode, activation.MAX_APPROVAL_BYTES)
            == private_bytes(newer, "approvals/" + new_mode, activation.MAX_APPROVAL_BYTES),
            "generation_progress_approval_changed")
    old_terminal = canonical_json(older, "evidence/eligible.json", trusted.MAX_BYTES)
    new_terminal = canonical_json(newer, "evidence/eligible.json", trusted.MAX_BYTES)
    require(core.event_time(old_terminal["published_at"]) <= core.event_time(new_terminal["published_at"])
            and new_terminal["rows"][:first["terminal_cursor"]] == old_terminal["rows"],
            "generation_prefix_changed")
    old_manifest = backup.verify_bundle(older, older_sha, os.geteuid())
    new_manifest = backup.verify_bundle(newer, newer_sha, os.geteuid())
    if first["route_authority"] is not None:
        require(second["route_authority"] is not None, "generation_route_missing")
        old_route = backup.validate_route_bytes(private_bytes(older, backup.ROUTE_FILE, 512 * 1024))
        new_route = backup.validate_route_bytes(private_bytes(newer, backup.ROUTE_FILE, 512 * 1024))
        require(new_route["records"][:len(old_route["records"])] == old_route["records"], "generation_route_regressed")
        require(first["route_authority"]["sampled_state"] != "present"
                or second["route_authority"]["sampled_state"] == "present", "generation_sampled_state_missing")
    for name, sha in old_manifest["files"].items():
        if name.startswith("terminal/journal/"):
            require(new_manifest["files"].get(name) == sha, "generation_journal_changed")
    old = ops.validated_databases(older / "pair/ledger.sqlite3", older / "pair/progress.sqlite3")
    new = ops.validated_databases(newer / "pair/ledger.sqlite3", newer / "pair/progress.sqlite3")
    for field in ("fences", "retirements"):
        require(all(new[field].get(key) == value for key, value in old[field].items()),
                "generation_" + field + "_changed")
    for source, row in old["sources"].items():
        other = new["sources"].get(source)
        require(other is not None and row[:3] == other[:3] and row[3] <= other[3]
                and (row[3] != other[3] or row == other), "generation_source_regressed")
    for event_id, row in old["events"].items():
        other = new["events"].get(event_id)
        require(other is not None and row[0] == other[0]
                and (row[1] != "accepted" or row == other), "generation_settlement_changed")
    for scope, row in old["baselines"].items():
        other = new["baselines"].get(scope)
        require(other is not None and row[0] == other[0] and row[1] <= other[1]
                and (row[1] != other[1] or row == other)
                and (row[0] not in old["fences"] or row == other), "generation_progress_changed")
    accepted_gap = sum(row[1] == "accepted" and old["events"].get(key, [None, None])[1] != "accepted"
                       for key, row in new["events"].items())
    # Recheck both expected digests after the logical comparison.
    backup.verify_bundle(older, older_sha, os.geteuid())
    backup.verify_bundle(newer, newer_sha, os.geteuid())
    return {"state": "offline_generation_comparison", "older_manifest_sha256": older_sha,
            "newer_manifest_sha256": newer_sha, "terminal_cursor_before": first["terminal_cursor"],
            "terminal_cursor_after": second["terminal_cursor"], "known_new_accepted_events": accepted_gap,
            "new_events": len(new["events"].keys() - old["events"].keys()),
            "new_fences": len(new["fences"].keys() - old["fences"].keys()),
            "progress_baseline_changes": sum(old["baselines"].get(k) != v for k, v in new["baselines"].items()),
            "progress_mode_changed": old_mode != new_mode, "provider_state_after_newer_known": False,
            "route_authority_before": first["route_authority"], "route_authority_after": second["route_authority"],
            "production_restore_authorized": False, "delivery_attempted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("manifest_sha256")
    parser.add_argument("--rehearse", action="store_true")
    parser.add_argument("--later-checkpoint", type=Path)
    parser.add_argument("--later-manifest-sha256")
    args = parser.parse_args()
    try:
        require((args.later_checkpoint is None) == (args.later_manifest_sha256 is None),
                "both_later_checkpoint_arguments_required")
        if args.later_checkpoint is not None:
            require(not args.rehearse, "comparison_and_rehearsal_are_separate")
            report = compare_generations(args.checkpoint, args.manifest_sha256,
                                         args.later_checkpoint, args.later_manifest_sha256)
        else:
            report = inspect(args.checkpoint, args.manifest_sha256, args.rehearse)
        print(json.dumps(report, sort_keys=True))
    except ops.EvidenceHold as exc:
        parser.exit(1, f"HOLD: {exc}; no restoration or delivery\n")
    except Exception:  # noqa: BLE001 - no private paths, payloads or exception details.
        parser.exit(1, "HOLD: offline checkpoint unavailable or invalid; no restoration or delivery\n")


if __name__ == "__main__":
    main()
