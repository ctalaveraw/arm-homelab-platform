# Notification observation surface for MCP

The delivery plane stays independent. The optional publisher reads the existing
sender's private SQLite metadata in a short read-only transaction and publishes
a strict v1 snapshot to volatile /run/quietmesh-notification-view/snapshot.json.
The gateway receives only the allowlisted snapshot. No new sender lock, queue,
credential grant, producer, network call, event emission or delivery is introduced.

The existing notify user runs the publisher with the MCP group as its primary
group and the notify group as supplementary. Systemd owns the volatile directory
(mode 0750); the atomic snapshot is mode 0640. The existing gateway identity
does not gain membership in quietmesh-notify or access to the private sender
database. Systemd denies network, credential paths, and writes to the sender.
There is no durable notification state migration.

The view contains the entire bounded retained explicit ledger (up to 8192
metadata rows), exact event UUIDs, provider-acceptance timestamps, attempts and
retry scheduling; no message bodies, arbitrary application identifiers,
credentials, origins, headers, evidence paths or raw records. Also reports
sample freshness/pending/exhausted status, progress/fence counts, known recovery
terminal cursor, number of configured sources, fixed timer/service properties,
reported route generation/provider and local archive entry counts. Archive counts
are not content verification or independent backup proof. The route is the
validated reported authority document, not root-pin or credential verification.
Service Result is a reported property, not proof an invocation occurred this boot.
Cross-section collection is not atomic. A held/uninitialized ledger is not an
empty successful ledger. Provider acceptance is not phone acknowledgment.

## One coordinated rollout (after separate maintenance clearance)

Review and merge both the ARM publisher and MCP gateway PRs. Do not start the
publisher or deploy the gateway during active storage recovery merely for this
feature. Stage at the reviewed ARM pin using the existing controller checkout:

    ansible-playbook -K ansible/playbooks/quietmesh-notify-view.yml

Only during the parent's admitted gateway release wave, explicitly opt in:

    ansible-playbook -K ansible/playbooks/quietmesh-notify-view.yml -e quietmesh_notify_view_activate=true

This starts the independent publisher and timer and places the fixed root-owned
catalog opt-in marker. It does not restart the MCP gateway, sample/send timers
or producers. The marker takes effect on the next unified gateway process start;
coordinate a single reviewed gateway rollout, not a separate restart. Prior
gateway releases ignore the marker. The snapshot is regenerated after reboot.

Inspect without creating a phone notification:

    systemctl show quietmesh-notify-view.service -p Result -p ExecMainStatus
    systemctl is-active quietmesh-notify-view.timer
    sudo -u quietmesh-mcp test -r /run/quietmesh-notification-view/snapshot.json

Use the parent's protocol client to list the unified catalog: expect existing 18
plus exactly three notification tools (or additive parent-approved catalog
changes). Query health, page ledger with snapshot ID, look up an already
accepted event UUID; compare counts with existing sender inspection but allow
normal concurrent advancement. A gateway restart/connector refresh is a separate
owner-controlled action. Direct ChatGPT discovery/calls are the final acceptance,
not a local fixture or green service alone. No synthetic delivery is required.

Rollback if necessary: stop/disable only the view timer and service, retain the
live sender, remove only the explicit marker after owner review, and use the
parent's reviewed gateway rollback or next normal process start. Stopped view
with marker retained reports stale/unavailable, not zero. No database reset,
credential rotation, provider fallback, or /srv migration.

Controller, EliteBook and OpenWrt native capabilities use the parent operator
registry/router and persistent endpoint acceptance. Do not add direct SSH,
root listeners, socket permissions or alternate device discovery here.
