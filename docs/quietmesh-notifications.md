# QuietMesh recovery notifications — opt-in controller service

This is a recovery status observer, not a recovery executor. It reuses the
existing `recovery_workplan(view="status")` tool through local stdio. No
OpenAI call, additional remote SSH key, host rollout, root shell, or native
storage command is introduced. A two-minute sample reads existing snapshots;
a separate one-minute delivery timer sends changes to Gotify. Neither timer
starts or stops a recovery job or restarts the tunnel.

The feed contains only the plan ID, phase counts, bounded historical native job
receipt counts, observation timestamps, admission-fit preview and bounded optional capacity metrics. A meaningful changed sample is eligible for notification; the independent
cadence policy below coalesces routine changes. Outage or return to visibility
triggers a notification. Timestamp-only changes do not. A census count of zero does not establish terminal native
job or controller cleanup acceptance. Partial/stale observations are reported
as unavailable, never zero. No capacity is reserved, no recovery or release is
authorized. Standalone native units without matching receipts are not inferred
to have succeeded. While the gateway computes the status from existing
snapshots, it does not run a new census or rehash any source.

## Install and activate

From the R5C controller as runner, after reviewing and merging the platform PR:

    cd /srv/platform
    git switch main
    git pull --ff-only github main
    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml

This installs scripts and independent systemd units but does not enable the
timers. The playbook installs ACL tooling and grants only named-user traversal
on the two restricted storage ancestors, without modifying the existing ACL
mask or replacing existing named entries. It verifies access as each service
identity before installing units. If an existing ACL blocks traversal, review
it explicitly rather than widening the mask or changing ownership. The deployed MCP release must already support the compact status
view and both configured observation targets. In the existing Gotify UI,
create a dedicated application named QuietMesh recovery and copy its
application token (not an admin/client token). Enter it on the controller
in a foreground terminal. Do not put it in Git, shell arguments or chat.

    sudo -v
    sudo /bin/bash -c '
      set -euo pipefail
      umask 077
      d=/srv/storage/state/services/quietmesh-notify/credentials
      test "$(findmnt -kn -M /srv/storage/state -t ext4 -o LABEL)" = storage_sdcard
      test -d "$d"
      read -r -p "Gotify origin (HTTPS or controller-local IPv4 port 8080): " origin </dev/tty
      read -r -s -p "Gotify application token: " token </dev/tty
      printf "\n" >/dev/tty
      test -n "$origin" && test -n "$token"
      for f in origin token; do test ! -e "$d/$f" && test ! -L "$d/$f"; done
      printf "%s\n" "$origin" > "$d/origin"
      printf "%s\n" "$token" > "$d/token"
      unset token origin
    '

Use a verified HTTPS origin if available. For the existing LAN-bound Gotify
Docker service on R5C, the numeric controller address
`http://10.0.0.50:8080` is allowed only if the kernel reports a local route.
No cleartext HTTP to any other machine, DNS aliases or redirect is accepted.
The sender does not use an HTTP proxy. HTTPS uses normal certificate checks.
The token is sent in an HTTP header, not in the query string. Tokens are
opaque: punctuation is accepted, but empty values, whitespace, control
characters and oversized values are rejected. Do not regenerate a known-good
token merely because it contains punctuation.

    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml -e quietmesh_notify_activate=true
    sudo systemctl start quietmesh-notify-sample.service
    sudo systemctl start quietmesh-notify-send.service
    systemctl list-timers 'quietmesh-notify-*' --no-pager
    sudo journalctl -u quietmesh-notify-sample -u quietmesh-notify-send -n 30 --no-pager

Expect an observed sample and a Gotify baseline message (or unchanged if
already delivered). Check the app notification and run the sender again:
unchanged status should not redeliver. If Gotify is unreachable, the sender
reports failure and retries from its persistent outbox. Delivery is at-least-once:
a crash or lost HTTP acknowledgment may repeat a notification. A pending
message includes source timestamps; delivery time is not observation time.
Do not delete sender state merely to retry delivery. Credentials are root-only
on SD, loaded by systemd, and unavailable to the sample service. The sender
cannot read the QuietMesh MCP release, runtime or credential tree. No raw
payload, source hashes, commands or secret is placed in the feed.

Both timers are enabled on boot only after opt-in; a missing SD mount prevents
writes. To stop optional notifications without touching recovery or the tunnel:

    sudo systemctl disable --now quietmesh-notify-sample.timer quietmesh-notify-send.timer
    sudo systemctl stop quietmesh-notify-sample.service quietmesh-notify-send.service

The sender currently has one durable pending message (coalesces intermediate
unobserved status changes), not a general event ledger or terminal-job notifier.
This is a small, Python standard-library delivery adapter; future platform
backends can publish a typed projection without embedding Gotify in the model,
storage engine, or device agent.

## Repair an existing deployment

Pull the reviewed platform fix and rerun the same playbook. It preserves the
origin, token, sender outbox and tunnel state. If timers are already enabled,
no additional credential enrollment is needed. Run both oneshot services and
inspect their redacted diagnostics. A successful observer can still report an
unavailable status if the underlying recovery view is stale or incomplete.

