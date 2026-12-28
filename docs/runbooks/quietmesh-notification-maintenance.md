# Notification acceptance addendum for coordinated maintenance

Prepared offline; this document neither authorizes a maintenance window nor
starts one. This complements the parent master checklist at
`docs/quietmesh-coordinated-maintenance.md` (ARM PR #112); the parent owns
gateway/native rollout. The storage owner reconciles the census before any live deployment,
restart, reboot, cutover, migration or storage mutation. Ordinary existing
read-only observations and existing Gotify delivery remain independent.

## Reserve a window, not a deadline

Estimates for a solo operator, not measured production runtimes:

| Stage | Estimate |
| --- | --- |
| Pin releases, inspect live baseline and compare installed artifacts | 15–25 min |
| Create/review private checkpoint and retain rollback pins | 10–25 min |
| Build, seal, validate parent gateway, then approved native artifacts if changed | 30–60 min |
| Deploy notification helpers, validate settings, producer and sender | 15–30 min |
| Verify ordinary timer cycles, receipt audit, optional labeled phone canary | 10–20 min |
| Buffer for diagnosis/rollback | 30–45 min |

Reserve **four hours** for the coordinated controller-first window, as in
the parent checklist. A clean baseline may take two to three hours; target
provisioning or separately approved controller reboot can use the remainder.
Native rollout needs its own placement-aware plan and may require a later window. A cold dependency download, failed gate or slow build can
exceed this. Real native progress/terminal phone receipt may require a later
naturally occurring eligible operation; do not generate recovery work just to
finish the clock. Physical Android acceptance and each optional provider's
network acceptance are separate tests. Storage data movement is not in this
estimate and must be sized independently.

## Before the window (no production access required)

- Review and merge only tested source changes; pin full ARM and MCP commits
  and previously active sealed release. Run the notification fixture batch
  with `bash scripts/quietmesh/notification-offline-acceptance.sh` and the
  parent's `make check` and canonical portable capability acceptance:
  `bash scripts/quietmesh/portable-capability-acceptance.sh MCP_CHECKOUT REVIEWED_40_HEX_COMMIT`.
- Record installed-vs-candidate file and schema inventory from existing
  evidence; do not confuse source aliases with deployed paths. Parent
  maintains the native catalog and legacy bridge. All 403 declarations
  having a disposition does not mean all have functional RPC replacements.
  The host inventory registry remains opt-in; no write executor.
- Agree exact site variables, old and new release hashes, backup destination,
  and whether the window covers host collectors. Do not expose credentials
  in transcripts or Git. Do not pre-stage live files during maintenance hold.

## Approved release sequence

1. **Storage gate.** Obtain explicit census terminal reconciliation and
   maintenance scope covering the specific controller/PVE/PBS changes.
   Recheck no competing approved work and storage health using existing
   gates. If only controller clearance exists, skip native updates.
2. **Baseline and escape hatch.** Record read-only sample age, source and
   terminal prefix, active producer/progress approval, pending/exhausted
   counts, exact accepted MANUAL02 fence, timers, active release and mount
   identities. Use the installed, matching version of the acceptance helper
   and backup tools before changing the checkout. Export and verify a current
   paired archive and copy to approved independent custody; prefer a full
   checkpoint with producer/approval evidence if already supported. Retain
   old code/sealed release and configuration, not just database files.
   If a required backup or source verification holds, stop.
3. **Parent first.** Follow the reviewed [native release instructions](../quietmesh-release.md).
   Stage the immutable MCP commit, build and seal before activation. Use
   gateway-only mode only if the reviewed native artifact byte-comparison
   passes. If the guard holds on native differences, stop, not --rollout as
   a workaround: the current full native rollout assumes legacy /root staging
   and site-specific IPs, and needs placement-aware review and separate native
   owner clearance. A build failure leaves
   the current gateway active. Confirm the exact native catalog, local
   stdio and ingress health, existing authorized host observations, fresh
   authenticated terminal and progress publication, unchanged source
   stream/prefix and no cursor reset. Exercise opt-in host inventory on
   approved targets separately; dependency/alias checks are not live
   hardware acceptance. Do not use new review-only action proposals as
   execution authorization.
4. **Notification controller only.** From the clean reviewed ARM checkout
   (/srv/platform), preserve the actual site policy. Example for the last
   evidenced settings (15 min, 10%, concise, normal):

       ansible-playbook -K ansible/playbooks/quietmesh-notify.yml -e quietmesh_notify_milestone_percent=10 -e quietmesh_notify_progress_minutes=15 -e quietmesh_notify_profile=concise -e quietmesh_notify_policy=normal
       ansible-playbook -K ansible/playbooks/quietmesh-notify-backup.yml
       sudo bash scripts/quietmesh/notify-accept.sh --read-only
       sudo bash scripts/quietmesh/notify-accept.sh --test-live-progress

   The backup playbook without target variables installs helpers only.
   Do not pass activation flags, reset approved source cutoffs, enable new
   provider routes or change existing systemd identities. The isolated test
   exercises the candidate's progress logic, not phone delivery. Observe
   both existing timer cycles, active trusted source and active dispatch,
   bounded sample age and unchanged/nonregressing terminal cursor. Inspect
   source holds individually; a successful systemd exit alone is not proof
   of provider delivery. Compare actual loaded policy.
5. **Acceptance.** Use existing [operational closeout](quietmesh-notification-operational-closeout.md)
   to bind the exact receipt/fence and audit replay. Only with owner approval
   run the existing labeled synthetic phone canary (`--test-delivery`).
   Owner confirms phone receipt; provider acceptance by itself is not proof.
   Preserve the genuine prospective progress/terminal gate for natural
   eligible work and retain evidence separately. No historical backfill.
6. **Independent backup and optional controller reboot.** Use reviewed
   target layout and full checkpoint verification; retain digest independently.
   Enable recurring timer only with explicit approval and exact checkpoint
   digest. Review v2 with the new verifier if route authority exists. No
   restore to production, automatic pruning or migration. Separately
   approved controller reboot only after healthy ordinary operation and
   pre-boot checkpoint, then wait for fresh timer observations and compare
   the after checkpoint. PVE/PBS reboot is not covered.

## Naming and /srv — not a path migration

Keep /srv/platform, the controller sender mount and lock, root approval
directory, existing producer paths, service names, credential slots and
MCP tool/schema/receipt IDs stable. Keep legacy executable and document aliases
until exact caller closure and explicit retirement. PVE's future /srv
recovery taxonomy is a separate storage placement contract; no relocation
of a live census, old evidence or provider-backed FAST data. Do not introduce
new durable PVE artifacts outside the reviewed taxonomy.

A real path migration is a separate approval and window: inventory every
consumer and mount, size data and inodes, establish source/destination
identities, quiesce all shared actors, verify an independent copy, publish
one consistent generation, test the rollback without replay, and retain
the previous bytes until authorized release. No convenience symlink or
parallel lock domains. The current naming wave requires **no data copy**.

## Stops and rollback

If source stream, cursor, exact prefix, accepted receipt, terminal fence,
mount identity, native artifact or loaded configuration differs unexpectedly,
stop at that stage. Do not rerun admission, recreate state, or weaken guards.
If gateway activation fails, use the previously sealed compatible release
under the parent's rollback procedure. Notification code rollback requires
review of current durable state/schema compatibility; preserve the latest
ledger and fences. Never restore an older accepted ledger over newer
delivery to undo a code change. Any ambiguous provider acceptance is
reconciled under the same sender lock before retry. New provider route
authority remains dormant and requires a different approved window,
not a step in this release.

## Managed route follow-up

The optional [managed route activation](quietmesh-notification-managed-route.md)
is a separate gate after baseline acceptance. It adopts the same Gotify
destination first using exact root grant and independent pin promotion; do
not change the destination or credential in the initial maintenance phase.
