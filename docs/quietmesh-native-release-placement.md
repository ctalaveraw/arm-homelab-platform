# Native release staging on admitted engineering storage

This is a new opt-in staging lane, not an automatic rollout or migration.
Current merged controller baseline is independent of this helper. Do not
modify the old native artifacts or bypass its gateway-only comparison just
to deploy a newer portable capability registry.

## Admission

Use a separately approved, clean storage pause (census checkpoint is
sufficient when both original locks are free, the source is unmounted,
and the exact receipt is reconciled). Refresh admission before any
actual native change. Keep old runner paths, locks, live observer and
PBS authorization unchanged. Require an already provisioned root-owned
engineering directory, actual root filesystem UUID and host identity;
PVE forward role is /srv/recovery/pve01/engineering, PBS requires its
own explicitly approved /srv/recovery/pbs01/engineering role. Do not
create either on an unreviewed mount or fall back to /root.

## Artifact staging

From the independently verified sealed MCP release, take only the
fixed names allowed by native-release-stage.py. Generate a JSON manifest
with exactly revision (40-hex reviewed commit) and files (flat map
of approved basenames to SHA256). Independently retain manifest SHA256.
Transfer to a new root-owned private /run/quietmesh-native-* directory
on the exact target; do not use a durable root home directory. Review
source ownership and permissions before running. This helper never
creates the role root, writes a service, or changes credentials.

    sudo python3 -B native-release-stage.py \
      --source /run/quietmesh-native-EXACT \
      --destination /srv/recovery/pve01/engineering \
      --manifest-sha256 REVIEWED_64_HEX \
      --root-uuid REVIEWED_ROOT_UUID \
      --expected-host REVIEWED_HOSTNAME --role pve01

The exact existing role and all path components must be root-owned and
non-writable by other users, no symlinks. Verify same actual mount ID and
UUID as root, no nested mounts, ext4/xfs read-write and 40 GiB + 1024
inode floors. Source files must be root-owned regular single-link files
and bounded. A new exclusive revision directory receives verified
files and a final STAGED marker. A partial directory is retained on
failure for inspection; no implicit overwrite/retry or removal.
This is not an independent backup or proof that storage locks remain
free. Stage receipt explicitly says activated=false.

## Activation remains a separate approval

The currently installed upgrade-host-observer helper still writes
rollback files to /root, so do not invoke the old full native rollout
after a gateway-only byte hold. A future activation adapter must use
admitted rollback placement, retain the actual prior collector and
timer state, independently verify snapshot/section parity, and roll
back the collector on failure. It must not change credentials or LVM
policy as an implicit effect. Only the owner approves this lane;
no PVE/PBS reboot, recovery operation, provider switching or
storage relocation follows from successful staging.

## Full-stage review before activation

After staging all eleven artifacts, rerun the same helper with
`--verify-revision REVIEWED_40_HEX` instead of `--source`. It rechecks
host/role, actual root mount and free space, manifest pin, exact artifact
set and each digest, and the durable STAGED marker. Partial stages remain
valid for inspection but cannot produce a full-stage review receipt.
Retain the bounded JSON separately for each host. This is a read-only
precondition, not a rollout authorization: placement-aware service
activation, rollback, installed parity and cross-host orchestration
remain separate. Do not use the legacy /root rollout as a fallback.