## Versioned notification contract and presentation profiles

Notifications remain optional. Producers project validated, bounded facts into
the transport-neutral [notification event v1](../schemas/notification-event-v1.json)
contract. The recovery producer is the first adapter; it knows about recovery
phases, while the renderer understands only event presentation fields. Gotify
receives its ordinary JSON title/message/priority payload. A future webhook
adapter can use the event object directly; general webhook destinations,
authentication and routing are not implemented by this change.

The deployment variable `quietmesh_notify_profile` selects one of:

| Profile | Presentation |
| --- | --- |
| `concise` (default) | Human headline, byte-match count and change, pending work, capacity and safety caveat, source observation times in UTC. |
| `verbose` | Concise presentation plus the structured event for troubleshooting. |
| `json` | Versioned event JSON as the Gotify message text. |

Byte-match counts are not an overall recovery-completion percentage. An
admission preview is not a reservation or capture approval. Normal progress
has priority 4; unavailable status or an observed native hold/partial
receipt view has priority 6. No separate claim about active jobs is inferred.
Timestamp-only changes do not cause notifications, and changing the profile
does not reset deduplication. Existing queued deliveries retain their original
message (new queued deliveries retain their complete rendered payload);
subsequent events use the configured profile. Delivery remains at-least-once.

On the controller, apply the default by rerunning the normal playbook.
For verbose delivery persist your choice in your operator deployment
variables, or pass `-e quietmesh_notify_profile=verbose` each time. The playbook
rejects unknown profiles. The sender unit is reloaded, not the MCP tunnel.

Preview the actual current sample without posting anything, changing the
outbox, or reading Gotify credentials:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py preview concise

The preview prints the event and rendered payload. A stale or missing sample
produces an explicit unavailable warning, not invented counts. Replace
`concise` with `verbose` or `json` to inspect those profiles.

Future service adapters should supply the same envelope, validate their
own typed facts, preserve source observation times, redact secrets and
avoid conflating delivery with operation completion or authority. Device,
platform, backend, and transport integrations must stay independent.
The existing outbox and Gotify adapter remain controller-local; extracting
a shared package, generalized routing, schemas for other services and
webhooks belongs to the post-recovery portability work, not this rollout.

## Event primitives and domain extensions

The first published version requires a unique event ID (stable across retries),
emission timestamp, stable producer ID (not an MCP tool name), stable subject,
event type and state, severity, service label, headline, summary, details and
source observation timestamps. Empty observation timestamps mean unavailable,
not fresh. The optional action is plain text, not an executable instruction.
An optional correlation ID associates related events (recovery uses the plan,
not a claimed active run). Optional namespaced `extensions` objects carry producer-validated business
facts. Recovery uses `quietmesh.recovery`; a future OS/device/CI producer can use
a different namespace or omit extensions entirely. The renderer does not know
about storage, MCP or how the producer collected evidence. It is not an ingress
API for arbitrary untrusted events, commands, links or credential-bearing data.

The recovery adapter labels the older native receipt counters as historical,
keeps them in verbose/JSON, and only highlights holds/partial visibility in
concise. It includes available PBS capacity and preview headroom above the
operational buffer when these are present in validated status, not a
reservation. It gives a conservative next review action and preserves source
timestamps. It does not infer a current wave/run name, live throughput,
terminal result or a detail URL from a plan ID. Those require a correlated
workflow receipt and trusted detail endpoint; omit until available.

## Independent cadence policy

The deployment variable `quietmesh_notify_policy` is independent of
`quietmesh_notify_profile`:

| Policy | Delivery |
| --- | --- |
| `normal` (default) | Immediate first status, visibility change, plan change, native hold/visibility change, admission-fit change, zero preview-headroom transition, match regression or census/qualification zero milestone; ordinary progress coalesced to at most once per 15 minutes. |
| `quiet` | Only those meaningful transitions; routine progress is suppressed. |
| `debug` | Every meaningful changed sample without the 15-minute cooldown (still deduplicates unchanged observations and ignores sub-GiB capacity jitter within a band). |

All policies ignore timestamp-only changes. No unchanged periodic heartbeat is
sent: the current status view does not prove an active job. A future correlated
workflow producer may supply a bounded active-job heartbeat. Progress is compared
with last delivered status, so a digest includes accumulated change. The durable
sender records successful send time across restarts. Existing state without a
send timestamp allows the first changed normal update. Pending payloads survive
profile/policy changes; retries preserve original ID and presentation. This is
sampled-state coalescing, not a guaranteed event ledger: intermediate changes
between observations may not be seen. Failure/outage and recovery are delivered
on observed transitions; repeated unchanged failures are not spammed.

For example, verbose but quiet:

    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml -e quietmesh_notify_profile=verbose -e quietmesh_notify_policy=quiet

For troubleshooting, pass `-e quietmesh_notify_policy=debug`. The default
normal/concise combination is recommended for overnight recovery. Persist
non-default choices in operator deployment variables; rerunning without them
restores defaults. Gotify priority is independent of cadence.
