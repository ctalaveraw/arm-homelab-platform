"""Full checkpoint semantic review with isolated synthetic evidence."""
# ruff: noqa: I001
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from test_quietmesh_notification_receipts import stamp
from test_quietmesh_notify import NOW, notify, raw as sample_raw

import notification_checkpoint_review as review
import notification_recovery_backup as backup


class CheckpointReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        events, progress = self.root / "events", self.root / "progress"
        self.events, self.progress = events, progress
        terminal = {"schema": backup.trusted.SCHEMA, "source": "fixture.source",
                    "stream": "a" * 32, "published_at": stamp(NOW - 30), "rows": []}
        approval = {**backup.trusted.candidate(terminal, NOW - 30), "activation_authorized": True}
        backup.sources.activate(events, terminal["source"], terminal["stream"], 0, approval["cutoff"], NOW)
        events.chmod(0o600)
        with closing(backup.progress.connect(progress)):
            pass
        snapshot = {"schema": backup.runtime.source.SCHEMA, "source": terminal["source"],
                    "stream": terminal["stream"], "published_at": stamp(NOW - 30), "terminal_cursor": 0,
                    "terminal_prefix_sha256": backup.trusted.prefix(terminal, 0), "observations": []}
        progress_approval = {**backup.runtime.candidate(terminal, snapshot, approval, NOW - 30),
                             "activation_authorized": True}
        record = {"version": 1, "producer": "controller-native", "operation": "fixture", "run_id": "fixture",
                  "work_id": None, "attempt": 1, "origin": "native", "event_at": stamp(NOW),
                  "observed_at": stamp(NOW), "outcome": "accepted", "subject_sha256": "1" * 64,
                  "scope_sha256": "2" * 64, "verification": "pass", "credential_cleanup": "not_applicable",
                  "scratch_cleanup": "not_applicable", "evidence_sha256": ["3" * 64], "dependencies": []}
        raw = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        rid = hashlib.sha256(review.JOURNAL_DOMAIN + raw).hexdigest()
        receipt = notify.receipt_test_batch(NOW)["receipts"][0]
        receipt.update(source=terminal["source"], receipt_id=rid, occurred_at=stamp(NOW),
                       observed_at=stamp(NOW), emitted_at=stamp(NOW))
        fence = {name: receipt[name] for name in ("source", "receipt_id", "operation_id",
                                                  "correlation_id", "occurred_at")}
        fence.update(attempt=1, outcome="completed")
        terminal["rows"].append({"row": {"cursor": 1, "origin": "native",
                                         "delivery_eligible": True, "receipt": receipt}, "fence": fence})
        terminal["published_at"] = stamp(NOW)
        snapshot.update(published_at=stamp(NOW), terminal_cursor=1,
                        terminal_prefix_sha256=backup.trusted.prefix(terminal, 1))
        backup.trusted.admit_verified_snapshot(events, progress, terminal, approval, NOW)
        pair = self.root / "pairs"
        result = backup.archive.export_pair(events, progress, pair)
        pair = pair / result["archive"]
        self.data = {"pair/" + p.name: p.read_bytes() for p in pair.iterdir()}
        self.data.update({"approvals/" + backup.activation.ACTIVE: backup.activation.encoded(approval),
                          "approvals/" + backup.runtime.ACTIVE: backup.activation.encoded(progress_approval),
                          "terminal/stream-id": b"b" * 32 + b"\n", "eligible/stream-id": b"a" * 32 + b"\n",
                          "evidence/eligible.json": backup.activation.encoded(terminal),
                          "evidence/progress.json": backup.activation.encoded(snapshot),
                          f"terminal/journal/000000000001-{rid}.json": raw})
        self.metadata = {"terminal_cursor": 1, "progress_mode": backup.runtime.ACTIVE,
                         "journal_records": 1, "pair_restore_rehearsed": True, "production_restore": False}

    def bundle(self):
        dest = Path(tempfile.mkdtemp(dir=self.root))
        stage = dest / ".staging"
        stage.mkdir(mode=0o700)
        files = {name: backup.write_item(stage, name, raw) for name, raw in self.data.items()}
        result = backup.finalize(stage, dest, files, self.metadata, os.geteuid())
        return dest / result["checkpoint"], result["manifest_sha256"]

    def test_coherent_and_disposable_rehearsal(self):
        path, sha = self.bundle()
        original = {p: p.read_bytes() for p in path.rglob("*") if p.is_file()}
        result = review.inspect(path, sha, rehearse=True)
        self.assertTrue(result["restore_rehearsed_here"])
        self.assertEqual(result["terminal_cursor"], 1)
        self.assertEqual(result["paired_terminal_events"], 1)
        self.assertFalse(result["publication_fresh_now"])
        self.assertFalse(result["production_restore_authorized"])
        self.assertEqual(original, {p: p.read_bytes() for p in path.rglob("*") if p.is_file()})

    def test_rehashed_semantic_mismatches_hold(self):
        old = dict(self.data)
        metadata = dict(self.metadata)
        for field, value in (("terminal_cursor", 0), ("journal_records", 0),
                             ("production_restore", True), ("pair_restore_rehearsed", False)):
            self.metadata = {**metadata, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                review.inspect(*self.bundle())
        self.metadata = metadata
        for name, raw in (("eligible/stream-id", b"c" * 32 + b"\n"),
                          ("approvals/" + backup.runtime.PAUSED, old["approvals/" + backup.runtime.ACTIVE]),
                          ("extra/credential", b"not allowed")):
            self.data = {**old, name: raw}
            with self.subTest(name=name), self.assertRaises(ValueError):
                review.inspect(*self.bundle())
        self.data = dict(old)
        name = "evidence/progress.json"
        snapshot = json.loads(self.data[name])
        snapshot["terminal_prefix_sha256"] = "0" * 64
        self.data[name] = backup.activation.encoded(snapshot)
        with self.assertRaises(ValueError):
            review.inspect(*self.bundle())

    def test_journal_byte_identity_and_paused_progress(self):
        name = next(n for n in self.data if n.startswith("terminal/journal/"))
        original = self.data[name]
        self.data[name] = original + b" "
        with self.assertRaises(ValueError):
            review.inspect(*self.bundle())
        self.data[name] = original
        self.data["approvals/" + backup.runtime.PAUSED] = self.data.pop("approvals/" + backup.runtime.ACTIVE)
        self.metadata["progress_mode"] = backup.runtime.PAUSED
        self.assertEqual(review.inspect(*self.bundle())["progress_mode"], backup.runtime.PAUSED)

    def add_route(self):
        from test_quietmesh_notification_routing import config

        import notification_route_authority as authority

        state = self.root / "state.json"
        with authority.locked_authority(state, notify.sender_lock) as session:
            session.initialize(config(), "a" * 64, lambda _: True)
            state.write_text('{"last":null,"pending":null}')
            state.chmod(0o600)
        scratch = self.root / "route-scratch"
        scratch.mkdir(mode=0o700)
        with notify.sender_lock(state):
            result = backup.capture_route(state, scratch, os.geteuid())
        self.data.update({name: (scratch / name).read_bytes() for name in result["files"]})
        self.metadata["route_authority"] = {key: value for key, value in result.items() if key != "files"}
        return state

    def test_route_checkpoint_v2_backward_comparison_and_rehearsal(self):
        older = self.bundle()
        self.add_route()
        newer = self.bundle()
        result = review.inspect(*newer, rehearse=True)
        self.assertEqual(result["route_authority"]["generations"], 1)
        self.assertFalse(result["external_route_pin_verified"])
        self.assertTrue(result["restore_rehearsed_here"])
        self.assertIsNone(review.compare_generations(*older, *newer)["route_authority_before"])
        with self.assertRaises(ValueError):
            review.compare_generations(*newer, *older)
        self.metadata["route_authority"]["authority_sha256"] = "b" * 64
        with self.assertRaises(ValueError):
            review.inspect(*self.bundle())

    def test_fractional_sender_timestamp_survives_full_checkpoint_rehearsal(self):
        state = self.add_route()
        sample = self.root / "sample"
        notify.write_json(sample, notify.projection(sample_raw(), NOW), 0o640)
        current = NOW + 0.125
        sent = []
        self.assertTrue(notify.reconcile(state, sample, current, sent.append))
        self.assertEqual(len(sent), 1)
        original = state.read_bytes()
        self.assertEqual(backup.validate_sampled_bytes(original)["last_sent_at"], current)
        scratch = self.root / "fractional-scratch"
        scratch.mkdir(mode=0o700)
        with notify.sender_lock(state):
            result = backup.capture_route(state, scratch, os.geteuid())
        self.assertEqual((scratch / backup.SAMPLED_FILE).read_bytes(), original)
        self.data.update({name: (scratch / name).read_bytes() for name in result["files"]})
        self.metadata["route_authority"] = {key: value for key, value in result.items() if key != "files"}
        self.assertTrue(review.inspect(*self.bundle(), rehearse=True)["restore_rehearsed_here"])
        self.assertEqual(state.read_bytes(), original)

    def test_sampled_timestamp_type_and_range(self):
        for value in (0, NOW, NOW + 0.125):
            with self.subTest(value=value):
                raw_bytes = json.dumps({"last": {}, "pending": None, "last_sent_at": value}).encode()
                self.assertEqual(backup.validate_sampled_bytes(raw_bytes)["last_sent_at"], value)
        for value in (True, False, -1, -0.5, float("nan"), float("inf"), -float("inf"), "1", None, 2**54):
            with self.subTest(value=value), self.assertRaises(ValueError):
                backup.validate_sampled_bytes(json.dumps({"last": {}, "pending": None,
                                                         "last_sent_at": value}).encode())

    def test_route_absent_preserves_v1_and_staging_holds(self):
        state = self.root / "state.json"
        scratch = self.root / "route-scratch"
        scratch.mkdir(mode=0o700)
        with notify.sender_lock(state):
            self.assertIsNone(backup.capture_route(state, scratch, os.geteuid()))
        (self.root / ".provider-authority-fixture").touch()
        with notify.sender_lock(state), self.assertRaises(ValueError):
            backup.capture_route(state, scratch, os.geteuid())
        self.assertEqual(list(scratch.iterdir()), [])

    def test_route_capture_holds_incomplete_publication_and_legacy_pending(self):
        state = self.add_route()
        staging = state.parent / ".provider-authority-test"
        staging.touch()
        scratch = self.root / "hold-scratch"
        scratch.mkdir(mode=0o700)
        with notify.sender_lock(state), self.assertRaises(ValueError):
            backup.capture_route(state, scratch, os.geteuid())
        self.assertEqual(list(scratch.iterdir()), [])
        staging.unlink()
        state.write_text('{"last":null,"pending":{"value":{},"message":"old"}}')
        with notify.sender_lock(state), self.assertRaises(backup.BackupHold) as held:
            backup.capture_route(state, scratch, os.geteuid())
        self.assertEqual((held.exception.phase, held.exception.category), ("route_sampled_validate", "invariant"))
        self.assertEqual(list(scratch.iterdir()), [])

    def test_wrong_manifest_and_tampered_pair_hold(self):
        path, sha = self.bundle()
        with self.assertRaises(ValueError):
            review.inspect(path, "0" * 64)
        (path / "pair/ledger.sqlite3").write_bytes(b"not a database")
        with self.assertRaises(ValueError):
            review.inspect(path, sha)

    def test_prepublish_semantic_hold_never_publishes(self):
        dest = Path(tempfile.mkdtemp(dir=self.root))
        stage = dest / ".staging"
        stage.mkdir(mode=0o700)
        files = {name: backup.write_item(stage, name, raw) for name, raw in self.data.items()}
        with self.assertRaises(ValueError):
            backup.finalize(stage, dest, files, {**self.metadata, "terminal_cursor": 0},
                            os.geteuid(), prepublish=review.inspect)
        self.assertEqual(list(dest.iterdir()), [stage])

    def test_prepublish_coherent_checkpoint(self):
        dest = Path(tempfile.mkdtemp(dir=self.root))
        stage = dest / ".staging"
        stage.mkdir(mode=0o700)
        files = {name: backup.write_item(stage, name, raw) for name, raw in self.data.items()}
        result = backup.finalize(stage, dest, files, self.metadata, os.geteuid(),
                                 prepublish=review.inspect)
        self.assertTrue(result["changed"])
        self.assertEqual(review.inspect(dest / result["checkpoint"], result["manifest_sha256"])["terminal_cursor"], 1)

    def test_compare_detects_acceptance_after_backup_and_rejects_regression(self):
        older, older_sha = self.bundle()
        sent = []
        backup.core.dispatch_burst(self.events, sent.append, lambda: NOW, lambda: 0)
        self.assertEqual(len(sent), 1)
        root = self.root / "next-pairs"
        pair = root / backup.archive.export_pair(self.events, self.progress, root)["archive"]
        self.data.update({"pair/" + p.name: p.read_bytes() for p in pair.iterdir()})
        newer, newer_sha = self.bundle()
        result = review.compare_generations(older, older_sha, newer, newer_sha)
        self.assertEqual(result["known_new_accepted_events"], 1)
        self.assertFalse(result["production_restore_authorized"])
        self.assertFalse(result["provider_state_after_newer_known"])
        with self.assertRaises(ValueError):
            review.compare_generations(newer, newer_sha, older, older_sha)
