# Consolidated native activation and controller evidence placement

This review does not reopen the closed controller maintenance window.
Storage QA owns the active 19-LV qualification. No native stage, timer stop,
reboot, recovery mutation or path migration while that work is active.
A separate maintenance clearance is required. Do not use the old /root
backup rollout or replace the legacy transaction lock.

## Workstation acceptance

Use portable-capability-acceptance.sh on an explicitly reviewed merged MCP
SHA. This wave includes the PVE managed read bridge and local unit binding
suite, without changing the installed 18-tool gateway. See the MCP
portable-native-bindings documentation. New CLI endpoint acceptance
is separate from real existing connector responses.

## PVE activation after storage QA clearance

The existing native-release-stage.py must have produced and verified all
eleven artifacts under /srv/recovery/pve01/engineering. Transfer the
reviewed activation helper and its exact matching stage helper into a
trusted root-owned ephemeral directory and verify both hashes. Collect the
current root UUID, exact installed collector SHA256, and inventory lock inode
as fresh evidence (not from an old snapshot):

    sudo findmnt -n -o UUID /
    sudo sha256sum /usr/local/libexec/quietmesh-observe.py
    sudo stat -c '%d %i' /root/storage-evidence/pve01/native-ingestion/NATIVE05/transaction.lock /srv/recovery/pve01/evidence/host-inventory/inventory.lock

The transaction lock inode is independently pinned by storage QA as
1608456. Do not recreate either lock or the existing observer upgrade lock.
The new helper holds all three existing locks through review/activation.
Its root UUID, hostname, full staged release, manifest digest and prior
collector digest must all match. Run the following first with --review-only
and only after storage QA explicitly clears the maintenance window:

    sudo python3 -IB native-observer-activate.py \
      --expected-host VERIFIED_PVE_HOST --root-uuid VERIFIED_ROOT_UUID \
      --revision VERIFIED_MCP_SHA --manifest-sha256 VERIFIED_MANIFEST_SHA \
      --prior-sha256 VERIFIED_INSTALLED_COLLECTOR_SHA \
      --transaction-inode 1608456 --inventory-inode VERIFIED_INODE \
      --owner-maintenance-confirmed --review-only

The flag is the operator's explicit confirmation, not a storage pause
certificate. Locks are acquired nonblocking and revalidated on each run.
Successful preflight does not reserve the window after it exits. With fresh
owner clearance, rerun without --review-only to activate the collector only.
The original collector and snapshot are retained under an exclusive /srv
engineering rollback directory. Existing timer/unit policy and LVM opt-in
are not rewritten. Prior successful sections, fresh snapshot and installed
digest must pass; failures attempt rollback and report HOLD, including
critical rollback failure. Independent MCP acceptance follows.

PBS activation remains held: the independent PBS maintenance/lock contract
has not been supplied. Do not reuse PVE's locks on PBS. The existing full
native artifact staging helper supports PBS review only. The new activation
helper is not a recovery runner or authorization to remove LVs.

## Controller completed boot evidence: copy, not move

This is independent of PVE qualification, and does not touch notification
or active MCP data. After owner placement approval, run on the controller
from a reviewed platform checkout. The role helper checks actual SD UUID,
private owner and parent custody before any creation. Existing directories
are never modified to force acceptance.

    sudo python3 -IB scripts/quietmesh/controller-evidence-role.py \
      --state-uuid VERIFIED_SD_UUID

If it reports missing_role, and the owner approves the new private role,
repeat with --apply. Then as runner use the existing
controller-evidence-copy.py with the same UUID, original evidence directory
and --maintenance-closed. Retain the original and validate COPIED.json.
This is not an independent backup or cleanup authorization. Active state,
credentials, receipt journals, recovery locks, service paths and old
absolute references are not migrated. Those require a quiesced dependency
and custody manifest and separate cutover authorization.
