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

The sampled-status sender has one durable pending message (coalesces intermediate
unobserved status changes). Explicit urgent events use a separate ledger below.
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
The controller-local status outbox and Gotify adapter remain compatible. The
explicit urgent-event core below is independent of those components. Broader
progress routing, network ingress and additional providers remain future work.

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
| `normal` (default) | Immediate first status, visibility change, plan change, native hold/visibility change, admission-fit change, zero preview-headroom transition, match regression or census/qualification zero milestone; ordinary progress coalesced to at most once per configured interval (15 minutes by default). |
| `quiet` | Only those meaningful transitions; routine progress is suppressed. |
| `debug` | Every meaningful changed sample without the routine cooldown (still deduplicates unchanged observations and ignores sub-GiB capacity jitter within a band). |

All policies ignore timestamp-only changes. No unchanged periodic heartbeat is
sent: the current status view does not prove an active job. A future correlated
workflow producer may supply a bounded active-job heartbeat. Progress is compared
with last delivered status, so a digest includes accumulated change. The durable
sender records successful send time across restarts. Existing state without a
send timestamp allows the first changed normal update. Important pending sampled transitions survive profile/policy changes; retries
preserve original ID and presentation. A routine pending observation is
discarded if expired, meaningfully superseded (including a return to the last
delivered value), or switched to quiet mode, without advancing last-delivered
status. A newer eligible sample replaces it; identical fresh retries retain
their original payload. This never affects the explicit urgent event ledger. This is
sampled-state coalescing, not a guaranteed event ledger: intermediate changes
between observations may not be seen. Failure/outage and recovery are delivered
on observed transitions; repeated unchanged failures are not spammed.

For example, verbose but quiet:

    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml -e quietmesh_notify_profile=verbose -e quietmesh_notify_policy=quiet

Set the ordinary progress interval to an integer between 15 and 30 minutes:

    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml -e quietmesh_notify_progress_minutes=30

The default is unchanged. The interval does not affect immediate transitions,
explicit urgent delivery, or sampling frequency. Read-only diagnostics expose
the evaluated interval and pending disposition. For non-default deployments,
pass the same policy and interval to the diagnostic CLI, e.g.:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py diagnose normal 30

The standard acceptance helper reads the loaded sender unit arguments and
reports the actual configured profile, policy, interval and milestone step. After applying, the isolated policy
fixture needs no phone check or network:

    sudo bash scripts/quietmesh/notify-accept.sh --test-policy

For troubleshooting, pass `-e quietmesh_notify_policy=debug`. The default
normal/concise combination is recommended for overnight recovery. Persist
non-default choices in operator deployment variables; rerunning without them
restores defaults. Gotify priority is independent of cadence.

### Optional observed progress milestones

Default `quietmesh_notify_milestone_percent=0` preserves the current
cadence. Set 10, 25 or 50 to deliver a coalesced update when the historical
byte-match ratio crosses a forward percentage threshold since the last
provider-accepted observation, for the same plan and fixed denominator.
A threshold crossing can bypass the normal cooldown, but quiet mode
still suppresses it; important safety transitions retain precedence.
A changed plan, changed denominator, timestamp-only update or regression
cannot produce a milestone. Multiple crossed thresholds are included in
one observation, never fabricated terminal events. Failed attempts keep
the original presentation and routine retry/backoff rules.

For example (persist this choice in operator deployment variables):

    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml -e quietmesh_notify_milestone_percent=10

Read-only diagnostics with equivalent policy/interval/step:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py diagnose normal 15 10

The acceptance helper reports the loaded settings without requiring a custom
diagnostic invocation. Preserve the desired step on subsequent deployments.

### Sampled-status retry and outage behavior

Sampled status uses a separate bounded retry slot, not the explicit terminal
ledger. Each attempt is durably recorded before transport, with a maximum
of six attempts and delays of 60, 120, 240, 480, then 900 seconds (capped).
An eligible replacement routine observation inherits the pending budget and
backoff; normal coalescing and quiet suppression still apply. An important
new observation replacing a routine one can start a new retry episode.
Fresh, identical routine or important retries preserve the original payload.

Provider acceptance is not proof of phone receipt. If the provider accepted
a request but the reply or local acceptance commit was lost, a retry may
deliver a duplicate. The transport is retry-based, at-least-once in intent
within a bounded budget, not exactly-once or guaranteed successful delivery.
A failed precommit never sends; an ambiguous attempt never advances the
last-delivered baseline. After six attempts the unchanged exhausted
observation is suppressed and reported as exhausted; a meaningfully new
eligible observation can start a new episode. The sampled status is not an
append-only event history, and there is no automatic reset/replay of an
unchanged exhausted sample. Explicit terminal event exhaustion/retry is
independently managed by its durable ledger. A stale observer is a monitoring
availability alert, not a failed operation.

The existing private status JSON gains optional attempt and exhaustion
metadata; legacy pending entries begin at zero attempts, without deleting
or rewriting the explicit event ledger. The last provider-accepted status
remains untouched by a failed attempt. Roll back only to a version aware of
retry metadata or understand that older versions ignore the bounded retry
fence. Read-only diagnostics expose retry state, attempts and exhaustion,
without payloads or credentials. The existing `--test-policy` acceptance
fixture also checks the retry boundary, offline.

### Delivery health and operator recovery

The existing read-only diagnostic now reports explicit ready/waiting counts,
oldest pending age, delay until the next eligible attempt, ledger capacity
and remaining entries, and age of the last provider acceptance. These are
local queue facts, not a provider availability probe or phone receipt.
Sampled status additionally exposes its retry delay and a rearm decision.
A null delay means no eligible pending retry is recorded; zero means ready,
not guaranteed dispatch (explicit events retain precedence). Negative ages
indicate clock skew and should be investigated, not used to infer delivery.

After fixing a delivery outage, use the following **only** if
`status_rearm_decision` is `eligible`:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py rearm-sampled

The command checks the current fresh observation against the exhausted
semantic projection, refuses an active retry or changed/stale/unavailable
observation, preserves the last accepted baseline and clock, and clears
only the matching sampled exhaustion fence. It does not enqueue an explicit
event, call Gotify, replay an old payload or bypass normal cadence/quiet
policy. The next regular sender tick renders the then-current observation.
An ambiguous previous provider acknowledgement can still yield a duplicate.
A healthy unchanged observation cannot be rearmed twice.

The controller adapter uses a private `sender/state.json.lock` POSIX advisory
lock shared by the sender and both operator retry commands. A concurrent
sender/retry holds rather than racing an in-flight provider acknowledgement.
No schema or state migration is needed. Keep the lock file in place; never
unlink it to clear contention. Do not roll back to an adapter that ignores
this lock while invoking manual retries. The generic event ledger remains
provider- and OS-independent.

Review-only rollout acceptance (temporary fixtures, no production rearm or
phone notification):

    sudo bash scripts/quietmesh/notify-accept.sh --test-health


## Explicit urgent events (v2) — independent of sampled status

The [notification v2 schema](../schemas/notification-event-v2.json) is an
additive, separate contract for explicit terminal, safety hold and
operator-action events. It does not reinterpret v1 status observations. A
trusted producer must supply a stable event UUID, operation and correlation
IDs, source, subject, event type, kind, state, verification status, severity,
human presentation, action-required flag, evidence references and distinct
occurrence, observation and emission timestamps. The core validates the
envelope and chronology, **not the truth of the evidence**. Never submit raw
logs, credentials, filesystem paths containing secrets or unrelated data.
A terminal assertion requires a correlated producer receipt; independent
verification is an additional assertion, not automatic.

