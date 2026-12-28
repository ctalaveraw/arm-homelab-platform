# Managed notification route activation

**Separate from baseline maintenance.** Install and accept the existing Gotify
path first. This runbook requires the controller owner and explicit approved
route action, fresh authenticated terminal/progress producer, no eligible
progress scopes, empty unsettled explicit/sampled/progress state, a current
verified independent paired/full backup, and no competing operator producers.
Never run to work around a maintenance, producer, credential or queue HOLD.

The unchanged sender unit selects legacy Gotify only when BOTH
`/etc/quietmesh-notify/route-control.json` and sender/provider-authority.json
are absent and no staged authority publication remains. Any partial state,
bad ownership, mismatched pin, credential digest mismatch, malformed config
or legacy pending status holds before ingest/dispatch. There is no fallback.
Loss or privileged deletion of both state and control is not detectable by
this local mechanism; independent checkpoint and root-control custody remain
required. Core event, cursor, fence and lock identities are unchanged.

## Baseline installation (no managed activation)

After the parent MCP baseline has passed and exact reviewed notification
revision is selected, deploy existing notification and backup playbooks.
Read-only inspect the production sender selection:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py route-inventory

Expected before first managed adoption: legacy_gotify, managed=false,
credential_verified=false. This is not a canary. If busy, wait for the
ordinary timer cycle once; do not kill it.

## Separate approved managed adoption

Start with the *same* Gotify destination and existing token. Never copy the
token to the workstation, Git, command-line or review document. The root
provisioner reads the existing origin and token bytes under the root-owned
credential directory, validates the exact existing Gotify origin during
generation-one grant, and places only the credential hash/slot/revision
mapping in root:quietmesh-notify mode 0640 control. The application token
is still injected by systemd; exact raw bytes are hashed (one final LF is
permitted but not sent). No secret value is returned.

Controller systemd may present root-owned runtime credential directories as
0550 and files as 0440, with access granted to the dedicated service group
or an exact named-user POSIX ACL (the group mode bits then represent the ACL
mask). The sender accepts this read-only layout only at its exact runtime
credential path, checking the open inode's access ACL when present. The
root provisioning reader still rejects group access. Do not chmod, chown,
copy or replace managed credentials to work around a sender HOLD. If a
synthetic event is already queued, fix the reader and resume the existing
sender once; do not queue another test or republish the route authority.

Create a private operator directory, using the actual current Gotify origin
in a reviewed local JSON file (not a chat transcript). The request format:

    {"target":{"schema":"quietmesh.notification.route.v1","generation":1,"provider":"gotify","destination":{"url":"REVIEWED_EXISTING_ORIGIN"},"credential":{"ref":"gotify","revision":"v1"}},"prior":null}

Call the private file request.json and set private mode 0600. Do not invent
an origin or read it into the conversation. No token field.

After the separate approval and backup, stop the send timer, wait until the
sender and canary have naturally exited, leave the sampler and producers'
normal read-only observation running, and verify no competing event writer.
Do not stop or reset databases. Execute only foreground commands:

    sudo systemctl stop quietmesh-notify-send.timer
    systemctl show quietmesh-notify-send.service -p ActiveState
    systemctl show quietmesh-notify-canary.service -p ActiveState

If either is active, wait; no force kill. Use the private directory:

    umask 077
    PROGRAM=/usr/local/libexec/quietmesh-recovery-notify.py
    sudo -u quietmesh-notify /usr/bin/python3 -IB "$PROGRAM" route-review < request.json > review.json
    python3 -c 'import json; r=json.load(open("request.json")); r.update(review=json.load(open("review.json"))); json.dump(r,open("apply.json","w"))'
    python3 -c 'import json; r=json.load(open("apply.json")); json.dump({"target":r["target"],"review":r["review"],"slot":"token"},open("grant.json","w"))'

Review the exact plan/target, independent current state and expected action.
Within the five-minute review window, with separate owner approval:

    sudo /usr/bin/python3 -IB /usr/local/libexec/notification_route_provision.py grant < grant.json
    sudo -u quietmesh-notify /usr/bin/python3 -IB "$PROGRAM" route-apply < apply.json

Authority publication is not activation: the root grant still pins the old
head (or null on first adoption), so any sender start would hold. Independently
review the returned full authority digest and record it in private custody.
Then explicitly promote THAT digest (never guess or auto-adopt a head):

    sudo /usr/bin/python3 -IB /usr/local/libexec/notification_route_provision.py promote REVIEWED_AUTHORITY_SHA256
    sudo -u quietmesh-notify /usr/bin/python3 -IB "$PROGRAM" route-inventory

Expected managed_pin_matched and exact route/generation. The pin publication
is atomic, but not a multi-file transaction with sender state. If a command
holds after possible publication, inspect the exact authority receipt and
root pin as owner before retrying; never delete staging or reset state.

Only now, with explicit permission, restart the **timer** and use the normal
synthetic sender test, not the legacy bounded Gotify canary:

    sudo systemctl start quietmesh-notify-send.timer
    sudo bash scripts/quietmesh/notify-accept.sh --test-delivery

The installed selected provider preflights the service credential and adapter
before queues are touched; it rechecks pin and credential for each dispatch.
The test is a labeled synthetic ledger event and requires owner phone receipt
for Gotify. A provider acceptance does not prove human receipt. No automatic
retry of ambiguous canary results or automatic fallback. If a test fails,
pause, inspect ledger state and route control; don't send it again blindly.

## Alternate provider or forward rollback (later, separately approved)

Same procedure, with generation N+1, reviewed target configuration and
`prior` null for switch or exact previously recorded config for rollback.
The root grant binds the freshly reviewed source and target plan. Use the
same reviewed credential revision only for identical slot and bytes, or
new revision for new credentials. Existing `token` can remain untouched;
for an alternative remote provider provision root-private `route-token`
under the existing credential directory, then a reviewed root-owned
drop-in for quietmesh-notify-send.service with
`LoadCredential=route-token:/srv/storage/state/services/quietmesh-notify/credentials/route-token`.
Use slot route-token in grant.json instead of token. Validate the unit and
reload only during explicit maintenance; this is not automated. For local
log target use the exact private sender/provider-log directory (precreate
as quietmesh-notify mode 0700), credential null, slot null. Local acceptance
is not phone receipt.

Real alternative endpoints, systemd credential mount behavior, TLS and
controller root-provisioned activation still need live acceptance. Do not
change provider and reboot in the same initial baseline step. Rollback of
a managed provider is a new forward authority generation, not deleting
control files, downgrading to unguarded legacy code or restoring older
ledger/cursors. Preserve recent state and independently verified archives;
if the new provider accepted an event before interruption, reconcile it
before treating that event as unaccepted.
