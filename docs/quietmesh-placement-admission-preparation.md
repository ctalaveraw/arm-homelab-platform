# Placement admission preparation (workstation only)

Companion MCP change: docs/placement-admission.md; gateway.placement
and gateway.path_adapter. This wave adds **no** installation, Ansible,
systemd, mount, storage.cfg, native observer, notification or migration
changes. Existing service/runner paths stay fixed. Current storage QA
clearance allows offline development, test, merge review, preparation and
existing read-only MCP observations. Do not run the new native metadata
probe, restart or deploy until separate maintenance clearance.

## Rehearsal before deployment

On the development workstation with both repositories already available:

    bash scripts/quietmesh/placement-offline-accept.sh MCP_CHECKOUT REVIEWED_FULL_MCP_SHA

Use the exact reviewed full commit SHA from canonical GitHub main after merge
(or exact reviewed PR head for premerge verification). The helper does not
fetch or change either checkout, use credentials, reach any remote host,
install packages, or create a durable PVE path. It reads only six regular
Git blobs at the reviewed commit into a private disposable local temp
directory, runs the two stdlib unit-test modules, rejects missing or
nonregular tracked paths and cleans the temp. Python 3.12+ on workstation.
Results demonstrate offline compatibility, not host admission. Existing
CI covers actual repository suite; isolated wrapper does not replace it.

## Live gates, deferred

1. Storage QA terminal census reconciliation and explicit maintenance
   clearance; do not infer idle from PSI (latest user report 2.24%).
2. Verify current root-backed PVE filesystem and UUID, current mount
   namespace and root ownership/mode/capacity/inodes; independently review
   scoped site profile and pin. Proposed /srv/recovery/pve01 roles remain
   unprovisioned until owner approval. No new persistent /root or FAST state.
   Root/FAST/hot VM950 share backing NVMe; distinct filesystem budget is not
   physical independence.
3. Retain frozen legacy transaction lock inode, DB/WAL, scripts, receipts,
   provider references and current jobs. Local exact O_PATH-based metadata
   review is not a lock acquisition or migration. No relocation, symlink
   fallback, path guessing or recreation. Closed asset metadata aliases do
   not alter live Proxmox storage IDs.
4. Controller profile keeps /srv/apps releases and SD-backed /srv/storage/state
   services; OS-managed runtime state stays in place. Notification PR102's
   independent backup topology guard remains separate; no cursor reset,
   delivery rerun, consumer/producer cutover or state move.
5. Preserve exact eight FAST ISO and six current reference edges identified
   by storage QA; remaining noncurrent and other dependencies unresolved.
   Separate verified copy, reference rebind, restore/recovery proof, and
   explicit release. Root placement is not independent backup.
6. Review actual workload and shared locks, budget all roles on each FS,
   approve separate write plan and rollback, then verify result and real
   runtime/boot acceptance. The new offline modules do not authorize or
   execute these steps. Use standard site release process after approval.
