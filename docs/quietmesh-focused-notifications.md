# Focused notification policy (opt-in)

The sampled recovery feed is inventory/health, not execution progress.
The normal policy may report changes to counters, plan scopes and capacity
bands that do not describe a running operation. The focused policy suppresses
all such status messages; the observer, diagnostic data, durable explicit
event ledger, terminal cursor, actual operation progress and Gotify authority
remain separate.

| Observation | Focused result |
| --- | --- |
| Routine inventory changes, 0/0, headroom jitter | Silent |
| Continuous missing observations for 10 minutes | One warning |
| Fresh observations for 2 minutes after accepted warning | One recovery |
| Zero observed above-buffer headroom | One warning |
| At least 5 GiB above buffer after accepted warning | One recovery |
| Unknown capacity | No inferred recovery |

A poll gap over five minutes restarts unfinished debounce. Provider acceptance
latches incidents; retry remains bounded, with the existing sampled state
transaction and sender lock. A reversed incident discards its superseded
pending presentation; unknown capacity suspends rather than resets attempts.
Provider ambiguity can still cause duplicate delivery; no phone receipt is
inferred. Do not enable focused with legacy sampled pending work outstanding.
Do not roll back policy while focused pending work exists. Exhaustion stays
visible for operator review; no automatic rearm from unrelated counters.

## Production admission checklist

- Merge and CI first; no deployment merely from merging.
- Compare exact running controller release, platform checkout, installed files,
  unit settings and state filesystem UUID against reviewed deployment source.
  Do not fast-forward unrelated platform or producer work to deploy this change.
- Require storage-owner clearance for controller-only changes; leave PVE/PBS,
  source publications, lock identities, managed authority and credentials alone.
- Capture current read-only acceptance evidence and preserve the existing state.
  Require no sampled pending work; preferably no explicit pending work.
- Drain existing notification oneshots and use the existing notification
  playbook with the reviewed source and all loaded settings unchanged except
  `quietmesh_notify_policy=focused` and `quietmesh_notify_activate=false`.
  Restore the original timer activation state; run baseline acceptance.
- Observe natural timer cycles, focused diagnostics, terminal/progress cursor
  continuity and no increase in failed services. No synthetic phone delivery
  is required merely to verify suppression.
- On regression stop scoped rollout, preserve the state and return to reviewed
  previous package and settings only when pending work is settled. No state
  deletion, token changes, path migration, or producer cutover.

This is a production-compatible candidate, not a production deployment.
