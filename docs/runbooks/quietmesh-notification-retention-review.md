# Notification checkpoint holds and PBS retention review

## Checkpoint diagnostics

A failed stage-transfer is not a failure of age unless the separate seal
command actually ran. Preserve owner identity and existing artifacts.
Run the reviewed backup helper as root with the exact state mount UUID:

    sudo /usr/bin/python3 -IB /usr/local/libexec/notification_recovery_backup.py \
      stage-preflight "$REVIEWED_STATE_UUID"

The preflight validates controller/mount identity, canonical state paths,
reserve and the transfer destination. It creates no directory or lock, and
does not call the sender or provider. A nonempty staging directory is a HOLD.
It is not proof that the next capture will succeed. After owner admission,
the existing stage-transfer command can attempt one capture. A fixed
`phase` and `category` receipt identifies the failed gate without dumping
exceptions, arguments, paths, journal rows or credential values. A busy,
stale or uncaught-up cursor is not permission to bypass guards or restart a
service. Only evidence-based repair or a separately admitted retry.

## Future offline PBS retention and GitOps admission

This tool never contacts PBS. Use only after a successful approved one-shot
PBS cycle and disposable exact snapshot readback. The recovery vault remains
excluded; no datastore or namespace is created. No retention, protection,
prune, timer, release or restoration is authorized.

Inputs are four separate canonical JSON files, each owned by the workstation
operator, mode 0600 or 0400, no symlink or hardlink, and separately pinned
SHA256. Canonical JSON is sorted, compact and newline-terminated (Python
`notification_pbs_cycle.encoded`).

- The exact approved cycle plan and final cycle state.json receipt.
- An owner-attested observation of the exact dedicated writable group, not
  an automatically retrieved or trusted server report. Schema
  `quietmesh.notification.pbs-owner-observation.v1`: keys `schema`,
  `repository`, `namespace`, `backup_id`, `observed_at` (UTC epoch seconds),
  `attestation` equal to `owner_observed_exact_group`, and `snapshots`.
  Each row has `snapshot` (exact host/group/UTC timestamp), `protected`
  (boolean), `verification` (verified, failed or unknown), and
  `verified_at` (UTC epoch seconds for verified, otherwise null). Only
  independently reviewed owner-observed data may be normalized into this
  format. Do not manufacture protection or verification evidence from a
  successful client backup.
- Explicit proposed retention policy, schema
  `quietmesh.notification.pbs-retention-policy.v1`, keys `schema`,
  `keep_last`, `keep_daily`, `keep_weekly` (each 1–64),
  `min_protected_verified` (1–keep_last), and `max_backup_age_seconds`
  (3600–2592000). No default numbers or current target are selected.

    python3 -IB scripts/quietmesh/notification_pbs_retention.py \
      "$PLAN" "$PLAN_SHA256" "$CYCLE_RECEIPT" "$CYCLE_RECEIPT_SHA256" \
      "$OBSERVATION" "$OBSERVATION_SHA256" "$POLICY" "$POLICY_SHA256"

Review holds on wrong group, stale observations (>1 hour), duplicate
snapshots, missing exact readback snapshot, failed/unknown verification,
insufficient protected verified floor, or an old readback. Passing means
the supplied observations and proposal are coherent with a prior rehearsed
backup. It is **not** independent server-side evidence, protection,
retention activation or permission to prune. No deletion set is emitted.

Future GitOps enablement requires separate storage-owner admission of target
identity/ACLs, encryption keys and independent recovery copy, server-side
protection/verification and retention capacity, a bounded schedule and
pressure policy, and operator-reviewed failure/disable behavior. The
existing controller runtime and backup timer remain unchanged. Keep plan,
receipt, policy evidence, raw inventory and keys private; Git may store
reviewed code and redacted status only.
