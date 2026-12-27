"""Offline notification capability catalog, preview and cutover assessment.

Portable stdlib entry point. No production paths, credential loading, provider
selection, source polling, or real network send. The local rehearsal is
synthetic and confined to automatic disposable scratch.
"""
import argparse
import datetime as dt
import hashlib
import json
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import notification_adapters as adapters
import notification_core as core

SCHEMA = "quietmesh.notification.provider-review.v1"
MAX_STATUS_BYTES = 128 * 1024
CATALOG = {
    "gotify": {"transport": "existing_controller", "legacy_wire_compatible": True},
    "webhook": {"transport": "https_json", "legacy_wire_compatible": False},
    "ntfy": {"transport": "https_json", "legacy_wire_compatible": False},
    "local_log": {"transport": "posix_private_directory", "legacy_wire_compatible": False},
}


def require(value):
    if not value:
        raise ValueError("invalid offline notification review")


def catalog():
    return {"schema": SCHEMA, "providers": CATALOG,
            "configured_provider_observed": False, "activation_authorized": False,
            "delivery_attempted": False}


def cutover_review(status, target):
    """Conservative snapshot check; never establishes live quiescence or approval."""
    require(target in CATALOG and isinstance(status, dict))
    explicit = status["explicit_events"]
    progress = status["progress_state_inventory"]
    require(explicit["initialized"] is True and status["status_state"] == "initialized")
    for group, fields in ((explicit, ("pending", "exhausted")),
                          (progress, ("pending_scopes", "exhausted_scopes",
                                      "fenced_pending_scopes", "retired_pending_scopes"))):
        require(all(type(group[key]) is int and group[key] >= 0 for key in fields))
    require(type(status["status_pending"]) is bool and type(status["status_exhausted"]) is bool
            and type(status["status_retry_attempts"]) is int and status["status_retry_attempts"] >= 0)
    pending_format = status["status_pending_format"]
    require(pending_format in ("neutral", "legacy_payload", "legacy_message", None)
            and status["status_pending"] == (pending_format is not None))
    require(progress["exhausted_scopes"] <= progress["pending_scopes"]
            and progress["fenced_pending_scopes"] <= progress["pending_scopes"]
            and progress["retired_pending_scopes"] <= progress["pending_scopes"])
    reasons = []
    if explicit["pending"] or explicit["exhausted"]:
        reasons.append("unsettled_explicit_events")
    if status["status_pending"] or status["status_exhausted"] or status["status_retry_attempts"]:
        reasons.append("unsettled_sampled_status")
    if pending_format in ("legacy_payload", "legacy_message") and target != "gotify":
        reasons.append("legacy_gotify_payload")
    if progress["pending_scopes"] or progress["exhausted_scopes"]:
        reasons.append("unsettled_progress")
    if progress["state"] != "ready":
        reasons.append("progress_state_requires_review")
    # Bind only the allowlisted summary, avoiding sensitive details and
    # credentials possibly present in a larger operator-supplied report.
    summary = {"target": target, "explicit_pending": explicit["pending"],
               "explicit_exhausted": explicit["exhausted"], "status_pending": status["status_pending"],
               "status_pending_format": pending_format, "status_exhausted": status["status_exhausted"],
               "status_retry_attempts": status["status_retry_attempts"],
               "progress_pending": progress["pending_scopes"], "progress_exhausted": progress["exhausted_scopes"],
               "progress_fenced_pending": progress["fenced_pending_scopes"],
               "progress_retired_pending": progress["retired_pending_scopes"],
               "progress_state": progress["state"]}
    return {"schema": SCHEMA, "state": "hold" if reasons else "offline_snapshot_clear",
            "target": target, "reasons": reasons, "summary_sha256": hashlib.sha256(adapters.encode(summary)).hexdigest(),
            "live_quiescence_verified": False, "source_freshness_verified": False,
            "provider_configuration_verified": False, "activation_authorized": False,
            "delivery_attempted": False}


