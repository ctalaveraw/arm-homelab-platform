# QuietMesh notification disaster recovery and live acceptance

This controller integration is separate from the portable notification core.
It does not alter the storage recovery runner, provider, source schema or polling
timers. Do not install, reboot or deliberately start a recovery workload while
storage work is active. The existing immutable paired archive can be copied
without touching the live database or producer.

## Immediate independent copy

On the controller, select the **already verified current** paired archive (not
the historical pre-cutover pair). Copy its tar stream as the notification service
identity to a private operator directory, then generate a transport checksum.

    umask 077
    archive=pair-iqri8lbt
    copydir=$(mktemp -d "$HOME/quietmesh-notify-copy.XXXXXX")
    sudo -u quietmesh-notify /usr/bin/tar \
      -C /srv/storage/state/services/quietmesh-notify/sender/pair-archives \
      -cf - "$archive" > "$copydir/$archive.tar" &&
      (cd "$copydir" && sha256sum "$archive.tar" > SHA256SUMS) &&
      printf '%s\n' "$copydir"

On the EliteBook, use the known controller SSH account and strict existing host
key verification. Substitute the printed directory; choose a private,
preferably encrypted local disk independent of the controller.

    umask 077
    dest=$(mktemp -d "$HOME/quietmesh-notify.XXXXXX")
    remote=/home/runner/quietmesh-notify-copy.REPLACE
    scp -o StrictHostKeyChecking=yes \
      "runner@10.0.0.50:$remote/pair-iqri8lbt.tar" \
      "runner@10.0.0.50:$remote/SHA256SUMS" "$dest/"
    cd "$dest" && sha256sum -c SHA256SUMS
    tar -xf pair-iqri8lbt.tar --no-same-owner --no-same-permissions
    sha256sum pair-iqri8lbt/{ledger,progress}.sqlite3

Compare both file digests with the existing pair-archive verification.
Retain private files; never put DBs, raw evidence, or credentials in Git.
This is a pair-only copy, not a complete activation/producer disaster recovery
checkpoint, and does not change production. Do not remove the original.

## Opt-in recurring independent checkpoint

After the storage and parent workstreams clear maintenance, select an existing
mounted root-controlled independent filesystem under /mnt or /srv/backup. It
must have a different device and UUID and disjoint visible block ancestry from
the controller root, sender state, approvals and producer roots, with
private or encrypted storage appropriate to the payload. GitOps installs the
component; backups are **data**, never Git objects. Separate LVs on the same
PV are not independent. Unresolved or unsupported block/filesystem topology
holds; a passing review does not prove distinct physical enclosures. This playbook cannot mount
or format storage and does not enable the timer by default.

    ansible-playbook -K ansible/playbooks/quietmesh-notify-backup.yml \
      -e quietmesh_notify_backup_mount=/mnt/APPROVED_MOUNT \
      -e quietmesh_notify_backup_uuid=APPROVED_UUID
    sudo systemctl start quietmesh-notify-backup.service
    sudo journalctl -u quietmesh-notify-backup.service -n 10 -o cat

Expect a content-addressed checkpoint and manifest digest with
production_restore=false. A successful copy includes a freshly rehearsed pair,
root approval records, root stream identities, validated immutable producer
journal and evidence-only eligible/progress snapshots. No Gotify credentials,
private worker slots, live mutable SQLite files, or recovery payloads are copied.
It takes existing nonblocking journal, approval and sender locks; a busy,
stale, inconsistent or missing source holds rather than resetting or advancing
a cursor. This requires the existing active terminal and active/paused progress
configuration. Independent backup space is bounded to 32 bundles; no automatic
prune. Review retention and transfer to a durable independent target before the
bound. A missing mount must fail without writing to the controller root FS.

After the first successful checkpoint, rerun the playbook with the same target
and UUID plus `-e quietmesh_notify_backup_activate=true` and
`-e quietmesh_notify_backup_manifest_sha256=EXACT_REVIEWED_DIGEST` to enable the daily
timer. The playbook rechecks the mounted target and full checkpoint before enabling. Inspect timer and service result periodically. If maintenance requires
pausing, stop/disable only this backup timer; do not stop notification dispatch.
A checksum is integrity evidence, not independent authentication of a compromised
backup target. Keep the reported manifest digest separately.

