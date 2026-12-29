# Focused production policy — narrow controller rollout

This is site integration only. The portable storage publisher and separate
dev fixture remain in mcp-control-plane-infra. Existing storage operations
continue; do not deploy a new storage publisher or change PVE/PBS.

The last recorded installed ARM baseline is
`687f3dde5c46f2e62b208556d74143dc05910b5c`. The focused runtime target is
merged PR #142, `1d97c60093233eca0c02d5784f129018c249a5b6`.
The helper holds on any installed baseline mismatch rather than guessing.
It checks all installed notification dependencies against the two immutable
pins. It only installs the three changed runtime modules and adjusts the
existing sender command from normal to focused, preserving its profile,
cadence and milestone; no checkout advancement, sample service changes,
provider, authority, ledger, credentials, producer or gateway deployment.

After merging this helper, extract only this file from its exact reviewed
commit (or an exact pinned merge commit) using the ordinary runner checkout.
Run it as root with no arguments for a read-only review. Review the file
hashes, route authority, cursor, fence and accepted count. If baseline is
different, stop and reconcile, do not bypass the guard. Coordinate with
parent and storage owners; no competing notification deployment or sender
invocation during application.

Apply the same helper with `--apply-reviewed FULL_REVIEW_SHA256` only after
explicit scope admission. It stops only the sender timer, waits for natural
sender completion, rechecks the same plan, atomically replaces individual
files, reloads systemd, and checks loaded policy and continuity before
resuming the timer. On pre-resume failure it restores changed files and
the original unit, then resumes the timer if restoration succeeds. There
is no synchronous delivery. If rollback itself fails, keep the timer
stopped and reconcile exact installed parity. A process/power interruption
during this multi-file rollout likewise requires parity reconciliation, not
an assumed automatic rollback.

Observe at least two natural sender cycles and verify service status,
managed route, cursor and pending/exhausted queue counts. No synthetic
phone ping is needed merely to prove quiet operation. Focused policy
suppresses routine sampled inventory; sustained observer outages and
capacity transitions remain meaningful. Explicit terminal and authenticated
operation progress are separate paths. Do not claim live storage producer
acceptance from this policy change alone.
