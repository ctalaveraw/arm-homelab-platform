# Offline notification adapters and portability

This review-only wave extends the existing notification delivery protocol
without changing its source contract or default Gotify configuration.
Parent MCP P2 providers observe capabilities; these adapters deliver already
rendered notifications. Neither registry imports the other. No dynamic
plugins, MCP tool naming, host-specific state, or LLM is required.

## Supported adapter contracts

| Adapter | Payload / acceptance | Current integration |
| --- | --- | --- |
| Gotify | Existing priority and application token, HTTP acceptance | Existing controller deployment |
| HTTPS webhook | Versioned neutral JSON envelope, HTTP 2xx | Reviewed library only |
| ntfy | JSON topic, title, message, mapped priority; HTTP 200 | Reviewed library only |
| Local log | Private atomic POSIX file commit and directory sync | Reviewed library and isolated rehearsal |

New remote adapters accept only an operator-selected HTTPS endpoint and
explicit bearer token. ntfy uses the root URL and a narrowly validated
topic (see [ntfy JSON publish](https://docs.ntfy.sh/publish/#publish-as-json)).
No URL credentials, query tokens, anonymous topic, ambient proxy, redirect,
or TLS verification bypass. Do not send sensitive operational content to
a service until its access policy and data custody are independently
accepted. The generic webhook envelope is defined in
`schemas/notification-presentation-v1.json`. It does not confer source
authentication; it contains presentation, not delivery identity or approval.
A 2xx/200 acknowledgement establishes only the configured endpoint's
acceptance, not downstream processing, device receipt or exactly-once
delivery. The ntfy instance may reject oversized content; no silent truncation.

Adapters use a single subprocess attempt with a 15-second timeout and no
adapter-internal retry, bounded 64 KiB encoded payload, and credential
envelope over stdin only. No secret or destination in CLI arguments or
worker output. A failed or timed-out worker is outcome unknown; the existing
scheduler owns bounded retry, not fallback to a second provider. The sender
now also rejects non-None adapter return values before settling explicit and
sampled status; progress already rejects them. Gotify retains its existing
transport and legacy pending payload handling.

The local log is POSIX-only (private owner-controlled local filesystem,
mode 0700 directory, 0600 regular files). It uses an existing directory,
nonblocking directory lock, fsynced content, no-overwrite publication,
and directory sync. It never creates the directory or prunes records.
At most 1024 entries of up to 64 KiB; unexpected entries, interrupted
staging files or unsafe ownership hold. Each acceptance is a unique
attempt record, not a global event ID; a crash after commit and before
ledger settlement may cause duplicates. It requires a local filesystem
supporting the used POSIX primitives. Local acceptance is not phone receipt.
Remote adapter libraries do not import the POSIX-only lock until needed.

## Workstation-only acceptance

From the reviewed checkout on a workstation (not the recovery host):

    python3 -IB scripts/quietmesh/notification_portable.py catalog
    python3 -IB scripts/quietmesh/notification_portable.py rehearse

The standalone subset is notification_portable.py, notification_core.py,
notification_provider.py and notification_adapters.py. Copy these reviewed
files together into a private workstation directory and use Python 3.9+
with SQLite and standard-library TLS. No dependencies or interpreter
bundled. The synthetic local rehearsal uses ephemeral private scratch,
the real urgent ledger, local worker, duplicate admission suppression and
both remote mappings. No external HTTP request, actual event, credential,
production DB or provider callback. Windows/non-POSIX can use catalog and
preview; the local log/rehearsal requires POSIX. Real Android, ARM and
external provider acceptance remain separate target tests.

For offline preview of an owner-supplied exact event:

    python3 -IB scripts/quietmesh/notification_portable.py preview --profile concise < private-event.json

Output is the actual rendered message; keep it private. This does not prove
the event's provenance or enqueue it.

## Provider cutover admission preparation

There is intentionally no selector, configuration installer, or production
transport switch in this wave. An offline review uses a saved redacted
notification diagnose-deployed JSON object (not the surrounding shell log).
Supply only the private local copy, not credentials:

    python3 -IB scripts/quietmesh/notification_portable.py review-cutover ntfy < private-status.json

A hold flags unsettled urgent, sampled or progress state, including
provider-specific legacy Gotify wire payloads. Missing or invalid required
fields fail closed. The review digest binds only the allowlisted summary,
not live state or credentials. A clear offline snapshot is not clearance:
the report does not authenticate the source, prove freshness, quiescence,
destination authorization, or authorize switching. Existing sender state
and accepted IDs remain pinned; do not replay, reset or translate old
Gotify wire payloads to another provider.

After separate storage clearance, review an explicit provider configuration,
destination and credential boundary, quiesce the sender using the existing
lock and approved pause, archive paired state and verify independent copy,
reconcile unsettled provider acceptances, and use an explicitly authorized
isolated canary before any prospective cutover. Provider-specific legacy
payloads stay with Gotify; do not silently reroute old attempts. A future
production selector must bind the approval to a fresh exact snapshot and
one destination generation, with rollback and no concurrent delivery.
No default provider change, deployment, timer action, cutover, restore or
new durable PVE artifact is included here.

The stricter explicit/sampled callback contract is part of the existing
sender files, not the dormant adapters. If the owner elects to deploy it
later, include the existing notification playbook in the coordinated
maintenance window, preserve the loaded policy/profile/milestones and
existing timers, and rerun the isolated notification acceptance checks.
This document is not maintenance clearance.

## Generation-bound provider review

The later source-only [provider transition contract](quietmesh-notification-provider-transitions.md)
adds a bounded route factory, redacted configuration identities, expiring
exact-snapshot switch/rollback plans and deterministic source-bundle
verification. The original four-file rehearsal remains supported; the
seven-file manifest includes the additional route and bundle modules.
No production selector is installed.
