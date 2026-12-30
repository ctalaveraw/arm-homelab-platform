# Gateway-only promotion (existing sealed ARM releases)

Use only after storage and notification owners clear a gateway restart. This
does not run the full Ansible prepare/deploy playbook, install a runtime helper,
publish terminal data, change credentials or add notification/device markers.

First reconcile the installed runtime helper to a reviewed Git blob. Independently
record its SHA256 and the exact installed base unit SHA256. The helper does not
establish provenance simply by accepting operator-supplied SHA256 pins. Review
any mismatched runtime separately. A sealed candidate receipt must match the
reviewed release commit and archive SHA256. Foreign systemd drop-ins, pending
daemon reload or an unexpected active release are holds, not changes to repair.

    sudo python3 -B scripts/quietmesh/gateway-only.py plan \
      --previous OLD40 --candidate NEW40 --archive-sha256 ARCHIVE64 \
      --unit-sha256 UNIT64 --runtime-sha256 RUNTIME64

The plan does not write. After fresh explicit maintenance clearance, use the
same exact pins with mode `apply` and `--confirm GATEWAY-ONLY-MAINTENANCE`.
The only persistent change is one dedicated systemd release environment
override; the base unit and previous sealed release remain intact. The gateway
restarts once; the existing start/ready checks and local active release are
required. A failed candidate triggers rollback of only the exact created
override and an attempt to restore the previous gateway. A rollback failure
holds for operator recovery, not an automatic retry. This is a first override
and rollback path, not a general replacement for later release transitions.

A repeated admitted apply does not restart if the candidate is already active.
Use `rollback` with the same pins and confirmation to remove only the exact
override and restore the original release binding. No foreign override is
removed. The existing full Ansible deployment must not run concurrently, and
future base-unit edits must explicitly reconcile the override first.

Check actual external MCP catalog and approved read-only canary independently
after successful local selection. The receipt is not external acceptance or
authority to enable provider markers. No producer, state migration, storage
release, or notification delivery is implied.
