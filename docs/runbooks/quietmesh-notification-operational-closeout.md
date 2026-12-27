# QuietMesh notification operational closeout

This wave adds read-only checks. It neither reboots a host nor sends a
notification. Install only after the storage/parent owner confirms the
appropriate maintenance boundary. No change to existing notification or
MCP units. No new provider, automatic backup activation, or source writes.

## Deploy the audit helpers

On the controller, after merge and approval:

    cd /srv/platform
    git pull --ff-only
    ansible-playbook -K ansible/playbooks/quietmesh-notify-backup.yml

Without target variables only audit helpers are installed.

## Find real receipt IDs

    sudo -u quietmesh-notify /usr/bin/python3 -IB \
      /usr/local/libexec/notification_operational_evidence.py list-receipts

Use the exact receipt ID for the independently authorized operation in
the existing audit-receipt command. The list is restricted to persisted
paired terminal events, not new source events or synthetic canaries. A
pending or exhausted event does not establish acceptance. Keep operation
identities private. The previously accepted MANUAL02 receipt can prove
terminal fence and acceptance, not a prospective progress message.

For actual native progress acceptance, preserve the baseline, terminal
and later recheck archives and authenticated publication according to
[the offline evidence runbook](quietmesh-notification-evidence.md).
The owner independently witnesses progress and terminal phone messages.

## Review and verify an independent target

The permanent target must already be mounted on an independent
root-controlled filesystem. Do not repurpose any storage recovery
device or assume the EliteBook is permanently available. Find the
approved mount and UUID using read-only inventory:

    findmnt -o TARGET,SOURCE,FSTYPE,UUID

Use the approved values (not placeholders) for MOUNT and UUID. Before
installing any timer, check the target without creating directories:

    sudo /usr/bin/python3 -IB \
      /usr/local/libexec/notification_operational_evidence.py target-review "$MOUNT" "$UUID"

The review reports existing bundle count, capacity and free bytes.
It checks distinct device, UUID, and disjoint visible block ancestry against
all protected controller roots. Unknown topology or shared backing devices
hold; success does not prove encryption or physical failure-domain
independence. No data is copied. See [storage placement policy](../quietmesh-notification-storage-layout.md).

Follow the [backup runbook](../quietmesh-notification-disaster-recovery.md)
to configure the independent target and create the first explicit
checkpoint. Record its exact 64-hex manifest digest separately. Then
verify the published bundle and paired DB contents again:

    sudo /usr/bin/python3 -IB \
      /usr/local/libexec/notification_operational_evidence.py \
      verify-checkpoint "$MOUNT" "$UUID" "$MANIFEST_SHA256"

Only enable the recurring timer after the owner approves the target and
both checkpoint creation and verification pass. The playbook now requires
the exact reviewed manifest digest and revalidates target and checkpoint
coherence before enabling. See the offline full checkpoint review in the
backup runbook. No automatic prune.

## Controlled reboot continuity

Do not reboot while recovery, source reads, or producer deployments are
active. Explicit storage and parent clearance is required. This does not
authorize a reboot of PVE or PBS. No reboot command is included.

When idle, save private controller evidence before the owner-approved
reboot. Use a protected existing operator directory and preserve the file.

    umask 077
    evidence=$(mktemp -d "$HOME/quietmesh-boot.XXXXXX")
    sudo -u quietmesh-notify /usr/bin/python3 -IB \
      /usr/local/libexec/notification_operational_evidence.py boot-checkpoint > "$evidence/before.json"
    printf '%s\n' "$evidence"

If the command holds, do not proceed; the redirected file may be empty.
The checkpoint requires correct state mount, the active approved
progress and terminal producer, fresh coupled publications, catch-up
through the terminal cursor, and successful timer-triggered service
execution during this boot. The sender lock is nonblocking.

After the separately approved reboot and ordinary timer executions,
restore the evidence directory variable to the printed path and run:

    umask 077
    sudo -u quietmesh-notify /usr/bin/python3 -IB \
      /usr/local/libexec/notification_operational_evidence.py boot-checkpoint > "$evidence/after.json"
    python3 /usr/local/libexec/notification_operational_evidence.py \
      boot-verify "$evidence/before.json" "$evidence/after.json"

The comparison checks different boot IDs, same controller/state mount UUID/authorization,
nonregressing exact source prefix and cursor, retained events, unchanged
accepted settlements, fences and retirement records, nonregressing
progress baselines and unchanged accepted baselines for fenced scopes.
Legitimate new events may arrive; their presence alone is not a failure.
An unexpected difference holds for human reconciliation.

The files contain bounded operational identity and hashes, not raw event
messages or credentials. They are operator-controlled evidence, not
signed remote attestations. Do not upload them into Git. A passing
comparison is boot continuity evidence, not proof of exactly-once phone
delivery or absence of all behavior between checkpoints. Preserve the
phone witness and review ordinary delivery separately. The parent offline
boot verifier additionally binds the genuine receipt and owner phone witness;
this live continuity capture is complementary and is not its input format.

## Consolidated maintenance window (prepared, not authorized)

Keep this checklist offline while the storage census is active:

1. Require the storage owner's terminal reconciliation and separate maintenance
   clearance; coordinate the parent's release and any producer changes. Git
   merge or an isolated test is not maintenance clearance.
2. Pin the reviewed ARM main commit and parent release; verify the controller
   checkout is clean and contains the reviewed helper changes. Retain the
   previous verified independent pair, operator phone witness and exact source
   cutoff. No cursor reset, new producer activation or historical replay.
3. Install the audit and backup helpers only using the playbook above, without
   target or activation variables. This does not restart the MCP tunnel or
   notification timers. Run the read-only controller acceptance and layout
   review; resolve unexpected holds before any further step.
4. If an independent mounted target has been explicitly approved, run the
   target review, configure backup without activation, create one checkpoint,
   retain its manifest digest separately and complete the full checkpoint
   review and disposable rehearsal. Only then enable the recurring timer
   with the exact digest. Do not activate a timer using a pair-only archive.
5. Keep the genuine prospective progress/terminal phone and replay gate tied
   to real authorized work. No new operation solely to generate a notification.
6. If separately approved, use the pre/post boot continuity checklist above.
   Do not combine an unresolved producer cutover, state migration or restore
   with the reboot. Roll forward only after checks; retain prior evidence
   and stop on ambiguous state rather than automatically restoring older data.

No change is needed to the active PVE census, its legacy lock, or its reviewed
future /srv paths. Source and destination ownership remain different concerns.
