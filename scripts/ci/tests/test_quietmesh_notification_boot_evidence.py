"""No production state, provider or service access."""

import copy
import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "quietmesh/notification_boot_evidence.py"
SPEC = importlib.util.spec_from_file_location("notification_boot_evidence", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def fixture():
    return {
        "hostname": "fixture",
        "boot_id": "11111111-1111-1111-1111-111111111111",
        "state_mount_uuid": "22222222-2222-2222-2222-222222222222",
        "units": {
            unit: {"enabled": "enabled", "active": "active"} for unit in MODULE.UNITS
        },
        "status": {
            "trusted_source_activation": {
                "state": "active",
                "activation_authorized": True,
                "cursor": 5,
            },
            "progress_dispatch_readiness": {
                "state": "active",
                "activation_authorized": True,
                "producer_contract_eligible": True,
                "live_dispatch_enabled": True,
                "terminal_cursor": 5,
            },
            "sample_age_seconds": 20,
            "source_cursors": {
                "state": "activated",
                "cursors": [{"source": "quietmesh.recovery-terminal", "current": 5}],
            },
            "explicit_events": {"accepted": 4, "pending": 0, "exhausted": 0},
        },
        "source_review": {
            "state": "authenticated_contract_review",
            "source": "quietmesh.recovery-terminal",
            "producer_contract_eligible": True,
            "terminal_cursor": 5,
            "publication_age_seconds": 30,
            "stream": "d" * 32,
            "terminal_prefix_sha256": "e" * 64,
        },
        "receipt_audit": {
            "receipt_id": "a" * 64,
            "event_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            "terminal_status": "accepted",
            "terminal_provider_accepted": True,
            "exact_terminal_fence": True,
            "progress_replay_eligible": False,
            "delivery_attempted": False,
            "accepted_progress_baselines": 1,
        },
    }


class BootEvidenceTests(unittest.TestCase):
    def test_exact_and_holds(self):
        before = fixture()
        after = copy.deepcopy(before)
        after["boot_id"] = "33333333-3333-3333-3333-333333333333"
        phone = {
            "schema": "quietmesh.notification.acceptance-evidence.v1",
            "state": "evidence_complete_for_owner_review",
            "phone": "operator_attested",
            "native_progress_observed": True,
            "terminal_fence": "exact",
            "settlement_unchanged": True,
            "terminal_receipt_id": "a" * 64,
            "terminal_event_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        }
        result = MODULE.reconcile(before, after, phone)
        self.assertEqual(result["state"], "consistent_for_owner_review")
        self.assertFalse(result["physical_boot_proven"])
        self.assertFalse(result["delivery_attempted"])
        with self.assertRaises(ValueError):
            MODULE.reconcile(before, before, phone)
        for path, value in (
            (("state_mount_uuid",), "44444444-4444-4444-4444-444444444444"),
            (("status", "sample_age_seconds"), 301),
            (("source_review", "stream"), "a" * 32),
            (("source_review", "terminal_prefix_sha256"), "a" * 64),
            (("status", "explicit_events", "accepted"), 5),
            (("receipt_audit", "exact_terminal_fence"), False),
            (("receipt_audit", "progress_replay_eligible"), True),
            (("units", "quietmesh-mcp.service", "active"), "inactive"),
        ):
            changed = copy.deepcopy(after)
            node = changed
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                MODULE.reconcile(before, changed, phone)
        phone["phone"] = "not_witnessed"
        with self.assertRaises(ValueError):
            MODULE.reconcile(before, after, phone)
