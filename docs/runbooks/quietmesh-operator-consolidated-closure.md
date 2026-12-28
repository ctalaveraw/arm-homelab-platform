# QuietMesh consolidated closure wave

Maintenance release acf852ead7d5cc03e884d18c33318b74361d24ad and ARM
687f3dde5c46f2e62b208556d74143dc05910b5c were operator-accepted on 2026-12-28.
Both native collectors and the controller passed; managed Gotify sender
synthetic phone receipt passed. Do not replay deployments or legacy bounded
provider canaries. Storage owner retains independent STORAGE16 admission.

## Routine controller check
From the reviewed platform checkout on the controller, one command:
```sh
python3 scripts/quietmesh/operator-status.py
# Include redacted managed notification status when needed (one sudo):
sudo python3 scripts/quietmesh/operator-status.py --notifications
```
This checks the active release marker, ext4 state mount, fixed systemd units
and (optional) managed route/queue status. It does not send notifications,
restart anything, or prove a phone delivery or external MCP access. A running
or pending producer is not permission to mutate state. Use the independently
reviewed MCP operator CLI to inspect a registered portable device; the managed
gateway remains unchanged.

## /srv cutover gate — stage, do not activate during STORAGE16

The following existing roots are distinct custody roles:

- /srv/apps/quietmesh-mcp: currently correct sealed app releases; preserve.
- /srv/platform: infrastructure repository; preserve.
- /srv/storage/state/services/quietmesh-notify: already admitted sender state;
  preserve route authority, cursor, ledger and fences.
- /srv/storage/state/services/quietmesh-operator: private boot evidence,
  recovery receipts, remote endpoint registrations and completed-work copies;
  copies verified for exact selected cohorts, not a complete backup.
- /home/runner/.local/state/quietmesh-recovery: active worker authority,
  legacy lock dev45825 inode537217; do not recreate or move separately.
- /var/lib/quietmesh-terminal: canonical stream and journal producer;
  /var/lib/quietmesh-notification-source: eligible projection, stream and
  private progress. Both must be considered together with their consumers.
- /home/runner/manual02-terminal-id6d3t38.json: historical pinned input;
  preserve the old reference until import dependency is retired deliberately.
- PVE/PBS engineering releases already use admitted /srv roles. Existing
  storage producer locks have independent custody and remain untouched.

Run one read-only cross-repo review using exact *deployed* identities:
```sh
python3 scripts/quietmesh/controller-cutover-review.py \
  --platform 687f3dde5c46f2e62b208556d74143dc05910b5c \
  --release acf852ead7d5cc03e884d18c33318b74361d24ad
```
This scans selected exact platform Git refs and installed terminal module
parity. It deliberately does not claim complete dependency closure.
Use the existing controller-recovery-path-review.py and custody audit to
compare admitted SD roles and exact completed runs. Preserve all originals.

A cross-filesystem move cannot preserve the legacy lock inode. Do not use
mv, a new lock, a symlink substitution, or rsync of a live journal as a
cutover. The migration requires a single owner-approved maintenance window:
1. Storage and notification owners acknowledge all writer entrypoints stopped
   or fenced; pin old and candidate releases and rollback paths.
2. Enumerate active and rollback source dependencies including recovery-wave,
   rollout-storage, terminal/eligible/progress publishers, all cron/timer/manual
   entrypoints and sender consumers. Explicitly resolve dynamic paths.
3. Verify independent backup and restore, physical mount/UUID, capacities,
   owner/group/ACL, stream identity, journal digests, cursor/fence parity.
4. Stage copy into admitted role without overwriting, fsync, compare manifest.
   Publish no new authoritative state until every participant uses the same
   reviewed location and one cooperative lock domain. Retain old lock inode
   and old bytes; stale entrypoints must remain fenced.
5. Activate only in a new coordinated window. Verify exact recovery, managed
   sender continuity (no synthetic replay), source identity, restart and
   rollback before considering cleanup under separate owner authority.

This wave stages the evidence and the precise scope for the next cutover. It
does not authorize or implement a live path switch, does not create a lock,
and does not imply the active producer migration is complete.