The core uses only Python's standard library and SQLite. No MCP, Gotify,
recovery workflow, OS scheduler, LLM or architecture is required by the
core. The controller constructs the isolated Gotify provider adapter; only
that adapter maps the neutral title/body/severity to Gotify. The recovery observer still
publishes v1 sampled status. The new core's five independent profiles are
concise, detailed, verbose, JSON and debug. The legacy v1 detailed profile
is currently the same as concise; debug is the same as verbose.

### Provider boundary (first adapter)

`notification_provider.py` defines a small structural interface:
`send(presentation)` receives title, body and semantic severity; it returns
normally only on provider acceptance and raises on failure or ambiguity.
The scheduler owns retry budgets, persisted state and priority order. A
provider must not implement hidden retry loops or equate acceptance with
handset receipt. The contract does not require MCP, an LLM, HTTP, a particular
scheduler or an operating system. The alternate in-memory fixture proves
the explicit event cycle works without Gotify or credentials.

`notification_gotify.py` implements that contract and owns the wire mapping,
opaque token checks, endpoint and transport restrictions, numeric HTTP
failure redaction and acceptance test. HTTPS, existing strictly host-local
HTTP exception, disabled proxies/redirects, bounded I/O and HTTP 200
acceptance semantics remain unchanged. Only the sender reads the existing
systemd credentials. No provider configuration, new service or schema
migration is introduced.

### Neutral sampled persistence and bounded urgent drain

New sampled pending entries persist the neutral presentation
(`title`, `body`, `severity`) alongside the existing event, observation
and retry metadata, without duplicating a Gotify payload/message. Both
new sampled and explicit delivery now use the same provider interface.
Existing payload-shaped and older message-only pending entries continue
to use the dedicated Gotify compatibility callback, preserving the original
wire content (including historical priority 5), attempt count and backoff.
The reader refuses mixed or invalid pending formats before transport;
an oversized state write is rejected before replacing the previous file.
No blanket migration, reset or re-render of already-pending entries occurs.

**Rollback:** versions before this wave cannot read a neutral pending
presentation. A normal rollout needs no action. If rolling back while
a neutral status is pending, pause the send timer and wait for the sender
to become inactive (or failed); the following operator-only command checks
that both are paused and converts only that pending presentation back into
the exact Gotify-compatible format under the same exclusive sender lock:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py prepare-gotify-rollback

Do not resume the timer until the older program is installed. Do not use
this command during routine operation. If conversion would exceed the
bounded old state size it fails without replacing the file; do not delete
the state or downgrade until the pending entry is resolved. The accepted
baseline, retry budget, explicit SQLite ledger and source cursor are
unchanged. This compatibility conversion is not provider delivery.

Each sender tick now drains up to four eligible explicit urgent events,
highest severity first, with a 15-second monotonic window for starting
additional attempts. The first failure ends the tick; accepted predecessors
are already durably committed, failed entries retain backoff and untouched
events remain ready for the next tick. This is a start window, not a
guarantee on the duration of an in-flight call; the existing systemd
40-second service timeout and bounded provider I/O remain. A tick with
any urgent acceptance defers sampled progress until a subsequent tick,
as before. No timer frequency changes or parallel provider calls.

Offline combined controller acceptance (temporary state, no credentials,
network, production admission or phone interaction):

    sudo bash scripts/quietmesh/notify-accept.sh --test-wave

### Trust boundary and delivery guarantees

The controller accepts explicit events only from an administrator or a
local producer explicitly authorized to use the sender filesystem identity.
No network listener, arbitrary MCP tool, broader service ACL, or producer
credential access was added. Authorization to use the queue is not an
authorization to run recovery or attest an operation. Do not grant arbitrary
applications the sender identity; future producer adapters need scoped
ingress and evidence verification. The sender timer remains the sole
network dispatcher.

A caller submits a validated event JSON document from standard input:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py enqueue concise < event.json

Reusing the same UUID with identical event content returns already recorded;
reusing it with different content fails. Two different event IDs for one
operation are not deduplicated against each other. The profile is selected
at first admission. Events are persisted in the sender-only
`events-v2.sqlite3` file on the state mount. All explicit events bypass
normal/quiet routine gates; higher severity eligible events first, bounded bursts of up to four
per send invocation (see the start-window and failure rules above). Failed attempts back off (60, 120, 240, 480, 900
seconds before the remaining attempts; maximum six attempts), allowing
other eligible events to proceed. Exhaustion is retained in the ledger, not
silently deleted. A provider acceptance is not a phone receipt; ambiguous
network acknowledgment or interruption can repeat an event. Attempts are
persisted before sending, so an interruption can consume a retry attempt.
There is no exactly-once guarantee or infinite retry promise.

The ledger separates **active** and **retained** budgets: up to 4096
pending/exhausted rows, and 8192 total rows including accepted events.
Acceptance frees active headroom but never deletes the event or its exact
canonical bytes. Duplicate IDs and conflicts are checked before both
capacity limits, including accepted history. At either limit new admissions
hold; a failed source page does not advance its cursor. No schema migration,
archive move, compaction, deletion, expiry or tombstone is performed.
The retained ceiling bounds logical event payload to at most 128 MiB
(8192 × 16 KiB); actual SQLite/journal space may be larger. This is not a
free-space guarantee. Rollback to the old 4096-total-row limit is
dedup-safe but new admission may hold above that limit; do not delete
history to work around it.

Diagnostics expose active and retained remaining, effective admission
headroom (minimum of the two), retention review at 75% retained usage,
and the count of accepted rows at least 30 days old. Age is a planning
signal, not permission to remove or archive a row. A separately reviewed
archive/export and exact persistent dedup strategy is necessary before
exceeding the retained ceiling. Diagnose includes exhausted IDs (at most
20) for repair.
After restoring provider health, explicitly retry an exhausted event by
its original UUID; do not run a manual sender concurrently with systemd:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py retry EVENT_UUID

Until a trusted workflow producer is wired, no actual operation event is
created automatically from status. Specifically, ADMISSION04's aggregate
28 to 35 admission receipt change is sampled progress, not a batch
completion event. A fixture demonstrates the missing terminal path in
CI; a real notification requires its correlated terminal evidence.
Do not replay ADMISSION04 or fabricate a terminal event to test delivery.

### Source cursor and lifecycle readiness

The sender diagnostic includes a bounded local inventory of activated
sources and their initial/current cursors. It reads the database without
creating it or activating a source, and deliberately reports upstream
freshness as `not_checked`. An activated local cursor is not proof that
the current upstream stream is reachable, contiguous, fresh or eligible.
The cursor inventory and explicit queue counters are separate read-only
snapshots, not an atomic cross-component report. A missing source table
or empty inventory reports not activated, not upstream unavailable.
Continue using the sampler's separate read-only shadow audit for actual
journal visibility and continuity.

Combined isolated acceptance checks retained exact dedup, age planning,
local source inventory and milestones; it does not change production
state or contact a provider:

    sudo bash scripts/quietmesh/notify-accept.sh --test-lifecycle

### Controller acceptance (after review and merge)

    cd /srv/platform
    git switch main
    git pull --ff-only github main
    ansible-playbook -K ansible/playbooks/quietmesh-notify.yml
    sudo bash scripts/quietmesh/notify-accept.sh --test-delivery

