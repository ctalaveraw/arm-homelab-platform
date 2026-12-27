"""Read-only controller acceptance and independent-backup review; no delivery or reboot."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notification_recovery_backup as backup

archive = backup.archive
core = backup.core
sources = backup.sources
progress = backup.progress
runtime = backup.runtime
SCHEMA = "quietmesh.notification.boot-evidence.v1"
UNITS = ("quietmesh-notify-sample", "quietmesh-notify-send", "quietmesh-eligible-source")
MAX_EVIDENCE = 4 * 1024 * 1024


class EvidenceHold(ValueError):
    """Only fixed diagnostic codes may be exposed to the operator."""


def require(condition, reason):
    if not condition:
        raise EvidenceHold(reason)


def digest(value):
    return hashlib.sha256(core.encode(value).encode("utf-8")).hexdigest()


def validated_databases(events, progress_path):
    # Caller owns the sender lock on production; archive fixtures are immutable.
    with closing(archive.open_readonly(events)) as ledger, closing(archive.open_readonly(progress_path)) as db:
        ledger.execute("BEGIN")
        db.execute("BEGIN")
        event_summary = archive.logical_projection(ledger)
        progress_summary = archive.progress_projection(db)
        archive.paired_links(ledger, db)
        all_events = {}
        receipts = []
        for event_id, raw, status, attempts, accepted_at in ledger.execute(
                "SELECT id,event,status,attempts,accepted_at FROM events ORDER BY id"):
            event = core.load_event(raw.encode())
            all_events[event_id] = [digest(event), status, attempts, accepted_at]
            fence = sources.event_fence(event)
            if fence is not None:
                receipts.append({"receipt_id": fence["receipt_id"], "event_id": event_id,
                                 "operation_id": fence["operation_id"], "attempt": fence["attempt"],
                                 "terminal_status": status, "accepted_at": accepted_at})
        source_rows = {}
        if sources.has_table(ledger):
            for row in ledger.execute("SELECT * FROM notification_sources ORDER BY source"):
                source_rows[row[0]] = list(row[1:])
        fences = {digest(key): digest(raw) for key, raw in db.execute("SELECT attempt_key,receipt FROM fences")}
        baselines = {}
        for scope, attempt, raw, accepted_at in db.execute(
                "SELECT scope,attempt_key,accepted,last_accepted_at FROM scopes WHERE accepted IS NOT NULL"):
            item = progress.decode(raw)
            baselines[digest(scope)] = [digest(attempt), item["sequence"], digest(item), accepted_at]
        retirements = {digest(key): digest(raw) for key, raw in db.execute("SELECT scope,receipt FROM retirements")}
        return {"events": all_events, "sources": source_rows, "fences": fences, "baselines": baselines,
                "retirements": retirements, "event_summary": event_summary, "progress_summary": progress_summary,
                "receipts": receipts}


def unit_health():
    result = {}
    for name in UNITS:
        for suffix, fields, expected in (
            ("timer", ("LoadState", "ActiveState", "UnitFileState"), ("loaded", "active", "enabled")),
            ("service", ("LoadState", "Result", "ExecMainStatus"), ("loaded", "success", "0")),
        ):
            unit = name + "." + suffix
            extra = ("ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic") if suffix == "service" else ()
            raw = backup.command(["/usr/bin/systemctl", "show", unit, *("--property=" + f for f in fields + extra)])
            values = dict(line.split("=", 1) for line in raw.splitlines())
            require(tuple(values.get(f) for f in fields) == expected, "unit_not_ready")
            result[unit] = {field: values[field] for field in fields}
            if extra:
                require(0 < int(values[extra[0]]) <= int(values[extra[1]]), "unit_not_run_this_boot")
                result[unit]["ran_this_boot"] = True
    return result


def expected_units():
    result = {}
    for name in UNITS:
        result[name + ".timer"] = {"LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled"}
        result[name + ".service"] = {"LoadState": "loaded", "Result": "success", "ExecMainStatus": "0",
                                     "ran_this_boot": True}
    return result


def current_checkpoint(module):
    module.require_state_mount()
    state_uuid = backup.mount_uuid(Path("/srv/storage/state"))
    units = unit_health()
    with module.sender_lock(module.STATE):
        observed = []

        def get_pair(current):
            terminal, snapshot = module.eligible_progress_pair(current)
            observed.append(terminal)
            return terminal, snapshot

        instant = module.now()
        approval, cursor, items = runtime.checked_items(backup.APPROVAL, module.EVENTS, module.PROGRESS_STATE,
                                                        get_pair, instant)
        data = validated_databases(module.EVENTS, module.PROGRESS_STATE)
        # Current fresh producer snapshot was authenticated by checked_items.
        terminal = observed[0]
        require(cursor == len(terminal["rows"]), "source_not_caught_up")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        require(re.fullmatch(r"[0-9a-f-]{36}", boot), "boot_identity")
        return {"schema": SCHEMA, "host": os.uname().nodename.split(".")[0], "boot_id": boot,
                "captured_at": instant, "state_mount_uuid": state_uuid, "units": units,
                "authorization_sha256": digest(approval),
                "source": terminal["source"], "stream": terminal["stream"], "terminal_cursor": cursor,
                "row_digests": [digest(row) for row in terminal["rows"]],
                "fresh_eligible_scopes": len(items), "data": data, "delivery_attempted": False}


def compare(before, after):
    require(before["schema"] == after["schema"] == SCHEMA, "schema")
    require(before["host"] == after["host"] == "home-phy-srv-deb-gitops-controller-01", "host")
    require(before["boot_id"] != after["boot_id"] and before["captured_at"] < after["captured_at"], "no_new_boot")
    for value in (before, after):
        require(value["data"]["sources"][value["source"]][0] == value["stream"]
                and value["data"]["sources"][value["source"]][3] == value["terminal_cursor"], "cursor_binding")
    require(before["state_mount_uuid"] == after["state_mount_uuid"], "state_mount_changed")
    require(before["authorization_sha256"] == after["authorization_sha256"], "authorization_changed")
    require((before["source"], before["stream"]) == (after["source"], after["stream"]), "source_identity_changed")
    require(len(before["row_digests"]) == before["terminal_cursor"]
            and len(after["row_digests"]) == after["terminal_cursor"]
            and after["row_digests"][:before["terminal_cursor"]] == before["row_digests"], "terminal_prefix_changed")
    old, new = before["data"], after["data"]
    for key in ("fences", "retirements"):
        require(all(new[key].get(k) == v for k, v in old[key].items()), key + "_changed")
    for source, row in old["sources"].items():
        other = new["sources"].get(source)
        require(other is not None and row[:3] == other[:3] and row[3] <= other[3], "source_cursor_regressed")
        require(row[3] != other[3] or row == other, "source_page_changed")
    for event_id, row in old["events"].items():
        other = new["events"].get(event_id)
        require(other is not None and row[0] == other[0], "event_lost_or_changed")
        if row[1] == "accepted":
            require(other == row, "accepted_settlement_changed")
    for scope, row in old["baselines"].items():
        other = new["baselines"].get(scope)
        require(other is not None and row[0] == other[0] and row[1] <= other[1], "progress_baseline_regressed")
        if row[0] in old["fences"] or row[1] == other[1]:
            require(row == other, "accepted_progress_changed")
    require(before["units"] == after["units"] == expected_units(), "unit_readiness_changed")
    return {"state": "boot_continuity_verified", "boot_changed": True,
            "accepted_events_preserved": sum(row[1] == "accepted" for row in old["events"].values()),
            "new_events": len(new["events"].keys() - old["events"].keys()),
            "terminal_cursor_before": before["terminal_cursor"], "terminal_cursor_after": after["terminal_cursor"],
            "fences_preserved": len(old["fences"]), "progress_baselines_preserved": len(old["baselines"]),
            "phone_receipt_requires_owner": True, "delivery_attempted": False,
            "exactly_once_proven": False}


def target_review(mount, uuid):
    destination = backup.target_root(mount, uuid, create=False)
    entries = list(destination.iterdir()) if destination.exists() else []
    require(len(entries) < backup.MAX_BUNDLES and all(
        re.fullmatch(r"checkpoint-[a-f0-9]{64}", p.name) and p.is_dir() and not p.is_symlink() for p in entries),
        "target_capacity_or_entries")
    return {"state": "target_review_pass", "mount_uuid": uuid, "free_bytes": shutil.disk_usage(mount).free,
            "existing_bundles": len(entries), "capacity": backup.MAX_BUNDLES,
            "visible_block_ancestry_disjoint": True, "physical_failure_domain_proven": False,
            "target_created": False, "production_restore": False}


def verify_checkpoint(mount, uuid, expected):
    require(re.fullmatch(r"[0-9a-f]{64}", expected), "manifest_digest")
    destination = backup.target_root(mount, uuid, create=False)
    path = destination / ("checkpoint-" + expected)
    manifest = backup.verify_bundle(path, expected)
    result = archive.verify_pair(path / "pair", rehearse=False)
    require(manifest["pair_restore_rehearsed"] is True and result["progress_state"] == "present", "pair_not_verified")
    return {"state": "independent_checkpoint_verified", "manifest_sha256": expected,
            "verified_files": len(manifest["files"]), "terminal_cursor": manifest["terminal_cursor"],
            "paired_terminal_events": result["paired_terminal_events"], "production_restore": False}


def read_checkpoint(path):
    raw = backup.read_private(path, os.geteuid(), 0o600, MAX_EVIDENCE)
    return json.loads(raw, object_pairs_hook=backup.trusted.unique)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("list-receipts")
    sub.add_parser("boot-checkpoint")
    sub.add_parser("layout-review")
    p = sub.add_parser("boot-verify")
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    for name in ("target-review", "verify-checkpoint"):
        p = sub.add_parser(name)
        p.add_argument("mount", type=Path)
        p.add_argument("uuid")
        if name == "verify-checkpoint":
            p.add_argument("manifest_sha256")
    args = parser.parse_args()
    try:
        if args.mode == "boot-verify":
            report = compare(read_checkpoint(args.before), read_checkpoint(args.after))
        elif args.mode == "layout-review":
            require(os.geteuid() == 0, "root_required")
            backup.notify_module().require_state_mount()
            report = backup.storage_layout.classify_paths((
                ("os_bootstrap", Path("/")), ("live_sender_state", backup.BASE),
                ("owner_approval", backup.APPROVAL), ("terminal_journal", backup.TERMINAL),
                ("eligible_producer", backup.ELIGIBLE), ("installed_library", backup.LIB),
                ("installed_program", backup.PROGRAM)))
        elif args.mode in ("target-review", "verify-checkpoint"):
            require(os.geteuid() == 0, "root_required")
            backup.notify_module().require_state_mount()
            report = (target_review(args.mount, args.uuid) if args.mode == "target-review" else
                      verify_checkpoint(args.mount, args.uuid, args.manifest_sha256))
        else:
            module = backup.notify_module()
            if args.mode == "boot-checkpoint":
                report = current_checkpoint(module)
            else:
                module.require_state_mount()
                with module.sender_lock(module.STATE):
                    data = validated_databases(module.EVENTS, module.PROGRESS_STATE)
                report = {"receipts": data["receipts"], "delivery_attempted": False}
        print(json.dumps(report, sort_keys=True))
    except EvidenceHold as exc:
        parser.exit(1, f"HOLD: {exc}; no delivery or restoration\n")
    except Exception:  # noqa: BLE001 - no paths, payloads, or provider secrets.
        parser.exit(1, "HOLD: notification operational evidence unavailable; no delivery or restoration\n")


if __name__ == "__main__":
    main()
