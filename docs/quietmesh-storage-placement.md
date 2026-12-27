# QuietMesh placement and storage QA alignment

Forward policy for platform deployment, not a migration or service change.
Companion: MCP repository docs/storage-location-contract.md. Storage QA
context pinned 33ad2dca9695821509cc90b71bb778033bdf3901.

## Role-to-site mapping

| Logical role | Existing ARM controller | PVE forward proposal |
|---|---|---|
| sealed runtime | /srv/apps/quietmesh-mcp/releases/<SHA> | existing managed runner paths until coordinated retirement |
| durable state/control | /srv/storage/state/services/quietmesh-mcp (SD-backed) | root-backed /srv/recovery/pve01/control |
| evidence | existing protected service evidence and owner receipt locations | /srv/recovery/pve01/evidence |
| build/work | isolated /var/lib/quietmesh-build; /run and private temporary space | /srv/recovery/pve01/work (bounded); /run ephemeral |
| retained/engineering/library | separate approved site roots as needed | /srv/recovery/pve01/{retained,engineering,library} |
| notifications | existing /srv/storage/state/services/quietmesh-notify persistent roots | no native notification state migration |

The controller's SD state is intentionally a distinct mount. Do not
relocate it onto root just because PVE's new recovery roots are root-backed.
The current unit's mount dependency, credentials, service IDs, restart
policy, and root-owned releases stay unchanged. Preserve existing runner
home staging and operator receipts as legacy locations until reviewed;
future durable controller artifacts should be assigned an explicit service
role under its approved /srv layout, not a new permanent home path.
Current temporary archive/transfer and builder run paths are not permanent
recovery payloads; do not move them mid-build. Device-local portable installs
use an explicitly selected owner-writable profile root, not ARM host paths.

PVE policy: new durable custom recovery artifacts should not default to
/root or backup-fast; proposal /srv/recovery/pve01 is not provisioned by
this PR. Verify root-backed mount identity and absence of symlinks/nested
mounts/collisions, mode and owner, conservative free space/inodes and
workload/lock gate before creating any new root. Existing /srv/recovery-control,
legacy DB/WAL, scripts, exact recovery lock inode and all pinned evidence
remain untouched. Root and FAST plus hot VM950 share a single NVMe PV;
concurrent work is not free of contention.

## Separate deployment and migration gates

- Review-only changes may merge while census runs. Do not activate/reset
  controller services, native collectors, notification producers/consumers,
  storage mounts or reboot until appropriate maintenance clearance. A quiet
  snapshot or a successful CI build is not clearance.
- Storage QA owns any bounded concurrent host metadata worker and exact
  resumable legacy census. No duplicated scanner or job in QuietMesh.
- Notification sibling retains its own paired state, cursor/receipt identity,
  independent backup and boot evidence. No notification implementation or
  storage root change here.
- For new role placement, use a reviewed site profile and verify actual
  mount/backing device/capacity independently. Never automatically fall
  back to the underlying root directory of a missing state mount.
- For eventual cutover, record full dependency closure (including
  systemd/cron/fstab, open files/mount namespaces, noncurrent VM configs,
  SQLite plus WAL/journal, legacy absolute references), unknowns and
  owner. Keep sources until verified independent protection and separate
  release decision. No implicit symlink or recreated transaction lock.
- Existing PBS namespaces, ACL and credentials stay unchanged. Do not
  conflate local /srv taxonomy with PBS datastore namespace or place
  recovery state in its own backup repository recursively.

Future acceptance: explicit profile admission; placement proof; legacy/new
alias parity; cold restore and off-device bootstrap/key recovery; one
quiesced lock generation; rollback and controlled reboot. Host identity,
filesystem UUID and physical device must be rechecked at the time of any
actual change. The offline MCP artifact location resolver provides declared
history, not a live proof or permission to mutate. No deployment command
or automated migration is introduced by this document.
