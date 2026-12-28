# Operator receipt placement, not active-state migration

Use the existing private SD role preparation with the admitted state UUID.
The operator explicitly selects exact completed preflight receipts and SHA256
pins; no recursive historical scan or automatic admission. The new
controller-receipt-cohort.py helper reviews all selected receipts and destination
collisions before any copy. Run without --apply first, then repeat the exact
cohort with --apply only after review. Each receipt is independently copied and
read back; a late hold reports the already-copied subset and retains originals.
This is not an atomic transaction or independent backup. Never delete originals
or migrate active runtime, notification state, repository or OS configuration
on this evidence. The persistent workstation endpoint uses its own site-approved
/srv release/profile paths, not the controller's active state SD role.
