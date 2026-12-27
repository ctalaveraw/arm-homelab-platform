# Native notification phone, fence and replay evidence

This is an independent **offline** acceptance helper. It does not replace
the deployed notification sender, change activation, schedule delivery, or
run recovery. Run on the EliteBook or another trusted review workstation,
from the reviewed ARM repository checkout at the matching release. Python
3.11+ standard library; no provider credentials or network needed.

## Preparation and ownership

- Notification and storage threads retain their existing deployment and
  execution ownership. Do not launch a capture merely to generate a message.
  EVACUATE04 is not a CAPTURE02 notification canary. Wait for a genuinely
  authorized supported operation and its terminal result.
- Preserve the current paired baseline (e.g. the owner-accepted
  `pair-iqri8lbt` if it precedes the selected receipt) and the full trusted
  producer publication containing the new terminal receipt. Do not substitute
  an aggregate recovery counter, canonical audit stream, or historical event.
- Once the operation has finished and storage QA agrees that it is safe,
  use the existing paired export workflow to take a terminal checkpoint after
  provider acceptance, and a distinct recheck after ordinary asynchronous
  sender polling. Record the observed polling/restart evidence separately;
  merely copying an archive is not a replay/restart test.
- Archive capacity is four on the controller, including historical bundles.
  Two existing bundles plus these two later checkpoints may fill it. Do not
  automatically prune or create another baseline. If capacity is insufficient,
  use the notification owner's protected archive lifecycle procedure first.
- Copy the exact private archives and publication using the separately
  reviewed protected-copy procedure. Keep custody of originals, use private
  workstation directories (0700) and files (0600), never put payloads or
  credentials into Git, chat, or an unprotected backup. The publication
  should come from the root-bound trusted native eligible source, not an
  arbitrary client export. This verifier does not authenticate that custody.
- The helper verifies archive content using the existing manifest and
  logical SQLite validation. It opens archived DBs read-only and verifies
  each pair before and after use. It never opens production DBs, copies or
  deletes files, restores state, contacts Gotify or restarts services.

## Exact evidence review

On the review workstation, replace the paths and receipt ID with the real
local private copies (absolute canonical paths, distinct pair directories):

```bash
python3 scripts/quietmesh/notification_acceptance_evidence.py \
  --baseline "$HOME/.local/state/quietmesh-review/pair-BASELINE" \
  --terminal "$HOME/.local/state/quietmesh-review/pair-TERMINAL" \
  --recheck "$HOME/.local/state/quietmesh-review/pair-RECHECK" \
  --publication "$HOME/.local/state/quietmesh-review/eligible.json" \
  --receipt-id EXACT_NATIVE_RECEIPT_ID
```

A valid report ties the selected native eligible receipt, its deterministic
event ID, exact attempt fence, original source stream/cursor and cutoff to
local provider-accepted settlement. It checks that the later pair retains
the same settlement and accepted progress observations without a recorded
post-terminal acceptance. The source page/prefix digest is recomputed against
the supplied publication. A legitimate concurrent event on a different
attempt is not treated as a duplicate.

The report includes only bounded operation/correlation identities,
timestamps, counts, hashes and acceptance metadata, not event bodies or
provider credentials. Keep it private; even operation names may be sensitive.
No proof of live source authenticity is inferred, and history of every
progress dispatch is not retained by the existing state schema. A fence
can retain pending rows that are suppressed; the checker does not delete
them or claim an empty global queue. This checks evidence at the selected
checkpoints, not all intervening provider behavior.

## Phone witness

Compare the actual phone message to the operation, terminal timestamp and
progress phase/count in the report. Do not witness an unrelated or synthetic
message. If there is an exact match, create a private JSON file with the
following shape and values from that report (placeholders below, not real
evidence):

```json
{
  "schema": "quietmesh.notification.phone-witness.v1",
  "event_id": "EXACT_TERMINAL_EVENT_ID",
  "progress_observation_sha256": "EXACT_ACCEPTED_OBSERVATION_SHA256",
  "terminal_seen_count": 1,
  "progress_seen": true,
  "witnessed_at": "ACTUAL_UTC_WITNESS_TIMESTAMP"
}
```

Repeat the same offline command with `--witness /absolute/private/witness.json`.
A matching statement yields `phone: operator_attested`, never
cryptographically authenticated device receipt. If two terminal messages
were seen, report the discrepancy instead of entering one. If a progress
message was not witnessed, do not create the witness.

An `evidence_complete_for_owner_review` result is still not production
release authority or proof of exactly-once remote delivery. Genuine phone
receipt requires the operator's witness; full replay and cold boot acceptance
require independently observed ordinary polling or a controlled reboot
after the storage thread confirms idle. No production restore or synthetic
recovery operation is needed. Keep protected backup and boot acceptance
as their own gates.

## Independent copy content verification (EliteBook)

The notification owner remains responsible for obtaining the protected,
private transfer and recording the exact original manifest file SHA256
over the controller's trusted local archive. On the designated EliteBook,
verify a received copy against that independently obtained digest:

```bash
python3 scripts/quietmesh/notification_acceptance_evidence.py \
  --verify-copy "$HOME/.local/state/quietmesh-review/pair-iqri8lbt" \
  --expected-manifest-sha256 EXACT_SOURCE_MANIFEST_FILE_SHA256 \
  --source-host home-phy-srv-deb-gitops-controller-01 \
  --expected-local-host home-phy-cnt-ubnt-elitebook-01
```

This only verifies the local host name and archive contents against the
provided source manifest digest. It is not a copy command, authenticated
remote-host attestation, encryption check, physical failure-domain proof,
or backup retention policy. For actual independent backup acceptance,
confirm that the destination is on protected storage distinct from the
controller, validate custody and retention, and preserve producer identity
and root-owned activation records via the sibling's separate protected
backup procedure. Never copy or commit provider credentials into Git.
