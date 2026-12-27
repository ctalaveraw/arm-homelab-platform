# Coordinated QuietMesh maintenance and acceptance

Planning only — **HOLD** until storage QA confirms census terminal
reconciliation, no competing native recovery jobs and separate maintenance
clearance. A merge, recent PSI or successful local probe is not clearance.
The operator retains control; this is not a reboot or migration command.

## Scope and budget

Prestage on a workstation (45–90 minutes, outside outage). Budget a
four-hour maintenance window for controller activation, notification
compatibility, independent restore/boot verification and contingency.
Times are estimates, not observed runtime. Backup verification and
unsupported migration paths can require another window.

| Phase | Estimated time | Required exit |
|---|---:|---|
| Baseline + admission | 10–20 min | affirmative storage clearance, idle recovery, identities, mounts, hashes, services |
| Independent backup and rollback rehearsal | 20–45+ min | verified independent copy and restore plan |
| Sealed ARM build / controller activation | 20–45 min | old and new release digests, idempotency, local 18-tool and connector acceptance |
| Notification controlled acceptance | 20–40 min | original route, durable cursor, fresh authenticated source, queue/fence parity, phone witness |
| Controller-only cold boot | 15–30 min | new boot ID, same state UUID, network/tunnel/source/timers, no failed units |
| Contingency | 30–60 min | stop or rollback if gates fail |

No PVE/PBS reboot, release, capture, storage mutation or path move in
this window by default. Native collector changes and /srv migration
require their own admission and may extend the window. Genuine
completion delivery can only be proven when a real eligible operation
completes; do not launch a recovery job or manufacture a receipt merely
to satisfy the notification test.

## Before the window: workstation-only

- Record exact current ARM and MCP main commits, exact candidate commits,
  hosted CI results and active deployed release (from existing evidence).
  Do not use branch tips as unreviewed release inputs.
- Review source diff including rename/reference closure across both
  repos: playbooks, unit templates, wrappers, CLI names/aliases, manifests,
  docs, package imports, installed names and old/new consumer schema.
  Keep public tool IDs, service IDs, legacy aliases and state identities.
- Run the reviewed portable acceptance script on the intended MCP SHA:
  `bash scripts/quietmesh/portable-capability-acceptance.sh MCP_CHECKOUT REVIEWED_40_HEX_COMMIT`.
  Independent laptop runtime/bundle tests are not controller deployment.
- Determine whether any native artefact differs from the actually active
  release, not merely from prior Git main. Use the gateway-only rollout's
  exact byte guard as an additional check. Existing full native rollout
  currently stages under /root and assumes site-specific IP/user paths;
  do not invoke it for new durable PVE artifacts without a reviewed
  placement-aware replacement and explicit approval.

## At maintenance start

1. Storage owner confirms terminal reconciliation, no competing work,
   resource/lock admission and separate clearance. Confirm no operator
   receipt writer/capture/restore running and preserve exact lock inode.
2. On controller capture running release, unit/helper bytes, enabled and
   active states, mount filesystem UUID/device/label (actual SD, not
   autofs), boot ID, network readiness, tool catalog, receipt stream/prefix,
   and notification state.
3. Follow [notification operational closeout](runbooks/quietmesh-notification-operational-closeout.md)
   and [storage placement](quietmesh-storage-placement.md) for consistent
   independent checkpoint and restore verification. Include terminal
   journal, publication/source identity, pending/retry/provider acceptance
   ledger, sample and progress state, fences, credentials under their
   approved private custody, timers and unit configs. Do not copy a live
   SQLite database without its consistent journal/WAL or backup mechanism.
   A copy on the same state filesystem is not independent protection.
4. Preserve existing controller SD-backed state under /srv/storage/state;
   PVE forward taxonomy is root-backed /srv/recovery/pve01 with explicit
   placement admission. Do not move legacy /root or /srv/recovery-control
   state, recreate locks, add symlinks, or fall back to controller root.
   Confirm no nested mounts or path collisions before any new placement.

## Controller rollout after clearance

Use the reviewed ARM main and exact reviewed MCP commit, from the
EliteBook checkout, in foreground:

    bash scripts/quietmesh/stage-release.sh --gateway-only /path/to/mcp-control-plane-infra REVIEWED_40_HEX_COMMIT

The current wrapper builds on ARM with Ansible become prompts and checks
the native files against the active release. If it holds for native
differences, **stop**; do not replace the flag with --rollout as a
workaround. Plan native staging with the actual placement policy,
host key and operator credentials, and fresh storage approval. Gateway
activation restores old unit/helper on activation failure but does not
automatically undo every publisher/notification side effect; the prior
checkpoint and ownership reconciliation are necessary. Reconcile
partial activation before attempting another rollout. Never confuse
build success with activation success.

Acceptance: local exact 18-tool MCP catalog and every PVE/PBS section,
real refreshed connector calls, native receipt/schema compatibility,
including existing terminal and recovery read paths, no unauthorized
writes, persistent service enabled, active and no new restarts. Run
portable endpoint separately if selected; do not advertise legacy
inventory as 403 live tools.

## Notification cutover

Coordinate one owner, one window, one source stream and one sender.
Keep current Gotify generation/destination first; do not rotate
credentials or switch providers during baseline upgrade. Follow sibling
reviewed deployment and [provider transition](quietmesh-notification-provider-transitions.md)
runbooks at their exact merged revisions. Require fresh status, source
cursor/prefix continuity, pending/exhausted/retry inventory, fence and
progress settlement. Sender route selector must be both implemented
and explicitly activated before any provider change; dormant authority
code is not proof of production routing. Verify current configured
destination independently. Stop on a mismatched generation or
ambiguous provider acceptance; do not reset cursor or replay.

Separate proof steps: synthetic bounded provider canary with human
phone witness; one genuine correlated completion when one actually
exists; progress/fence acceptance (no late progress after terminal);
restart continuity and no duplicate of an already accepted event.
A synthetic ping never proves genuine delivery. Use
[boot evidence](quietmesh-notification-boot-evidence.md) and exact
current sibling acceptance tools for receipts. Record if genuine event
or progress is not yet available; do not invent evidence.

## Boot and rollback

Controller-only reboot requires separate owner authorization and a
working independent access path. Before and after record boot ID,
persistent state UUID, service enabled/active states, fresh snapshot,
stream/cursor and fence/receipt status, dependency ordering, failed
units and real connector query. Confirm no duplicate/replayed accepted
event; reconcile new arrivals rather than forcing a byte-identical
ledger. If it fails, restore compatible release/configs using captured
rollback identity, stop candidate dispatch on uncertainty and keep
durable receipt state intact. Notification rollback is a new reviewed
generation rather than restoration of an old ledger/cursor. Do not
blindly restore historical state over provider-accepted events.

## Separate future placement migration

Treat relocation as a dedicated change after baseline is green:
dependency/reference closure (including scripts, units, cron, DB/WAL,
open files, mount namespaces, recovery locks and noncurrent VM config);
admitted /srv root; independently verified copy; quiesced handoff;
identity and reader parity; cold restore and rollback; preserve original
source until independent protection and separately authorized release.
No automatic unlink, symlink substitution, or cross-device lock
replacement. A failed admission keeps the existing layout. The
maintenance estimate above excludes this migration and any long native
census, reconstruction or independent backup job.
