"""Exact merged journal projection fixtures; no MCP, state or provider access."""

import asyncio
import copy
import unittest

from test_quietmesh_notify import notify

audit = notify.journal_audit
STAMP = "2026-12-26T00:00:00Z"


def row(cursor, origin="native"):
    return {
        "cursor": cursor, "receipt_id": f"{cursor:064x}", "producer": "fixture",
        "operation": "COMPARE02", "run_id": f"fixture-{cursor}", "work_id": None,
        "attempt": 1, "origin": origin, "event_at": None if origin == "historical" else STAMP,
        "observed_at": STAMP, "outcome": "uncertain", "verification": "unknown",
        "credential_cleanup": "pass", "scratch_cleanup": "unknown", "evidence_count": 1,
        "dependency_count": 0, **dict.fromkeys(audit.FLAGS, False),
    }


def page(total, after=0, stream="a" * 32):
    end = min(after + 10, total)
    return {
        "ok": True, "canonical_ledger": "connected_snapshot", "schema": audit.SCHEMA,
        "stream": stream, "published_at": STAMP, "age_seconds": 200,
        "after_cursor": after, "last_cursor": end, "total": total, "truncated": end < total,
        "rows": [row(i) for i in range(after + 1, end + 1)], "live": False,
        **dict.fromkeys(audit.FLAGS, False),
    }


class JournalAuditTests(unittest.TestCase):
    def test_empty_connected_distinct_from_unavailable(self):
        result = audit.JournalAudit()
        result.accept(page(0))
        self.assertEqual(result.report()["rows_audited"], 0)
        self.assertEqual(result.report()["pages_audited"], 1)
        with self.assertRaises(audit.AuditHold):
            audit.JournalAudit().accept({"ok": False, "canonical_ledger": "not_connected_or_invalid"})
        with self.assertRaises(audit.AuditHold):
            result.accept(page(0))

    def test_bounded_full_pagination_and_redacted_summary(self):
        calls = []

        async def fetch(after):
            calls.append(after)
            return page(512, after)

        report = asyncio.run(audit.audit_pages(fetch))
        self.assertEqual(calls, list(range(0, 512, 10)))
        self.assertEqual(report["pages_audited"], 52)
        self.assertEqual(report["rows_audited"], 512)
        self.assertEqual(report["unknown_checks"]["verification"], 512)
        self.assertEqual(report["reported_outcomes"]["uncertain"], 512)
        self.assertFalse(report["production_cursor_advanced"])
        self.assertFalse(report["delivery_eligible"])
        self.assertEqual(report["events_enqueued"], 0)
        self.assertNotIn("fixture-1", str(report))
        self.assertEqual(len(report["projection_sha256"]), 64)

    def test_no_partial_success_on_changed_publication(self):
        for key, value in (("stream", "b" * 32), ("published_at", "2026-12-26T00:01:00Z"),
                           ("total", 12)):
            with self.subTest(key=key):
                state = audit.JournalAudit()
                state.accept(page(11))
                second = page(12 if key == "total" else 11, 10)
                second[key] = value
                with self.assertRaises(audit.AuditHold):
                    state.accept(second)
                self.assertEqual(state.after, 10)
                with self.assertRaises(audit.AuditHold):
                    state.report()

    def test_gap_overlap_and_inconsistent_count_rejected(self):
        for key, value in (("after_cursor", 1), ("last_cursor", 9), ("truncated", False),
                           ("total", 513), ("rows", [])):
            with self.subTest(key=key):
                candidate = page(11)
                candidate[key] = value
                with self.assertRaises(audit.AuditHold):
                    audit.JournalAudit().accept(candidate)
        candidate = page(2)
        candidate["rows"][1]["cursor"] = 1
        with self.assertRaises(audit.AuditHold):
            audit.JournalAudit().accept(candidate)

    def test_replayed_id_or_logical_identity_across_pages_holds(self):
        for duplicate in ("receipt_id", "run_id"):
            with self.subTest(duplicate=duplicate):
                state = audit.JournalAudit()
                first = page(11)
                state.accept(first)
                last = page(11, 10)
                last["rows"][0][duplicate] = first["rows"][0][duplicate]
                with self.assertRaises(audit.AuditHold):
                    state.accept(last)
                self.assertEqual(state.after, 10)

    def test_no_eligibility_or_authority_in_current_contract(self):
        for flag in (*audit.FLAGS, "live"):
            with self.subTest(flag=flag), self.assertRaises(audit.AuditHold):
                audit.JournalAudit().accept(dict(page(0), **{flag: True}))
        for flag in audit.FLAGS:
            for value in (True, 0, None):
                candidate = page(1)
                candidate["rows"][0][flag] = value
                with self.subTest(flag=flag, value=value), self.assertRaises(audit.AuditHold):
                    audit.JournalAudit().accept(candidate)

    def test_invalid_row_and_evidence_chronology_hold(self):
        for key, value in (("receipt_id", "invalid"), ("work_id", "invalid"),
                           ("event_at", None), ("observed_at", "2026-12-27T00:00:00Z"),
                           ("verification", "verified"), ("evidence_count", 0),
                           ("dependency_count", 1), ("attempt", True)):
            candidate = page(1)
            candidate["rows"][0][key] = value
            with self.subTest(key=key), self.assertRaises(audit.AuditHold):
                audit.JournalAudit().accept(candidate)

    def test_historical_and_synthetic_are_counted_never_admitted(self):
        candidate = page(3)
        candidate["rows"] = [row(1, "historical"), row(2, "synthetic"), row(3)]
        candidate["rows"][0]["outcome"] = "accepted"
        state = audit.JournalAudit()
        state.accept(candidate)
        reported = state.report()
        self.assertEqual(reported["origins"], dict.fromkeys(audit.ORIGINS, 1))
        self.assertEqual(reported["reported_outcomes"]["accepted"], 1)
        self.assertFalse(reported["delivery_eligible"])
        self.assertEqual(reported["events_enqueued"], 0)

    def test_projection_fingerprint_independent_of_publication_time(self):
        original = page(1)
        first = audit.JournalAudit()
        first.accept(original)
        newer = copy.deepcopy(original)
        newer["published_at"] = "2026-12-26T00:01:00Z"
        newer["age_seconds"] = 0
        second = audit.JournalAudit()
        second.accept(newer)
        self.assertEqual(first.report()["projection_sha256"], second.report()["projection_sha256"])
        newer["rows"][0]["scratch_cleanup"] = "pass"
        third = audit.JournalAudit()
        third.accept(newer)
        self.assertNotEqual(first.report()["projection_sha256"], third.report()["projection_sha256"])

    def test_fetch_aborts_on_first_invalid_page(self):
        calls = []

        async def fetch(after):
            calls.append(after)
            return page(21, after) if after == 0 else {"ok": False}

        with self.assertRaises(audit.AuditHold):
            asyncio.run(audit.audit_pages(fetch))
        self.assertEqual(calls, [0, 10])


if __name__ == "__main__":
    unittest.main()
