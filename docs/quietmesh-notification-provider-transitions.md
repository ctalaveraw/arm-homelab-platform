# Notification provider generations and transition review

This is an offline, source-only extension of the existing delivery boundary.
The default production sender still uses Gotify, existing systemd settings,
and the current ledger, progress state, sampled status and credential paths.
No selector is installed on the controller and no new service is enabled.

## Route contract

One route has exactly one provider and one positive generation. A generation
changes on destination/provider or credential revision change. Configuration
contains a credential reference and revision, not the secret. The host
credential resolver must enforce that revision; no environment fallback,
credential file discovery, or dynamic imports are permitted in the library.

Example private configuration (synthetic endpoint, not a usable credential):

```json
{
  "schema": "quietmesh.notification.route.v1",
  "generation": 2,
  "provider": "ntfy",
  "destination": {"url": "https://notify.example.invalid/", "topic": "fixture"},
  "credential": {"ref": "notify-ntfy", "revision": "v1"}
}
```

The runtime validator applies stricter endpoint and path rules than the
structural JSON schema. Gotify retains its existing controller-local IPv4
HTTP exception on port 8080; the worker still checks kernel local routing.
Webhook and ntfy use verified HTTPS, no redirect or ambient proxy. Local
log requires an existing private POSIX directory, never creates or prunes
one. Do not use a recovery host /srv directory or protected backup mount
as a target merely because the path validates.

```bash
python3 -IB scripts/quietmesh/notification_portable.py route-identity < private-route.json
```

Only generation, provider kind and normalized configuration SHA256 are
returned. Protect the input and digest as private operational metadata;
hashes are not encryption or signatures. A host-owned sender can construct
a BoundRoute with the explicitly expected configuration digest, a guard
that obtains the current authorized generation digest, and a revision-aware
credential resolver. The host must own the same exclusive sender lock
through preflight, provider I/O and durable settlement. The adapter checks
the guard before credential resolution and again before the bounded send.
A guard mismatch, unavailable credential or ambiguous delivery never
falls back to another provider. No direct legacy wire-payload send exists
on this interface. This is a library integration seam, not a production
activation tool; existing scheduler integration remains unchanged.

## Offline switch / rollback review

Use a private JSON request with exactly these fields:

- `current`: current route configuration.
- `target`: new configuration, exactly current generation + 1.
- `status`: exact saved redacted diagnose-deployed JSON (not shell output).
- `captured_at`, `reviewed_at`: caller-supplied UTC epoch seconds.
- `intent`: `switch` or `rollback`.
- `prior_config`: null for a switch, exact prior route for a rollback.

Rollback creates a **new** generation matching the prior destination and
credential revision. Do not restore an old ledger, reset source cursors,
retry an accepted event, or reuse a generation number. A credential
rotation requires an independently reviewed new route configuration.

```bash
python3 -IB scripts/quietmesh/notification_portable.py plan-transition < private-request.json
```

The result binds the exact canonical JSON snapshot, current and proposed
route digests, queue summary, intent, prior config digest, review timestamp
and its own plan digest. Unsettled urgent, sampled or progress work,
exhausted attempts, legacy pending payloads, and a stale/future timestamp
hold. The review window is at most 300 seconds from capture. This checks
the supplied timestamp only; it does not authenticate capture time, prove
live quiescence or independently verify credentials.

For verification provide another private request with exactly `plan`,
`current`, `target`, `status`, `now` (UTC epoch seconds), and `prior_config`.
Verification recomputes the plan and rejects changes to any bound input,
expired evidence or held plan.

```bash
python3 -IB scripts/quietmesh/notification_portable.py verify-transition < private-verification.json
```

Even a verified plan returns activation_authorized=false. There is
deliberately no command to apply a plan or set production state.

## Portable source handoff

From the reviewed repository on a workstation, produce a deterministic
seven-file manifest:

```bash
python3 -IB scripts/quietmesh/notification_portable.py bundle-manifest
```

The manifest names exactly the source files needed for route review,
provider adapters, rendering, ledger rehearsal and bundle verification,
with byte lengths and SHA256 digests. It contains no runtime state or
credential files. Preserve a manifest from a trusted pinned Git revision
separately from the source copy. Copy the listed files together privately
and verify against that expected manifest:

```bash
python3 -IB scripts/quietmesh/notification_portable.py verify-bundle < trusted-manifest.json
python3 -IB scripts/quietmesh/notification_portable.py rehearse
```

Verification checks regular bounded source files, not the authenticity
of the manifest or Python interpreter. Do not execute an untrusted
copied verifier as a trust bootstrap. Independently verify its bytes from
the pinned Git source first. Python 3.9+ with SQLite and stdlib TLS is
required. Remote adapters and offline planning require no POSIX lock;
local-log dispatch and its rehearsal require POSIX. No actual Android,
Windows, remote transport, or physical ARM acceptance is established
by these source checks.

## Future maintenance sequence (not clearance)

1. Obtain affirmative storage terminal reconciliation and separate
   maintenance approval. Preserve the reviewed /srv placement taxonomy.
2. Pause the existing sender using its reviewed operational procedure,
   reconcile sampler/producer freshness, establish exclusive ownership,
   and take a fresh independent full checkpoint with restore rehearsal.
3. Confirm exact event, progress and sampled state are settled, establish
   the current authoritative route, and bind a new generation to the
   actual reviewed secret reference and revision.
4. Review the fresh transition and destination permissions; independently
   approve a synthetic, isolated provider canary. Do not infer phone
   receipt from an HTTP acknowledgement.
5. A future host integration must persist the authoritative generation,
   atomically bind its approval to fresh state under the existing lock,
   and recheck before each dispatch. Only then consider a prospective
   switch. Never replay accepted events to test the new target.
6. On ambiguity hold, reconcile and preserve durable retry/receipt state;
   no automatic fallback. A rollback is another prospective generation
   with another fresh review, not a restore of old production state.

See [operational closeout](runbooks/quietmesh-notification-operational-closeout.md)
for the independent backup, genuine phone/progress/fence and boot gates.
Nothing here grants deployment or maintenance permission.

The dormant [route authority and sender integration library](quietmesh-notification-route-authority.md)
adds private generation persistence and reuse of the existing sender lock.
It still does not install or activate a provider selector.
