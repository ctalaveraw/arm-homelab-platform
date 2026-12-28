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
exact PR119 merged boot helper digest (0c4c0dca7c206a929b4027600671ef9d84a172976ea69b30d414f3ab80216229), reruns its comparison against captured bytes, not reopened source paths (not a reboot or an
external proof), copies the three fixed artifacts plus comparison into a
new exclusive directory, rereads and hashes all outputs, and publishes
COPIED.json last. Failure leaves the source alone and may retain partial
destination for inspection. No implicit retry, deletion, service access,
migration of active state, or assertion of independent backup. An existing optional comparison receipt must match the newly computed result; originals remain.
Keep legacy paths until verified independent backup and explicit cleanup
approval. The flag expresses the operator's decision, not an independently
verified maintenance admission. No host acceptance has been performed.

The approved helper pin is separate from the deployed platform pin. A later helper
change must update the exact pin and positive comparison fixture in the same PR.
Only the ext4 state mount is admitted; autofs is not a second state filesystem.