Use the normal playbook for existing activation; if this is a first
deployment or the timers are intentionally disabled, use the existing
explicit activation option only when desired. The acceptance helper checks
controller identity, state mount, installed source equality, timer and
service state; it reports redacted queue/visibility/cadence metadata. With
`--test-delivery`, it refreshes the sample and queues one clearly labeled
synthetic event via the real isolated sender (not an ADMISSION04 alert).
If another urgent event is ahead of the test, the timer will continue
dispatching eligible events. Expect an explicit provider acceptance and
the synthetic delivery test on your phone. Run with `--read-only` for
inspection without enqueueing, refreshing or sending. The diagnostic
normal-policy decision is illustrative; supply the actual policy if it
differs:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py diagnose quiet

Migration is additive: existing credentials, v1 state, timers and tuneables
are retained; no MCP tunnel restart or recovery-host deployment. Existing
timer activation stays unchanged. The SQLite ledger is created only when
an explicit event is admitted. Do not remove it when troubleshooting or
rolling back; older versions cannot dispatch that ledger, so retain it
and resume with the new sender later.

## Receipt bridge — normalized admission and replay

This increment prepares the notification side of the terminal receipt
handoff without defining or replacing any upstream workflow/MCP contract.
The [normalized receipt batch v1](../schemas/notification-receipt-batch-v1.json)
is a local adapter boundary. An authorized caller must independently validate
and redact the upstream receipt, then normalize it. No new source reader,
network endpoint, service permission, background producer or automatic
historical replay is enabled.

`notification_receipts.py` maps an immutable producer receipt to a v2 urgent
event, with a deterministic UUID derived from the producer source and receipt
ID, not poll time, provider, or operation name. Corrections must be new
receipt identities; replaying changed content under an existing identity
fails closed. Distinct receipts for one operation are distinct events.
Occurrence, observation and emission times must remain stable on replay.
Receipt identity and evidence references are not cryptographic authentication
or proof of truth; the upstream trusted adapter owns those checks.

| Normalized outcome | Required postcondition | Notification |
| --- | --- | --- |
| accepted | verified or explicitly not applicable | Terminal accepted; reported vs independently verified preserved |
| accepted | unknown or failed | Actionable hold, **not** completed |
| failed | any explicit state | Failure, review evidence before retry |
| held or uncertain | any explicit state | Hold, with explicit uncertainty where applicable |
| action_required | any explicit state | Operator action, with instructions from producer |

Postcondition is generic (e.g. credential cleanup, temporary resource
release, artifact verification); a source-specific adapter decides which
proof is required. Never map absent proof to not applicable. Recovery may
require multiple independent conditions; only map to verified when **all**
required checks hold. A failure or hold is not permission to retry, release
resources, or run recovery. A reported accepted outcome is not independently
verified; those are separate facts. A receipt with uncertain outcome must
not be converted to accepted from an exit status or aggregate counter.

Batch admission is atomic: at most 32 receipts and 128 KiB normalized JSON.
The complete batch is validated before any queue write; capacity exhaustion
or conflicting ID rolls back all new rows. Exact replay after restart is
deduplicated by the existing durable ledger; prior accepted and exhausted
records remain intact. Empty eligible batches do not initialize the ledger.
This standalone batch bridge does not track a source cursor. An automatic
reader must instead use the transactional source-page boundary described
below; it must not advance an external cursor around this CLI.

The caller supplies a fixed occurrence-time activation cutoff (RFC3339 UTC
or explicit offset) to exclude pre-activation events. It is **not** a
sliding freshness window: receipts arriving late for operations after
activation are still eligible. Explicit `--allow-historical` is the only
way to admit older receipts, only after authorized review. Cutoff filtering
never changes already admitted pending or accepted events.

Preview counts without creating state, accessing credentials or sending:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py preview-receipts 2026-01-01T00:00:00Z < normalized-batch.json

Use your actual fixed activation time, not the example. Authorized local
producer admission, in the isolated sender identity:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py enqueue-receipts 2026-01-01T00:00:00Z concise < normalized-batch.json

The admission command performs no delivery; the existing sender timer owns
network I/O. A future automatic producer must not be granted the sender
identity just to use this CLI: scope access through a separately reviewed
local trust boundary. These commands are for explicitly authorized
projections, not general untrusted input or a recovery action API.

After merging and applying the same notification playbook, the synthetic
receipt acceptance test exercises both first admission and exact replay:

    sudo bash scripts/quietmesh/notify-accept.sh --test-receipt

Expect first admission created=1, duplicates=0; replay created=0,
duplicates=1; a single clearly synthetic phone notification titled
"QuietMesh receipt test · Operation accepted". Higher-priority existing
events may be sent first; the timer continues delivery. No actual workflow
receipt is made up or replayed. Existing v2 ledger/table, retry semantics,
v1 status and Gotify configuration are unchanged. The upstream source contract, automatic producer and live operational
terminal receipt are separately gated.

## Transactional source-page boundary

`notification_source.py` and `schemas/notification-source-page-v1.json`
define a notification-side internal adapter contract, not an MCP wire
contract. They do not enable a reader, source permissions, new timer,
network access, automatic source activation, or historical delivery.
Existing standalone receipt and event admission continue unchanged.

A trusted future adapter explicitly activates a source with a stable logical
source name, immutable stream identity (including the journal incarnation),
exact initial cursor and fixed occurrence cutoff. Repeating that exact
activation is safe; changing any of these values holds. Never infer a new
activation from a remote head, automatically reset a cursor, or skip a gap.
No production activation CLI is exposed by this increment.

Pages contain at most 32 contiguous rows after the stored cursor, with a
128 KiB serialized limit. Native rows require explicitly verified source
eligibility and the normalized receipt. An immutable historical or synthetic
row may be explicitly excluded; unresolved native eligibility stops the
entire page. Native receipts whose occurrence predates activation are
accounted for without generating an event. The adapter must establish
source authenticity, stable ordering, receipt identity, immutable evidence
and eligibility before supplying the page. A read-only projection with
unknown eligibility is not authorization to deliver.

The existing SQLite ledger and source cursor share one transaction.
Malformed rows, changed stream identity, conflicting events and exhausted
queue capacity cannot advance the cursor. An exact retry of the last
committed page is acknowledged without reopening previously admitted
events. Other stale or overlapping pages hold; the adapter must reread from
the stored cursor. An empty page leaves progress unchanged. Provider
acceptance and phone receipt remain separate from page admission; this
does not claim exactly-once network delivery.

Migration is additive: the source table is initialized only by explicit
activation; existing pending, accepted and exhausted events are unchanged.
Rollback to a version without source ingestion leaves the additional table
untouched. Never delete the ledger to reset a source.

After applying the existing playbook, run the isolated cursor fixture:

    sudo bash scripts/quietmesh/notify-accept.sh --test-source

This uses a temporary ledger to verify admission and exact replay. It does
not activate a production source, enqueue a real event, send to a provider
or request a phone check. The existing controller inspection is read-only.
Actual source connection and operational terminal acceptance require a
separate review with the producer owner.

## N4 terminal journal shadow audit (read-only)

The parent controller journal exposes a bounded v1 read-only projection
through `recovery_workplan(view="terminal_journal", offset=...)`. Its current
contract deliberately marks every row and the whole envelope delivery,
execution and release ineligible. A connected journal is not a trusted
notification source and a reported accepted outcome is not proof of
independent verification or cleanup.

This optional diagnostic uses the existing sampler identity and pinned MCP
release interpreter; it calls only the fixed terminal_journal view, with
successive 10-row pages (at most 512 rows / 52 requests, 90-second total
timeout). The parent view reads the local snapshot, not native host queries.
It validates the fixed schema, immutable publication stream/time/total,
cursor sequence, exact page size, receipt and operation-attempt identity
uniqueness, chronology and required negative authorization flags. If
publication changes during traversal, a malformed page arrives or the
view is unavailable, the entire audit holds; no partial success or
automatic restart is reported.

