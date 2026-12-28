# Placement and native endpoint acceptance
The controller placement review helper reports six fixed roles using metadata
only, after admission of the accepted SD evidence mount. It reads no receipt
content or service secrets, follows no final symlink, does not infer dependency
closure and creates nothing. Run as runner on the controller with the existing
admitted SD UUID, from an exact reviewed source archive:
```sh
python3 -IB scripts/quietmesh/controller-placement-review.py --state-uuid UUID
```
The existing controller evidence role and exact receipt copy helpers remain the
only copy-only migration path covered here. Prepare recovery-receipts only
after owner review, select the exact completed preflight name and digest, and
retain originals. An SD copy is not independent backup. Active runtime,
repository, notification state and configuration remain unchanged.

Native endpoint acceptance is a separate local per-profile MCP stdio probe
from the paired MCP source change. Begin on the development workstation;
never alter root privileges, Docker socket permissions or host ACLs. A
successful workstation canary does not accept PVE/PBS or other hosts.
Use the existing guarded native-stage/activation runbook only after explicit
storage-owner maintenance clearance and the proven cooperative lock/identity
contracts on both hosts. No new shared lock, no timer restart, migration,
or storage mutation is authorized by this review. The notification owner
retains encrypted checkpoint/backup custody and activation responsibilities.

### Completed recovery working-state custody

`controller-recovery-work-copy.py` reviews one completed COMPARE02 run using
its exact run ID and observed existing lock device/inode. Apply requires the
reviewed manifest SHA, an admitted private SD-backed recovery-work role and
the existing nonblocking exclusive lock. It copies only bounded named regular
files and verifies their bytes. An incomplete destination is not a valid
receipt: only the final COPIED.json marks a verified copy. No active path
changes, cleanup, backup declaration, or migration authority result. Coordinate
writer, rollout, and publisher cutover separately after storage clearance.
