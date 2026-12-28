# Reviewed notification PBS backup and readback

This optional workstation helper depends on the full checkpoint and encrypted
credential custody package from ARM PR 122. It does not belong to the live
notification sender, and it installs no service, timer or credential.

**Storage QA hold:** do not contact PBS with this helper until the storage
owner approves the exact writable datastore, namespace, group, authentication,
rate and time window. Never use the recovery vault or a protected recovery
namespace. The helper rejects `vault-01` by name; that is not a substitute
for checking the actual datastore identity and permissions. Do not create a
namespace, change ACLs, prune, forget, modify protection or run verification
jobs while recovery is active.

## Offline preparation

Use the reviewed source on the EliteBook, Python 3.11 or newer and a privately
held age identity. Complete the PR 122 local package rehearsal first. Keep
the age identity and the separate PBS encryption key outside the package,
with independently recoverable owner custody. Do not put them in Git or
send them to the controller. The package contains the full checkpoint,
encrypted credential capsule and receipt, not the private keys.

Use a canonical private (0700) workstation run directory. Retain this same
directory across attempts; the exclusive receipt marker is local to it.
Use the installed native PBS client and verify its version/options with
local help before approval. Configure approved noninteractive scoped PBS
authentication, trusted TLS and key unlock privately, not in command
arguments or Git. No endpoint is contacted by the plan command.

```bash
umask 077
python3 -IB scripts/quietmesh/notification_pbs_cycle.py plan \
  "$PACKAGE" "$RECEIPT_SHA256" "$AGE_IDENTITY" \
  "$PBS_REPOSITORY" "$PBS_NAMESPACE" "$BACKUP_ID" \
  "$PBS_KEYFILE" 2 "$PRIVATE_RUN_DIRECTORY" > "$PRIVATE_PLAN"
sha256sum "$PRIVATE_PLAN"
```

Review the private plan and retain its exact digest. It binds the checkpoint,
receipt, authority, destination, snapshot timestamp, key file digest and
1–16 MiB/s rate ceiling. Plan expires in ten minutes. A new plan does not
override an existing receipt-scoped run marker.

## Future approved one-shot execution

Only when separate storage-owner clearance has been granted for that exact
plan and the workstation package is independently accepted:

```bash
python3 -IB scripts/quietmesh/notification_pbs_cycle.py execute \
  "$PRIVATE_PLAN" "$PLAN_SHA256" "$AGE_IDENTITY" --storage-owner-approved
```

The helper revalidates the package and plan, durably records an attempt
before network I/O, uploads one encrypted host snapshot, restores that
exact snapshot into new private scratch, then rehearses the restored
checkpoint and encrypted credential capsule. No production restore,
notification delivery, pruning or server protection changes are attempted.
No raw client output or secret values are printed. A timeout, disconnect
or other failure is an uncertain result: preserve and review the marker
and exact snapshot with the storage owner before deciding anything further.
Never remove the marker to force a retry.

A successful readback is not proof of server retention/protection; review
that separately. A receipt is not permission to restore production.
Only after the first approved live round trip and retention acceptance
should recurring GitOps scheduling be designed/enabled. The existing
notification runtime and provider generation remain unchanged.