The summary exposes only stream identity, publication time/age, counts by
origin/reported outcome, unknown postconditions and a deterministic
projection SHA-256. It is a fingerprint of the returned ordered rows, not
a signature, independently validated canonical receipt hash, or historical
prefix proof. Snapshot age is not job freshness. An empty connected
publication is distinct from an unsupported/disconnected view. Unknown
postconditions stay unknown. The audit includes historical/synthetic
records only in counts; it never translates any row into a notification
or advances the production cursor. A future eligible projection requires
a separately reviewed trust and final disposition boundary.

After applying the notification playbook, the isolated fixture can be run
before or after the parent gateway rollout:

    sudo bash scripts/quietmesh/notify-accept.sh --test-journal

After the parent gateway rollout and journal connection are accepted,
optionally exercise the actual read interface:

    sudo bash scripts/quietmesh/notify-accept.sh --audit-journal

The journal audit runs as quietmesh-mcp, not the sender,
has no Gotify credentials, changes no permissions, and doesn't write feed,
cursor, outbox or journal state. No periodic audit timer is installed.
If the live view isn't available yet, the offline acceptance is sufficient
for this increment; retry the live audit only after the parent is ready.
There is no historical import, activation, provider send or phone check.

### Optional durable shadow continuity

The stateless audit above does not detect changes to a previously audited
prefix across separate invocations. A separate, opt-in controller checkpoint
now stores only the stream identity, publication timestamp, audited row
count and ordered projection fingerprint in the sampler-private
`feed/terminal-journal-shadow.json` (0600). It is not an event ledger or a
production delivery cursor. The normal timer never reads or updates it.

The pure shadow auditor re-reads the bounded publication from offset zero,
verifies the previously audited prefix exactly (including when it ends
mid-page), then checks the entire new publication before proposing an
advance. Stream replacement, fewer rows, regressed publication time,
append at the same publication timestamp, old-row mutation, inconsistent
pages and corrupted state all hold. The checkpoint is atomically replaced
only after successful full validation; exact replay is a no-op. An
exclusive nonblocking controller-local lock serializes explicit
checkpoint operations. A failed precommit or partial traversal cannot
advance it. If a crash happens after the atomic replacement but before
the reply, inspect/check the retained checkpoint; never reset it blindly.

Initialize the shadow baseline **explicitly** once, after the connected
journal and its stream identity are reviewed:

    sudo bash scripts/quietmesh/notify-accept.sh --init-shadow

Later (including after reboot), compare and advance the observed prefix:

    sudo bash scripts/quietmesh/notify-accept.sh --check-shadow

Initialization refuses an existing checkpoint; checking refuses a missing
checkpoint. There is no reset or automatic rebind command. Store the
checkpoint with the controller state backup; a missing or damaged
baseline or changed journal incarnation requires operator reconciliation
and separately reviewed re-enrollment. Do not remove it to make a check
pass. The initial baseline is a first observation, not retrospective
proof of integrity; subsequent comparison protects only the projection
already observed, not omitted canonical evidence or provider receipt.
This is local continuity evidence, not a signature or authentication
mechanism for a hostile publisher or modified controller state.

Deploy and run the offline fixture at any time:

    sudo bash scripts/quietmesh/notify-accept.sh --test-shadow

It creates temporary state only, checks append, exact replay and unexpected
row/stream replacement holds, and needs no gateway connection or phone receipt. Both live
shadow commands use the existing quietmesh-mcp identity and sealed
release, with no provider credentials or native host queries. Only the
explicit checkpoint and its local lock are written; the status feed,
terminal journal, durable notification outbox and source cursor are
unchanged. The existing `--audit-journal` stays entirely read-only.

### Controller sampler identity parity

The live journal acceptance modes run with the same primary group
(quietmesh-mcp) and explicit supplementary group (quietmesh-notify) as
the sampler service. The notification root is root-owned and traversable
through the latter group; a plain `runuser -u quietmesh-mcp` outside
systemd may lack that supplemental group and hold with a filesystem
permission error. The playbook verifies the exact sampler group context;
the operator helper checks traversal and (for shadow writes) feed
writability before invoking the sealed launcher. These checks do not
change permissions, group membership, or existing checkpoints.

If a previous live initialization held, first use the corrected acceptance
helper. Do not delete or replace a baseline; if initialization reports
one already exists, use `--check-shadow` rather than reinitializing.
If the access preflight still holds, report the exact redacted HOLD and
reconcile the actual ACL/identity evidence before changing anything.


### Periodic journal head readiness and deployed settings

The existing sampler publishes its normal status first, then reads at most
one terminal-journal page (offset zero) with a separate five-second timeout
inside the existing session deadline. The gateway reads a bounded local
snapshot; this probe adds no PVE/PBS SSH calls and no additional timer.
The sampler writes only a redacted, group-readable diagnostic handoff
in its existing feed directory. It never changes the shadow baseline,
production source cursor, outbox or delivery eligibility.

The sender diagnostic distinguishes a missing, stale, unavailable or held
probe from a connected read-only head. Probe age is distinct from publication
age: a freshly read old snapshot is not evidence of current operations.
A validated first page is not a full audit. If the saved prefix extends beyond
the first page, the diagnostic reports full audit required; use the existing
explicit shadow check for full continuity. No readiness state sends a phone
notification or establishes a cutoff for production admission.