Production restore is deliberately not implemented. A recovery plan must
reconcile provider-accepted receipts after the checkpoint and obtain explicit
owner approval before replacing state, recreate sender-private directories
(mode 0700, files 0600), runner-owned canonical journal (0700/0600), root-owned
stream IDs (0444), root approval directory (0755, records 0644), and regenerate
publications from the restored journal. Never treat backed-up publication
timestamps as fresh or restore expired worker identity. The pair restore is
rehearsed in a disposable directory only. Provider-side acceptance cannot
guarantee exactly-once phone delivery. Other sampled status is reconstructible;
its last-delivery cadence is not included in this paired checkpoint.

## Genuine phone, fence, replay and reboot acceptance

Use the first independently authorized operation that actually produces native
trusted progress observations after the owner cutoff (initially CAPTURE02).
Do not create work solely for notification testing. An already-running,
uninstrumented storage operation is not an acceptance failure. Do not deploy or
restart the producer while it runs.

Install just the receipt audit helper after maintenance clearance, without a
backup target or timer configuration:

    ansible-playbook -K ansible/playbooks/quietmesh-notify-backup.yml

1. Record the actual operation, correlation and attempt from the parent evidence.
   Observe progress on the phone, recording time, phase, and useful counts/rate
   (if available). A provider acceptance alone is not proof of phone receipt.
2. On real completion, obtain the exact native 64-hex receipt ID from the parent
   evidence. Wait for normal sender polling, then run as the service identity:

       sudo -u quietmesh-notify /usr/bin/python3 -IB \
         /usr/local/libexec/notification_recovery_backup.py audit-receipt RECEIPT_ID

   Require terminal_provider_accepted=true, exact_terminal_fence=true,
   progress_replay_eligible=false, and a nonzero accepted_progress_baselines
   count for a genuine progress-to-terminal test. Confirm terminal phone receipt
   separately. Baselines are retained last acceptances per phase, not counts of
   all delivered notifications. A fenced pending scope is not delivery eligible.
3. After another sender tick, repeat the exact read-only audit and confirm the
   same event ID/fence and no duplicate phone notification. No producer replay,
   cursor reset, fake event or direct provider request is needed.
4. Only in a confirmed idle maintenance window, capture pre/post controller
   boot ID, `notify-accept.sh --read-only`, service/timer health and source cursor
   and acceptance counts around an owner-approved controller reboot. Newly
   arriving real events must be reconciled, not suppressed to satisfy a test.
   Do not reboot PVE/PBS. A boot ID change, active timers, fresh eligible producer,
   persistent activation/cursors/fences and no unexplained duplicate or replay
   constitute the reboot gate. An idle zero-observation state is valid.

All audit commands are read-only with respect to delivery and do not send
a message. If any gate holds, retain the current production controls.

## Offline full checkpoint review

Run from a reviewed repository checkout on the controller after maintenance
clearance, or on a private workstation using an already copied and protected
checkpoint. The directory must be owned by the executing user (0700 directories,
0600 single-link regular files). Use the separately recorded manifest digest:

    python3 -IB scripts/quietmesh/notification_checkpoint_review.py \
      /absolute/private/checkpoint-DIGEST DIGEST --rehearse

The optional rehearsal copies the pair into disposable local scratch, verifies
both database projections and fences and removes only that temporary scratch.
It never touches the archive's parent or production paths. Without
`--rehearse`, no scratch is created. The reviewer checks the exact allowed
file inventory, journal sequence and byte IDs/dependency ordering, approved
source/progress identity, historical publication prefix, cursor, admitted
events and paired terminal fences. Rehashing mismatched components does not
make a coherent checkpoint. The producer's full canonical journal schema and
native source evidence remain parent-owned verification gates. V1 archives
lack a precise capture timestamp; historical coherence is not proof of
freshness then or now. Neither this review nor a successful disposable
rehearsal is a production restore authorization or a phone receipt.

Current pre-cutover pair-only and post-cutover EliteBook pair copies remain
valid pair archives; do not pass them to this full checkpoint reviewer or
relabel them as full backups. Preserve the manifest digest separately.

For recovery planning, compare two independently retained full checkpoints:

    python3 -IB scripts/quietmesh/notification_checkpoint_review.py \
      /absolute/private/older OLD_DIGEST \
      --later-checkpoint /absolute/private/newer \
      --later-manifest-sha256 NEW_DIGEST

This reports known newly accepted events, terminal cursor advance, new fences,
progress baseline changes and changed pause posture without exposing event
bodies. Regressed or divergent identities, source prefixes, accepted
settlements, fences or retained progress hold for owner reconciliation (even
an otherwise legitimate scope retirement may need review). Zero known gaps
does not prove there were no provider acceptances after the later snapshot.
Do not use either checkpoint to overwrite live state or rearm a provider.
Newly created recurring checkpoints also pass the full semantic check before
atomic publication; a failure leaves no published candidate and no delivery
is attempted by the verifier.