def fixture():
    at = "2026-01-01T00:00:00Z"
    return {"schema": core.SCHEMA, "event_id": "3c186225-d81e-4a1c-a745-2b5ed92a0312",
            "operation_id": "isolated-fixture", "correlation_id": "isolated-fixture",
            "source": "fixture.portable", "subject": "synthetic only", "service": "Fixture",
            "type": "fixture.completed", "kind": "terminal", "state": "completed",
            "verification": "reported", "severity": "info", "headline": "Synthetic completion",
            "summary": "Offline notification adapter rehearsal", "details": [],
            "action_required": False, "action": None,
            "occurred_at": at, "observed_at": at, "emitted_at": at,
            "evidence": [{"source": "fixture.portable", "reference": "synthetic only"}]}


def rehearse():
    event = fixture()
    current = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc).timestamp()
    with tempfile.TemporaryDirectory(prefix="quietmesh-portable-") as temp:
        root = Path(temp).resolve()
        log = root / "log"
        log.mkdir(mode=0o700)
        ledger = root / "ledger.sqlite3"
        require(core.enqueue(ledger, event, current, "json"))
        require(not core.enqueue(ledger, event, current, "json"))
        provider = adapters.LocalLogProvider(log)
        require(core.dispatch_one(ledger, current, provider.send) == "accepted")
        require(core.dispatch_one(ledger, current + 1, provider.send) == "empty")
        files = list(log.iterdir())
        require(len(files) == 1)
        saved = json.loads(files[0].read_bytes())
        presentation = core.render(event, "json")
        require(saved == adapters.envelope(presentation))
        # Check both external wire mappings only. No HTTP worker invoked.
        require(adapters.payload("webhook", presentation) == saved)
        require(adapters.payload("ntfy", presentation, "fixture")["priority"] == 3)
        require(core.inspect(ledger)["accepted"] == 1)
    return {"state": "isolated_portable_rehearsal_pass", "local_acceptances": 1,
            "duplicate_admission_suppressed": True, "external_mappings_checked": 2,
            "synthetic_only": True, "production_delivery_attempted": False,
            "network_delivery_attempted": False, "activation_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("catalog")
    sub.add_parser("rehearse")
    p = sub.add_parser("preview")
    p.add_argument("--profile", choices=core.PROFILES, default="concise")
    p = sub.add_parser("review-cutover")
    p.add_argument("target", choices=CATALOG)
    sub.add_parser("route-identity")
    sub.add_parser("plan-transition")
    sub.add_parser("verify-transition")
    sub.add_parser("bundle-manifest")
    sub.add_parser("verify-bundle")
    args = parser.parse_args()
    try:
        if args.action == "catalog":
            result = catalog()
        elif args.action == "rehearse":
            result = rehearse()
        elif args.action == "preview":
            result = core.render(core.load_event(sys.stdin.buffer.read(core.MAX_EVENT_BYTES + 1)), args.profile)
        elif args.action == "review-cutover":
            raw = sys.stdin.buffer.read(MAX_STATUS_BYTES + 1)
            require(0 < len(raw) <= MAX_STATUS_BYTES)
            result = cutover_review(json.loads(raw, object_pairs_hook=adapters.unique), args.target)
        elif args.action in ("bundle-manifest", "verify-bundle"):
            import notification_bundle as bundle

            root = Path(__file__).resolve().parent
            if args.action == "bundle-manifest":
                result = bundle.manifest(root)
            else:
                raw = sys.stdin.buffer.read(MAX_STATUS_BYTES + 1)
                require(0 < len(raw) <= MAX_STATUS_BYTES)
                result = bundle.verify(root, json.loads(raw, object_pairs_hook=adapters.unique))
        else:
            import notification_routing as routing

            raw = sys.stdin.buffer.read(MAX_STATUS_BYTES + 1)
            require(0 < len(raw) <= MAX_STATUS_BYTES)
            item = json.loads(raw, object_pairs_hook=adapters.unique)
            if args.action == "route-identity":
                result = routing.route_identity(item)
            else:
                require(isinstance(item, dict))
                if args.action == "plan-transition":
                    require(set(item) == {"current", "target", "status", "captured_at",
                                          "reviewed_at", "intent", "prior_config"})
                    result = routing.transition_plan(**item)
                else:
                    require(set(item) == {"plan", "current", "target", "status", "now", "prior_config"})
                    result = routing.verify_transition(**item)
        print(json.dumps(result, sort_keys=True))
        if result.get("state") == "hold":
            return 1
    except Exception:  # noqa: BLE001 - private input and paths must not reach diagnostics.
        parser.exit(1, "HOLD: offline notification input or rehearsal invalid; no network delivery\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