The acceptance helper reads the loaded sender ExecStart arguments (not the
default policy or the operator's last command). Unsupported or unrecognized
arguments fail closed rather than reporting guessed settings. Accept with:

    sudo bash scripts/quietmesh/notify-accept.sh --test-readiness

This offline fixture does not force a live sample, change production state
or send a message. A new handoff may be absent until the next timer sample.
Read the actual loaded settings and latest head at any time:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py diagnose-deployed

### Explicit ledger archive and restore rehearsal

The explicit event ledger can be archived independently of provider or
application. It includes every retained event, canonical ID/content, render
profile, delivery status, retry attempt and due time, provider acceptance
time, and the exact source cursor, cutoff and last-page replay digest.
It does **not** include provider credentials, sampled-status state, observer
feed or the shadow checkpoint. The archive is sensitive because event
bodies and evidence references are present. Keep it private; do not paste
the database or upload it to Git.

Acceptance is isolated and creates no production archive:

    sudo bash scripts/quietmesh/notify-accept.sh --test-archive

Optional operator maintenance on the controller, after review:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py archive-export

This acquires the existing sender lock (busy means retry later), validates
the private ledger, uses SQLite's consistent snapshot API, checks an exact
logical digest and file SHA256, and writes a new private directory under
`sender/archives`. The manifest is written last; incomplete directories
are not valid archives. No original rows are changed. A source admission
that commits after the snapshot is not included. Copying a live SQLite
file directly is not equivalent to this operation.

Limits: 256 MiB per database, four archive-directory entries, free-space
guard, and a 20-second SQLite copy budget (validation and hashing are
additional). The sender lock is held through export; this is manual
maintenance, not a routine timer. No old archive is automatically deleted.
An archive stored on the same state mount is not an independent backup.
Move a verified copy to your established private backup workflow if desired.

To verify a named archive and rehearse restoration into a disposable
database, substituting the exact archive name returned by export:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py archive-verify ledger-XXXXXXXX

The check validates the exact snapshot schema, physical and logical digests,
and restored event/cursor metadata; the temporary restored database is
removed. No provider is called and no live database is replaced.
Loaded-settings diagnostics report archive directory candidates, not
cryptographic verification or a safe-to-delete decision. There is no
production restore, retention compaction or dedup tombstone migration in
this increment. A hash is an integrity check, not an authenticity signature.

### Native terminal cutover review (read-only)

The existing MCP terminal journal deliberately sets every delivery eligibility
flag to false. It exposes reported outcomes and evidence counts, not a
notification-authorized receipt. No controller configuration enables these
rows for delivery, even when a report says accepted.

The explicit cutover review checks the full bounded publication against the
existing saved shadow prefix. It reports the exact stream, current cursor
candidate and prefix digest, publication age and remaining snapshot row
slots. It separates historical and synthetic rows from native reported
outcomes, and accepted reports with all checks reported clear from those
with failed or unknown checks. Reported clear does not mean independently
verified. It does not classify existing rows as deliverable. The candidate
cursor would exclude all existing rows if later reviewed and authorized;
it is **not** an active cursor or a selected timestamp cutoff.

After deployment, the following single command rehearses an isolated
normalized source-to-provider lifecycle and then performs the actual read-only
cutover review, using the existing shadow checkpoint:

    sudo bash scripts/quietmesh/notify-accept.sh --review-cutover

Expect `review_state=hold_producer_contract`, `activation_authorized=false`,
`cutoff_selected=false`, and zero enqueued events. A missing or inconsistent
shadow prefix, changed publication mid-traversal, or unavailable gateway
holds the review. No shadow update is performed. An old idempotent snapshot
is not evidence of active producer freshness. This is a bounded local
journal read, not a PVE/PBS recovery action.

If the upstream is unavailable, run only the isolated lifecycle:

    sudo bash scripts/quietmesh/notify-accept.sh --test-integration

The rehearsal admits synthetic fixture rows with an explicit cutoff, excludes
historical rows, exercises failure/backoff, verifies an archive, restores
into a disposable ledger, replays the same source page, drains only eligible
events through an in-memory provider and checks distinct accepted, failed
and held presentations. It neither activates a real source nor sends a
phone notification.

For the eventual cutover, the parent must approve an explicit versioned
notification-source projection with stable source/stream and immutable
receipt identity, contiguous cursor semantics and separate eligibility.
A trusted producer must bind each native event's actual occurrence and
observation timestamps, reported versus independently verified evidence,
and required cleanup/postcondition status. Historical and synthetic
records remain excluded. The occurrence cutoff and exact starting cursor
must be chosen by the operator after revalidating the current prefix;
no inference from aggregate counters or the old journal's false flags.
A native canary must prove admission, provider acceptance, phone receipt
and replay without duplicates. The current read-only tool remains unchanged.

### Operation-correlated progress observation v1 (preview only)

The portable producer contract is defined in
`schemas/notification-progress-v1.json`. It is separate from terminal event
v2 and the existing aggregate recovery status view. Producers must supply
a truthful operation identity, correlation ID, attempt, phase ID and
human-readable phase label, monotonically increasing observation sequence,
observed and emitted timestamps, reported state, exact cumulative count,
optional fixed total, unit (bytes or items), and evidence references.
Counters and timestamps have no dependencies on Proxmox, MCP or an LLM.

The evaluator compares the most recent **observation** for rate estimation
and the last **provider-accepted observation** for milestones and cadence.
The caller needs to persist these independently per operation scope; this
increment does not implement or activate that store. An attempt or phase
change, denominator change, or different identity starts a new baseline.
A conflicting sequence, out-of-order observation or counter regression
holds the preview instead of silently inventing progress. Replaying an
already accepted observation produces no new recommendation.

Current observations more than five minutes old are stale. Rate is an
observed average delta over a 30-second to 30-minute window in the same
running phase; pauses, zero delta, short/long windows or resets do not yield
a rate. ETA is an estimate from that rate and a known stable remaining
count, omitted when unknown or greater than seven days. No rate, ETA or
100% count proves terminal success. When the reported count reaches its
total, the presentation explicitly says it is awaiting terminal evidence.
Quiet mode suppresses routine milestone previews too. The thresholds use
integer crossings against the last provider-accepted baseline, not every
poll. The evaluator never marks a progress preview delivery-eligible.

Controller acceptance is offline:

    sudo bash scripts/quietmesh/notify-accept.sh --test-progress

An operator or future producer integration can preview its own bounded JSON
request without reading or writing production state or using credentials:

    python3 -IB scripts/quietmesh/recovery-notify.py preview-progress detailed < progress-request.json

The request has exactly seven fields: `observation`, `previous` (nullable),
`accepted` (nullable), `accepted_at` (Unix seconds, nullable iff accepted is
null), `delivery_policy`, `minutes`, and `milestone_percent`. The three
observations use the v1 schema. Evaluation uses the local current clock.
Output contains both the technical structured preview and a presentation
in the selected profile. Use only structurally bounded and redacted
producer data; the technical preview includes the input evidence references.
The concise presentation uses service, subject, phase label, human-readable
count, observed rate and qualified ETA, not raw internal IDs.

No progress source or timer is enabled here, no sampled status behavior
changes, and no routine/terminal notification is sent. Actual upstream
production, authentication, per-operation durable state, and live delivery
acceptance require a separate reviewed integration.

### Durable correlated progress baselines (isolated integration boundary)

The portable `notification_progress_state.py` module stores progress in an
independent SQLite database, separate from the explicit event outbox and
sampled recovery status. Future authenticated adapters can call its
transactional primitives; no existing production caller writes this
database. The controller diagnostic reports only redacted counts,
capacities and readiness for the reserved private sender path
`sender/progress-v1.sqlite3`. Missing state is `not_initialized`, not a
failure. The acceptance fixture uses a disposable database:

    sudo bash scripts/quietmesh/notify-accept.sh --test-progress-state

State is scoped by source, operation ID, correlation ID, attempt, phase and
unit. Interleaved operations retain independent latest/adjacent observations
and accepted baselines. Exact latest replay after restart reuses the
persisted adjacent sample rather than manufacturing a new rate. A stale,
conflicting, regressed or out-of-order observation cannot replace the last
good sample. A denominator change clears both counter baselines, including
the accepted counter, but retains the acceptance time for cooldown. Even
changing back to a previous total cannot resurrect an old milestone baseline.
Phase scopes are independent: a future producer must explicitly define phase
lifecycle and retirement; this module does not infer it from arrival order.

Only a trusted future sender can assert provider acceptance, and only for
the exact stored latest observation; repeats are idempotent and cannot move
the original accepted time. Superseded or fenced acknowledgement holds.
The future dispatch integration must serialize actual provider I/O against
observation/acknowledgement changes. Acceptance does not prove receipt on a device.

An explicit immutable terminal receipt can fence every phase/unit of one
exact operation attempt, including future-arriving progress for that
attempt. A different attempt is not suppressed by the old fence. Conflicting
terminal receipts or reuse of a receipt ID within a source hold. Only the
future authenticated terminal adapter may invoke fencing after validating
the receipt and terminal outcome; the fence itself is not evidence
verification, terminal event admission or authorization. A progress count
of 100% never creates a fence. No actual source activation, provider call,
terminal notification or timer change takes place in this increment.

Limits: 256 retained scopes, 256 terminal fences and a 32 MiB database cap;
capacity exhaustion fails closed without pruning. State is private (0600
and single link on POSIX); caller must use a private directory. No automatic
archive/purge, compaction, phase retirement or production restore is supplied.
The explicit event ledger archive remains separate from this progress database.
A reviewed backup/restore policy is required before live routing.

### Durable pending progress and retry (isolated, not routed)

The same private database now supports a transactional pending candidate per
scope. The explicit `queue` primitive records the observation and queues the
eligible candidate in a single SQLite transaction. Coalescing replaces only
the candidate; it preserves the retry count and next eligible time. A direct
baseline acknowledgement cannot bypass an outstanding candidate. `claim`
rechecks the exact latest observation, terminal fence, freshness and current
cadence/milestone policy, then persists its attempt and a 30-second claim token
before returning a neutral presentation rendered with the current profile.
It does not invoke any provider; the observation (not a provider-specific or
stale rendered payload) is persisted. Quiet or stale candidates cannot claim;
a fenced or superseded candidate cannot prevent another independent scope
from claiming. The candidate remains bounded by the existing scope limit.

Four attempts per outstanding scope, with 60/120/240/480-second backoff, are
consumed before network I/O could occur. New observations never automatically
rearm exhausted candidates. Failed or expired claims keep their retry
history; a token can only be settled within its claim window. An exact
provider acceptance updates the accepted observation and removes its pending
candidate atomically. An explicit terminal fence blocks subsequent claims
and acceptance even if a claim was outstanding. It cannot retract an
already-started external request. Future live integration must serialize
provider I/O with producer mutation/fencing, use a timeout within the claim
window, and treat a crash between remote acceptance and local settlement as
ambiguous; no exactly-once or device-receipt guarantee. No live call site is
added here.

Schema v2 adds the pending table without rewriting v1 baselines or fences.
Diagnostics read v1 as legacy without modifying it; an explicit primitive
transaction validates and migrates v1, then uses v2. Older code intentionally
holds on v2: do not roll back a populated state without reviewed preservation
and downgrade/restore guidance. The controller's reserved progress store is
currently uninitialized; deployment itself does not create or migrate it.
Diagnostics include pending, retry-budget-exhausted, and fenced pending
counts. The existing `--test-progress-state` acceptance now includes
coalescing, claim and retry settlement in a disposable database. No production
progress store, provider, source, timer or recovery operation is activated.

### Explicit phase retirement and separate progress archive

A trusted future producer can explicitly retire one scope (source, operation,
correlation, attempt, phase and unit) using an immutable receipt containing
that exact identity, latest sequence, SHA-256 of canonical latest observation,
receipt ID and occurrence timestamp. The receipt must match the stored latest
observation and not precede it. Exact replay is idempotent; a different
receipt, reused receipt ID within the source, unknown scope or wrong digest
holds. This is phase-level suppression only: other phases/units, and new
attempts, remain independent. A count reaching 100% or arrival of a new phase
does not imply retirement or operation completion. An authenticated adapter
must explicitly authorize the assertion. Retirement blocks further observation
mutation, queue claims and provider-acceptance settlement; outstanding claim
evidence remains retained, not rearmed or purged. An already-started remote
request cannot be retracted. Maximum 256 retirement receipts, no implicit reopen.

Private schema v3 adds the retirement table, migrating v1/v2 only on explicit
mutation, while diagnostics and archive export can read legacy state without
migration. Older code holds on v3; preserve populated state before rollback.

Progress archives use a separate private `sender/progress-archives` root,
four-bundle capacity, bounded consistent SQLite backup, canonical logical
digest over schema, observations, accepted baselines, pending retry/claim
metadata, terminal fences and retirement receipts, plus an exact file hash.
The receipt and claim history is sensitive. The restore rehearsal runs only
against a disposable database; it does not automatically restore, rearm, purge
or activate any production state. The archive contains the exact saved claims
and tokens; future production restoration requires reviewed replay/fencing,
clock and ambiguous-provider-acceptance reconciliation. A same-mount archive
is not an off-mount backup. Do not send archive bytes into chat.

When an actual progress database exists (not during the current isolated
rollout), the operator can explicitly export or verify under the same sender
identity and private mounted state boundary used for the existing event
ledger archive:

    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py progress-archive-export
    sudo -u quietmesh-notify /usr/bin/python3 -IB /usr/local/libexec/quietmesh-recovery-notify.py progress-archive-verify progress-XXXXXXXX

Use the returned archive name, not the placeholder. The diagnostics report
redacted progress archive inventory only, not content verification. The
existing `--test-progress-state` acceptance now rehearses retirement and
progress archive/restore in the disposable fixture. No production archive or
progress store is created by deployment. Future actual producer and provider
integration remain gated; no timer/provider or sampled policy change here.

### Serialized progress dispatch and source readiness (isolated)

The provider-neutral `dispatch_one` primitive now closes the local
claim-versus-terminal-fence/retirement race. It commits a bounded claim before
transport, acquires the same SQLite write transaction used by all progress
mutations, rechecks exact token, scope, latest observation, fence, retirement,
current policy and freshness, then holds that write transaction through a
single provider call and accepted baseline settlement. A fence/retirement
committed before the transaction prevents the call; one arriving while the
provider call is underway cannot retract that external request. Contending
writers may time out and must retry their own authenticated mutation rather
than bypass the lock. No network or provider callback is run on a missing or
ineligible pending state. The result is a redacted state, not a receipt.

A provider must use bounded I/O, return None only on acceptance, avoid
internal retries and never re-enter progress mutations. At least 20 seconds
of the 30-second claim window must remain on both wall and monotonic clocks
before dispatch. Late return, backwards clock, provider exceptions, or
non-contract return do not advance accepted state. Retry attempts persisted
before transport are retained; a lost acknowledgement or failed commit may
lead to a duplicate on later retry. The primitive cannot forcibly cancel an
arbitrary blocking provider callback; before real activation the adapter must
prove an overall bounded execution time, and controller scheduling must
serialize with the existing event/status sender. No claim of exactly-once
delivery, device receipt, or global provider ordering.

The deployed diagnostic exposes a dormant progress-dispatch posture,
`producer_contract_eligible=false`, `activation_authorized=false`, and
`live_dispatch_enabled=false`. No production caller invokes the new primitive,
no new provider credentials or timer changes, and no source is activated.

The parent P0 capture02 terminal publisher has accepted and uncertain paired
receipt shapes, but its v1 journal projection explicitly remains
delivery-ineligible. A consumer fixture verifies both shapes under the
existing shadow continuity contract: reported clear checks are observations,
uncertain remains uncertain, neither is admitted. A separate reviewed
trusted producer projection, exact cutoff and owner activation are required.
The existing `--test-progress-state` fixture now uses an in-memory mock
provider to rehearse ambiguous acceptance/backoff and exact settlement, with
no network or production delivery.

### Bounded provider and shared scheduler rehearsal

The dormant `BoundedGotifyProvider` invokes the existing validated Gotify
transport through one isolated Python worker. The fixed command contains no
application token, URL or message; the bounded JSON envelope is sent over
stdin, stdout/stderr are discarded, and no worker state is persisted. A
15-second subprocess timeout kills and reaps the direct worker; the existing
local route probe and HTTP timeout are retained. This bounds ordinary network
and DNS delays, not pathological OS process creation/termination delays or
provider-side processing after the request. Any timeout, worker failure or
nonzero exit means outcome unknown, never acceptance; the existing durable
attempt budget decides retry. There is no internal retry. The local route
probe is itself separately time-limited and performs no provider writes.

The same controller sender lock now covers the optional rehearsal path.
Explicit urgent delivery takes precedence, followed by sampled status; only
an idle cycle may attempt one progress delivery. An unresolved pending
explicit event (including backoff) or pending sampled status defers progress.
Exhausted terminal events remain visible but do not indefinitely block all
progress. New admissions can race the idle check; this is local sender
serialization, not atomic cross-ledger admission or provider ordering. A
trusted producer integration must coordinate terminal fences with admission
before live activation. Existing scheduled delivery uses the original
provider and never supplies a progress path, so no production behavior,
credential, timer, cursor, schema or restore setting changes. The offline
controller fixture exercises real shared lock contention and an isolated
worker rejection before network; hosted tests also exercise subprocess
timeout, redaction, payload mapping and scheduling gates. No real bounded
provider acceptance or device receipt is claimed.

### Paired terminal admission and bounded provider canary

A future authenticated terminal adapter can use `admit_terminal_page` under
the existing sender lock. Every newly eligible terminal receipt must supply
one explicit attempt fence matching source, operation, correlation, receipt,
occurrence time and terminal state. The attempt number is producer evidence,
not inferred from a count or run name. Holds, uncertain results, historical
and pre-cutoff events do not fence progress. A mismatched/missing/duplicate
fence holds the entire page. The replay digest includes the exact fence
mapping; a missing fence on exact replay holds rather than reconstructs it.

For paired admission only, the adjacent private SQLite files are opened in
one attached rollback-journal transaction, with FULL synchronous mode and
the same filesystem; WAL, other journal modes, unsafe paths and cross-device
files hold. This uses SQLite's multi-database commit mechanism rather than
two independently committed transactions. A write error rolls back both
event/cursor and progress fence; the private progress schema may already
have been initialized. Durability assumes a trusted local filesystem and
working SQLite/OS/storage sync semantics. The common sender lock prevents
provider dispatch while this transaction is running. A provider request
already in flight cannot be retracted. Separate ledger archives are not a
paired production restore protocol: coordinated backup/restore and eligible
producer trust remain prerequisites to production activation.

The deployment also installs a **static, manual-only** canary service with
the same isolated credentials and sandbox as the original sender. It has
no timer, automatic restart or install target. Only an explicit operator
invocation sends a clearly synthetic notification using the 15-second
bounded worker. It holds the sender lock but never writes source cursors,
event/progress ledgers or sampled status; no MCP observation is triggered.
The canary ID is logged, and a successful process means HTTP acceptance,
not phone receipt. A failed/ambiguous attempt is not retried automatically;
check the phone before deliberately repeating it.

After reviewed rollout, run the isolated combined test first:

```sh
sudo bash scripts/quietmesh/notify-accept.sh --test-progress-state
```

Then, only when ready for an actual synthetic phone notification:

```sh
sudo bash scripts/quietmesh/notify-accept.sh --test-bounded-provider
```

This latter command checks the sealed program and static loaded unit before
starting it. The original sender and both timers are unchanged; source
activation and real operation-progress dispatch remain disabled.

### Coordinated paired archive and eligible producer contract

A manual paired archive captures the event/cursor ledger and progress
ledger in one private bundle with a single canonical manifest. The shared
sender lock and SQLite rollback-journal write reservations on both adjacent
databases prevent writes while read-only backup handles copy and verify them.
Both physical file hashes, logical projections, and the explicit terminal
event-to-attempt-fence joins are checked. An absent progress database before
source activation is recorded as `not_initialized`, not created or treated as
a verified empty production database. A source cursor with absent progress
state is a hold. Future activation must initialize the progress ledger first.
An explicitly marked paired event missing its fence is a hold; independent
older (unmarked) events and fences are not assumed to be paired. Existing v1
individual archive formats remain readable.

A restore rehearsal copies both components to disposable adjacent paths and
rechecks logical hashes, terminal joins and absence semantics. No production
state is replaced, no automatic pruning, credential export, or off-mount
copy occurs. The archive remains on the state filesystem and contains private
event/evidence data; move a verified bundle to an approved private independent
backup target before relying on it for filesystem-loss recovery. Pair restore
authorization and quiescence/reconciliation of external provider acceptances
remain separate gates. Do not restore a lone component of an activated pair.

Operator checks, after owner-reviewed deployment:

```sh
sudo bash scripts/quietmesh/notify-accept.sh --test-paired
# Explicit production-state backup plus disposable restore; no delivery:
sudo bash scripts/quietmesh/notify-accept.sh --backup-paired
```

### Parent handoff: separate authenticated eligible snapshot (proposed v1)

The parent owns the producer and its authorization. Existing
`quietmesh.terminal-snapshot.v1` and `terminal_journal` are read-only and
delivery-ineligible; neither the native origin label, aggregate success nor
a digest alone authenticates a deliverable event.

The consumer implements a separate local, application-neutral
`quietmesh.notification.eligible-snapshot.v1` contract, pending parent review
and explicit provision. For the recovery producer the proposed fixed path is
`/var/lib/quietmesh-notification-source`: root-owned non-writable-by-others
directory, root-owned mode 0444 `stream-id` (32 lowercase hex plus newline),
runner-owned, quietmesh-notify group, mode 2750 `public` directory, and
`public/eligible.json` mode 0640, same producer/group, regular single-link
file, atomically published. Parent must separately validate its trusted
ancestry/ACLs, producer policy, and local identity. No new ACL, path, producer,
service or permissions are provisioned by this notification PR.

The snapshot has exact fields `schema`, `source` (proposed
`quietmesh.recovery-terminal`), `stream`, `published_at`, and `rows` (maximum
512, 2 MiB total canonical compact sorted UTF-8 JSON plus newline, no duplicate
keys). Each row is exactly `{"row": <notification_source v1 row>, "fence":
<exact progress fence or null>}`. All cursors are contiguous starting at 1.
Native eligible rows use the existing normalized receipt contract and
source identical to the stream source. Historical/synthetic excluded rows
remain explicitly ineligible; unknown native eligibility holds. Each actual
terminal completed/failed projection must include a matching fence with
source, operation_id, correlation_id, exact attempt, receipt_id, outcome,
occurred_at. Held/uncertain/action rows must use null fence. IDs immutable,
distinct across stream, no duplicate terminal attempt. Progress producer
must use the same operation/correlation/attempt identity; routine sampling
cannot establish it. The producer supplies stable event/observation/emission
times and independently checked evidence, not inferred from the audit view.
Heartbeat publication must be current within 300 seconds, without modifying
any existing row; append-only, no truncation/replacement or silent rotation.

Review reads only this fixed path under sender identity and reports an exact
candidate initial cursor, prefix hash and cutoff timestamp with
`activation_authorized=false`. The consumer requires separately authenticated owner approval and explicit
cursor initialization through the owner cutover below. Start after the entire approved
head, skip events occurring before the fixed cutoff even if published later,
and bind the complete prior and next prefixes into the durable last-page
digest. A later change to any earlier row, shrink, replacement stream, stale
publication or mismatched approved cutoff holds. Terminal event, cursor and
attempt fence commit together; no schema migration. The producer must
publish new verified receipts, not republish historical recovery as live.
The owner-approved polling path is shipped but disabled by default. Native
producer provisioning, explicit activation and a native terminal phone
receipt remain separate acceptance gates.

```sh
sudo bash scripts/quietmesh/notify-accept.sh --review-trusted-source
```

Normal result before producer provision is `not_provisioned`; this is not a
failure of Gotify or a request to change the legacy audit eligibility flag.

### Owner-approved native terminal cutover

The sender now checks a **separate eligible producer** each normal timer tick only
after explicit owner activation. The older v1 journal stays read-only and is
never promoted. This does not activate operation-progress observation or
dispatch. No new timer, credential, tunnel, or recovery execution is needed.
Deploying the code alone does not authorize admission.

The companion producer rollout may install a separate inactive admission
timer and cutover script. Choose **one** admission mechanism. For this sender
path, do not run `quietmesh-eligible-cutover` or enable
`quietmesh-eligible-consume.timer`. An existing alternate
`/var/lib/quietmesh-notification-source/approval.json` is a hold for this
path; do not remove it to force activation. Reconcile with the operator first.

After an eligible producer has been independently deployed, verify its local
owner/group/mode, stream identity, exact schema and fresh publication using:

```bash
sudo bash scripts/quietmesh/notify-accept.sh --test-activation
sudo bash scripts/quietmesh/notify-accept.sh --review-trusted-source
sudo bash scripts/quietmesh/notify-accept.sh --backup-paired
sudo bash scripts/quietmesh/notify-accept.sh --prepare-activation
```

Review the printed candidate (source, stream, existing row count/cursor, prefix
hash and prospective cutoff). Only authorize the exact candidate, not a
guessed cursor. Copy its printed candidate SHA-256 within 15 minutes:

```bash
sudo bash scripts/quietmesh/notify-accept.sh --activate-trusted-source CANDIDATE_SHA256
```

The root-owned configuration directory `/etc/quietmesh-notify` is created by
explicit preparation, not deployment. The sealed installed program publishes
a root-owned pending approval, initializes the cursor under the existing
sender identity and shared sender lock, then atomically publishes the active
approval. A failed/interrupted initialization remains pending; retry the
same explicit digest after resolving the hold. An already active approval
cannot be overwritten or initialized again. Scheduled ingestion never
initializes a cursor or recreates a missing pair. Initial review excludes
the entire existing prefix, and later historical occurrences before the
cutoff are skipped. An append-only fresh snapshot is required on each poll.
One bounded page is admitted under the normal sender lock before urgent
delivery; no source credentials or provider payloads are printed. Source
holds are redacted and do not prevent existing queued or sampled delivery.
A successful provider HTTP response is not proof of device receipt.

Inspect with `--read-only` (local approval/cursor state) and
`--review-trusted-source` (current upstream freshness and candidate).
Pause/resume **future admission** without clearing the cursor or queue:

```bash
sudo bash scripts/quietmesh/notify-accept.sh --pause-activation
sudo bash scripts/quietmesh/notify-accept.sh --resume-activation
```

A tick already in flight may finish; queued notifications continue normally.
Resume verifies the original approval and paired state rather than resetting
the cursor. Preserve the root approval separately in authorized host backups;
paired archives contain the event and progress ledgers, not root configuration.
Production restore is not automated: restoring an earlier pair may replay
provider-accepted events, so do not restore or reset an active pair without
explicit reconciliation. Capacity remains bounded; no automatic compaction,
stream rotation, or historical fallback. A real post-cutoff native operation,
provider acceptance, phone receipt, duplicate suppression and boot persistence
are required before declaring end-to-end production acceptance.

### Troubleshooting the first cutover

The notification playbook installs the consumer only. A review result of
`not_provisioned` requires the separate parent producer playbook after the
sealed MCP release is active; it is not a successful eligible review. Check
the publisher service/timer, the fixed source root and publication, and then
repeat `--review-trusted-source`. Explicit producer review now exits nonzero when the producer is absent or
not ready, even if its read-only probe executed successfully. Do not prepare
or approve a cutoff until review succeeds. If preparation holds there is no candidate digest to approve;
do not paste the literal placeholder. The activation command now reports
fixed, redacted categories for missing producer/stream/publication, stale
heartbeat, invalid ownership, missing/expired candidate and digest mismatch.
No category relaxes the trust check or authorizes an event.

### Authenticated progress producer contract (read-only review)

The parent producer may publish `public/progress.json` under the same
`/var/lib/quietmesh-notification-source` root, stream identity, OS owner/group
and atomic canonical JSON convention as `eligible.json`. Maximum 2 MiB,
256 current scopes, exact `quietmesh.notification.progress-snapshot.v1`
fields:

- `schema`, `source`, `stream`, `published_at`;
- `terminal_cursor` (the entire current eligible terminal head row count);
- `terminal_prefix_sha256` (the exact existing terminal prefix digest);
- `observations` (latest unique scopes, each a validated
  `quietmesh.notification.progress-observation.v1`).

Publish progress after the terminal heartbeat from the same evidence epoch,
with an immutable terminal prefix. Use the exact native operation/correlation/
attempt identity that terminal fences use: no fabricated totals, inferred
attempts, or aggregate recovery counters. Sequence and observation timestamps
must be stable/monotonic per scope; a heartbeat must not rewrite old sample
timestamps. An empty list is a valid no-active-progress observation, not
terminal success. Omission is not retirement or proof of completion. Never
include an attempt already fenced in the terminal head. Stale observations
are counted but must never be eligible for delivery. Terminal and progress
publication must each be fresh within 300 seconds; a mismatched head or
inconsistent publication epoch holds until the next coherent snapshot.

```bash
sudo bash scripts/quietmesh/notify-accept.sh --review-trusted-progress
```

This review validates metadata, stream, exact terminal prefix, unique scopes,
timestamps and terminal fences. It exposes only counts and the prefix/stream
identity, and does not initialize state, queue an event or activate progress
delivery. The remaining live progress dispatch wave must bind a separate
explicit owner gate to the terminal authorization, catch up the terminal
cursor first, and dispatch only fresh scopes actually present in the current
authenticated snapshot. No stale pending progress should be sent while the
producer is absent, held or no longer advertises that scope.

### Owner-gated authenticated operation progress

The terminal source and sampled status retain their existing authority and
priority. Operation progress uses the separate authenticated `progress.json`
snapshot from the same fixed producer root. A matching terminal journal head,
fresh observation, exact durable terminal cursor/prefix, and an intact paired
ledger are required. Publication alone does not authorize progress delivery.

Deploy with the existing notification playbook, preserving the selected
milestone configuration. Run `sudo bash scripts/quietmesh/notify-accept.sh --test-live-progress`
for a temporary, mock-provider end-to-end rehearsal. No production state or
phone delivery is attempted by this test.

Once the parent producer is installed and its coherent publication verified:

1. `sudo bash scripts/quietmesh/notify-accept.sh --review-trusted-progress`
2. `sudo bash scripts/quietmesh/notify-accept.sh --prepare-progress-activation`
3. Review the prospective cutoff, stream and terminal prefix. Within 15 minutes,
   run `sudo bash scripts/quietmesh/notify-accept.sh --activate-progress SHA256`
   with the displayed candidate digest. This writes a separate owner approval,
   only after the sender identity verifies the exact paired ledger and source.
4. Check `--read-only` and the next genuine phone receipt. An empty but valid
   snapshot is permitted; it cannot cause a notification.

The existing sender serializes terminal admission and delivery before sampled
status, then at most one bounded operation progress attempt per tick. It
rechecks the source, current exact observation, terminal cursor and owner gate
immediately before delivery. A terminal backlog, unavailable, inconsistent or
stale source, missing state, omitted scope, pre-cutoff observation, or exhausted
time budget cannot authorize progress. Omission does not retire a scope or
erase its retry history. A transport already in flight may complete if the
source or owner gate changes; an ambiguous provider result is not acceptance.
The observer's existing 15-minute cadence and configured milestone policy
apply; normal delivery does not require an LLM.

Use `--pause-progress-activation` to pause only this route and
`--resume-progress-activation` to revalidate and resume without moving the
cutoff or clearing state. Pausing the terminal source also prevents progress
dispatch; it does not reset the independent progress approval. Never fabricate
an approval, initialize a missing ledger, or restore one half independently.
Rollback to the preceding release stops live progress routing while keeping
the durable ledger and owner marker; pause explicitly before rollback so a
subsequent upgrade cannot silently resume progress.