### Optional route-authority checkpoint v2

If a route authority is present, the independent backup includes its validated
history and exact sampled-state bytes (or explicit absence), captured under
the same sender lock as the paired ledger/progress export. V1 remains the
output when no route authority exists; a staged/ambiguous publication holds.
V2 rejects legacy pending payloads rather than blessing them for a routed
sender. The offline reviewer validates route byte identity, generation
history, exact extra file inventory and optional disposable copy/rehearsal.
Generation comparison rejects a missing or divergent later authority prefix
and disappearance of captured sampled state. This is continuity evidence,
not authorization to restore or send an old pending message. It does not
validate an independently pinned root control record, recreate credentials,
assert current producer freshness or guarantee no acceptance after capture.

Install the capture and review helpers together through the backup playbook.
Older v1-only readers cannot review v2; keep a compatible reviewer with the
archive, not production credentials. V1 remains readable by the new verifier.
The active Gotify sender and timer templates are unchanged. No new backup
target or route is automatically activated.

## Portable custody transfer and PBS preparation

The offline custody tool `scripts/quietmesh/notification_custody.py` packages
an **already captured** pair or full checkpoint and verifies the transferred
tar independently. It does not discover hosts, use provider credentials,
install services, mount a target, talk to PBS or take another live snapshot.
There is no automatic backup or restore activation in this workflow.

Use the reviewed repository checkout on the machine that already holds the
archive. The source directory and existing destination directory must be
private, owned by the executing user (0700 directories, 0600 regular files).
Use absolute canonical paths. The output must not exist; it is published only
after byte verification and an isolated restore rehearsal. Do not use the
live database directory as the source.

For a pair-only archive:

    python3 -IB scripts/quietmesh/notification_custody.py pack-pair \
      "$PAIR_DIR" "$PRIVATE_TRANSFER_DIR/pair.tar"

For a complete v1 or v2 checkpoint, use the separately retained manifest
digest from its original capture:

    python3 -IB scripts/quietmesh/notification_custody.py pack-full \
      "$CHECKPOINT_DIR" "$PRIVATE_TRANSFER_DIR/checkpoint.tar" "$MANIFEST_SHA256"

Keep the reported `tar_sha256` separately from the tar itself. The two
formats are intentionally different. A pair cannot be promoted to a full
checkpoint by repacking it. Full includes paired state, producer journal
and stream identity, approvals and publication evidence; v2 additionally
includes the route history and sampled-state presence/absence. An
independently pinned root route control record and provider credential
custody remain separate. No secret slots are exported by this tool; event
records may still be sensitive.

Transfer the tar through the existing approved private mechanism (e.g. SSH
to EliteBook). On the receiving machine, ensure the tar is owned by the
executing user, mode 0600, and single-linked. From a reviewed checkout:

    python3 -IB scripts/quietmesh/notification_custody.py pair \
      "$RECEIVED_TAR" "$TAR_SHA256" "$PAIR_NAME"

or:

    python3 -IB scripts/quietmesh/notification_custody.py full \
      "$RECEIVED_TAR" "$TAR_SHA256" "$MANIFEST_SHA256"

The verifier reads the exact pinned bytes into disposable private scratch;
it accepts only an uncompressed tar with the named archive root and allowed
regular files, rejects path traversal, links, duplicates and unexpected
files, and performs existing hash, SQLite, source/fence and (for v2) route
semantic checks. It rejects nonzero trailing data, never uses generic tar
extraction and does not modify the input. Use the pack commands for the
supported format; richer tar metadata such as PAX headers may hold.
Allow temporary space for the tar copy, unpacked state and disposable DB
rehearsal. Retain the original independent archive until custody is accepted.

The existing EliteBook pair-only transfer remains valid; it does not need
to be repeated for controller maintenance closure. A full checkpoint still
requires an approved capture target and compatible producer/approval data.
Do not weaken independent-mounted-target admission to create one on the
controller. PBS integration can later use the same immutable tar and
separately retained digest as a backup input under the reviewed storage
owner's namespace, followed by a restore to private scratch and the same
offline verification. No PBS datastore, credentials, retention/prune
policy or recurring job is created by this change. Integrity and logical
rehearsal do not establish encryption, independent physical custody,
producer freshness, phone receipt or permission to restore production.
