# Post-maintenance controller operator evidence placement

No action during the active boot window. Complete the before/after comparison,
independent connector/phone/backup checks and storage-owner handoff first.
The boot helper remains in its exact existing staged directory until then.

Proposed role: /srv/storage/state/services/quietmesh-operator/boot-evidence.
Provision only after checking the actual SD filesystem UUID, mount,
capacity, parent ownership and absence of symlinks/nested mounts; the
dedicated receipt directory must already exist, be runner-owned 0700,
with no group/other writable ancestors. Do not use service-writable state
or fall back to root when the state SD is absent.

As runner, after separate maintenance closure and placement approval:

    python3 -IB scripts/quietmesh/controller-evidence-copy.py \
      --source "$HOME/.local/state/quietmesh-boot-evidence/boot.EXACT" \
      --state-uuid REVIEWED_STATE_UUID --maintenance-closed

The helper admits the exact private source and destination, verifies the
original boot helper digest, reruns its comparison (not a reboot or an
external proof), copies the three fixed artifacts plus comparison into a
new exclusive directory, rereads and hashes all outputs, and publishes
COPIED.json last. Failure leaves the source alone and may retain partial
destination for inspection. No implicit retry, deletion, service access,
migration of active state, or assertion of independent backup. Reconcile
an existing optional comparison receipt separately; originals remain.
Keep legacy paths until verified independent backup and explicit cleanup
approval. The flag expresses the operator's decision, not an independently
verified maintenance admission. No host acceptance has been performed.
