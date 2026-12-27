# QuietMesh notification storage placement and migration boundary

This is a forward policy and read-only review, not an authorization to
move existing state, change providers, mount filesystems, deploy, or reboot.
PVE storage ownership remains separate from the notification controller.

## Recenter by host and lifecycle

- **New PVE recovery control, evidence, work, retained, engineering, library:** storage owner's
  proposed root-backed /srv/recovery/pve01 subtrees; exact admission and approval required.
- **Existing PVE recovery reports, scripts and lock:** pinned legacy paths; no implicit relocation,
  compatibility symlink or lock recreation.
- **PVE /srv/backup/fast and other registered storage:** provider-only, not a new permanent
  control/evidence location; no detach or repurpose.
- **Controller notification sender:** existing /srv/storage/state/services/quietmesh-notify/sender;
  live DBs, locks and paired archives remain pinned.
- **Controller owner approvals:** existing /etc/quietmesh-notify; root-controlled service configuration.
- **Controller producer journal and eligible publication:** existing /var/lib/quietmesh-terminal and
  /var/lib/quietmesh-notification-source; service-owned state, not PVE recovery files.
- **Controller installed code:** existing /usr/local/libexec and /usr/local/lib/quietmesh-terminal;
  managed by GitOps.
- **Independent backup:** deliberately approved mounted filesystem under /mnt or /srv/backup on
  controller only, private checkpoint namespace.
- **Independent review workstation:** owner-approved private storage, protected pair and evidence
  copies; not automatically a mounted periodic target.

The PVE proposal is not a controller relocation plan. OS/package-managed
paths, runtime directories, private credentials and active state remain
where their owners require. New controller work follows the existing
controller service/state contract; new PVE notification-related recovery
artifact producers must use the reviewed PVE /srv policy. No new durable
PVE /root or FAST paths by default. Preserve already-running legacy tools
and checkpoints without creating a parallel lock domain.

## Current read-only review

After the reviewed audit-only install and appropriate maintenance clearance:

    sudo /usr/bin/python3 -IB \
      /usr/local/libexec/notification_operational_evidence.py layout-review

The helper checks the declared controller paths only, records actual
mount, filesystem UUID and visible backing leaf count. Unknown, symlinked,
missing or unsupported paths report hold_unresolved. It never walks
arbitrary directories or reads event bodies, private credentials or
storage payloads. It does not discover all consumers, grant migration
authority, or assert the host is idle.

For the long-term independent backup, use the existing target-review
command before configuring units. The guard now enforces disjoint visible
block ancestry against the root filesystem, sender, approval, terminal
journal and eligible producer roots. Linux sysfs partition parents and
all device-mapper/MD slave edges are followed, with bounded traversal and
cycle rejection. Shared observed block/device or WWID identities hold.
Distinct filesystem UUIDs and device numbers are insufficient: two LVs
or partitions can share a PV or disk. Unknown or virtual backing,
multi-device filesystem types not explicitly supported, missing identity
and ambiguous topology hold. Current supported local block filesystem
types are ext4 and XFS. Network/off-host backup adapters are future
separate contracts, not a silent fallback.

A pass means disjoint **visible local block ancestry** only, not
independent hardware enclosure, controller, power, network, virtual disk,
or site failure domains. Owner must still approve actual isolation and
encryption/custody. The already verified EliteBook pair remains valid
owner-reported independent copy; it is not a full producer/approval
checkpoint. The new guard also runs before checkpoint publication.
No automatic mount, formatting, pruning, restore or source release.

## Future path changes: admission and compatibility

- Use stable event, operation, correlation, receipt and source stream
  identities independent of a file path. A relocated receipt must remain
  byte-identical, with original identity and location retained.
- Keep a reviewed, append-only origin/current-location alias record for
  closed artifacts. Parent owns the portable asset resolver contract;
  the notification consumer will use its validated evidence references,
  not infer identity from basename or replace historical paths.
- Keep event IDs, source cursors, activation cutoffs, immutable accepted
  receipts, progress fences, retries and related paired databases
  unchanged unless a separately approved migration establishes equality.
- Inventory exact dependency edges, including unit working directories,
  credentials, state mounts, SQLite sidecars, lock identities and
  producer/consumer configuration. Unknown references hold. No automatic
  symlink redirection, database copying while live, replay or historical
  rewriting. No lock inode split across old/new locations.
- Before any coordinated migration, require source and destination mount
  identity, conservative capacity/inodes, complete reference closure,
  explicit quiescence of all shared actors, verified consistent paired
  backup and disposable restore/reconciliation, owner approval and
  rollback. Publish and switch one reviewed generation, not individual
  independent changes. Retain source until exact release authorization.
- PVE NAS/FAST census and storage recovery continue under the storage
  owner's bounded gates. This work does not introduce a concurrent
  filesystem walk, transfer, HBA read, source write, provider change or
  deployment. Standalone tests use isolated fixtures.

## Acceptance priorities

Keep the accepted MANUAL02 fence and independent pair evidence. Complete
a real supported post-cutoff progress/terminal notification and later
read-only replay audit when it occurs, then paired full backup and
controller reboot evidence in an explicit idle window. No manufactured
recovery event and no migration solely to satisfy a path naming policy.
