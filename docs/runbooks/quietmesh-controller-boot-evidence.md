# Controller boot continuity receipts

This explicit operator helper is read-only. It does not reboot, start or stop
units, send notifications, grant credentials, change recovery state, or
authorize storage resume. It captures selected hashes and counters, not
notification bodies, tokens, destinations, or raw configuration. The operator
owns private receipt custody and independent backup. A receipt is local
evidence, not attestation against a compromised controller.

Prerequisites: reviewed installed gateway and managed Gotify route, confirmed
phone receipt, fresh independent paired/full backup, settled notification
queues, and separate current storage maintenance approval (including no
controller-resident recovery job). Use an exact reviewed checkout and host.
Do not install a new release or change route authority between samples.

Save a private before receipt as runner, with explicit current pins:

```bash
umask 077
mkdir -p ~/.local/state/quietmesh-boot-evidence
test ! -e ~/.local/state/quietmesh-boot-evidence/before.json
sudo /usr/bin/python3 -IB scripts/quietmesh/controller-boot-acceptance.py capture \
  --release REVIEWED_MCP_SHA --platform REVIEWED_ARM_SHA --mount-uuid REVIEWED_STATE_UUID \
  > ~/.local/state/quietmesh-boot-evidence/before.json
```

Use a new private directory per maintenance window. Check exit status before
reboot consideration. Perform the separately approved controller-only reboot
with console access. Allow ordinary timers to run naturally; do not start
services to manufacture boot evidence. Capture after using the same arguments
and a distinct after.json. If an oneshot is still running, wait for its natural
exit. A failed or partial receipt is not proof; do not reboot again on a HOLD.
Compare from a nonroot shell:

```bash
python3 -IB scripts/quietmesh/controller-boot-acceptance.py compare \
  ~/.local/state/quietmesh-boot-evidence/before.json \
  ~/.local/state/quietmesh-boot-evidence/after.json
```

The helper checks active/enabled gateway and timers, positive current-boot
timer/oneshot timestamps, successful oneshots, exact host/release/platform/mount,
unchanged managed route digest/generation, no regression of selected counters,
settled queue, and sample freshness (five minutes). Nonatomic reads are
not a distributed lock. This is intentionally conservative; a legitimate
counter retirement or pending event requires separate reconciliation. The
controller's native systemd property and managed-route JSON contract must be
verified on the actual target. No restart evidence can prove an external
connector recovered: verify the exact external catalog and live scoped
queries independently, inspect the notification thread's post-boot evidence,
and obtain explicit fresh storage admission before resuming. No automatic
phone test or replay of previously accepted events.
