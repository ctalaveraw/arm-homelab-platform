# Notification route authority and deployment naming compatibility

The route authority is installed by the notification playbook. The same
existing sender service selects the original Gotify route only when both
root control and persisted authority are absent; a managed route requires
independent pin agreement. Installation alone creates neither control nor
authority and does not switch providers or enable timers.

## Persisted generation contract

The host creates an authority session with the exact
existing sender lock (state.json.lock) and an already private sender
directory. The implementation uses a fixed sibling file
provider-authority.json. It is not created by installation or normal
delivery. No separate lock, new state mount or implicit directory creation.

- First generation explicitly authorized; no automatic discovery or adoption.
- Each prospective transition checks the expected authority digest, exact
  fresh snapshot, plan expiry, chain and target generation; a host-provided
  trusted approval callback must accept the request.
- Capture and review repeat after authorization before publication.
- Generation history records route/configuration, previous record, plan
  and approval digests, not tokens or event bodies; only current route
  config is stored. Limit 256 generations and 512 KiB, with no auto-prune.
- Owner-private file validation, exclusive staging, fsync, no-replace
  initial admission, atomic replacement for transitions and directory
  fsync. Publication failure after the replace/link boundary is outcome
  unknown; reread under the same lock, never blindly retry.
- A staged remnant holds subsequent dispatch and transitions; preserve
  for explicit reconciliation, no automatic cleanup of prior attempts.
- Rollback requires an actually recorded earlier route identity, advances
  another generation and does not restore ledger or progress state.

Digests detect accidental disagreement; they are not signatures or a
trusted monotonic counter. The authoritative expected head and approval
must be supplied from a separate trusted host control boundary. A privileged
actor or complete rollback of both state and trusted pin cannot be defeated
by this local hash chain. The library does not authenticate the host callback,
establish capture provenance, quiesce external producers or validate a
credential revision independently. Private route configuration must not
embed credentials in URLs, references or paths.

A host can bind a route to an authority head inside the existing lock.
The guard expires when the session ends and holds on a generation/head
change. The routed_delivery_cycle fixture uses the same terminal-first
arbitration as the legacy sender, passes the same bounded provider to
explicit, sampled and host-supplied trusted progress dispatch, and refuses
legacy sampled payloads before any admission or delivery. Production
progress still requires the existing independent producer/fence checks;
the injected callback is a host integration boundary, not their replacement.

Before live managed route selection, the independent maintenance clearance,
backup v2 with authority-aware validation, separate root pin, quiescent
cutover and bounded synthetic phone acceptance remain mandatory. The legacy
route is still the first baseline deployment; see the dedicated managed
route runbook below.

## Naming and reference compatibility

Responsibility-based names are preferable to conversation-wave names, in
line with the [repository naming policy](quietmesh-repository-naming.md).
Python library names use snake_case; operator scripts and systemd units use
kebab-case. Treat existing installed identifiers as APIs.

| Source | Existing installed target / consumer |
| --- | --- |
| scripts/quietmesh/recovery-notify.py | /usr/local/libexec/quietmesh-recovery-notify.py; sender and canary |
| scripts/quietmesh/notify-sample.sh | /usr/local/libexec/quietmesh-notify-sample; sampler |
| scripts/quietmesh/notify-accept.sh | Existing operator acceptance entry point; exact source/installed-byte comparisons |
| notification_*.py used by the deployed sender | Same module basename under /usr/local/libexec |
| quietmesh-notify-*.service / .timer | Existing systemd unit identities, including timer defaults |
| state.json, state.json.lock, events-v2.sqlite3, progress-v1.sqlite3 | Existing state and lock identities; do not rename |
| portable-p2-offline-accept.sh | Parent workstation compatibility wrapper to portable-capability-acceptance.sh |

The parent rename is only for an offline helper. The notification wiring
regression verifies the Ansible source/destination map and acceptance
comparisons, top-level installed Python import closure, unit entry points,
timer edges, activation settings and the parent compatibility alias.
It copies the exact baseline installed program set into disposable scratch
and runs the existing isolated provider self-test under its installed
name and Python -IB. No systemd access or real delivery is performed.
The installed route library is now included in the exact import/reference
closure. The source bundle utility is still excluded from the sender.

Run on a reviewed workstation checkout:

```bash
python3 -m unittest discover -s scripts/ci/tests -p 'test_quietmesh_notification_wiring.py' -v
python3 -m unittest discover -s scripts/ci/tests -p 'test_quietmesh_notification_route_authority.py' -v
```

These are source/reference and mock/disposable-state checks. They do not
establish that an installed host has the latest files; that is the existing
operator acceptance test after maintenance clearance. Future renames of
runtime code must audit both repos, preserve existing entry points or use
an explicitly versioned migration, test old and new paths and rollback,
and preserve state, identity and lock contracts. Renaming documentation
alone does not require a service change.

## Independently pinned host control (offline library)

`notification_route_control.py` adds a read-only host control boundary. A
root-owned canonical location and non-group/world-writable ancestor chain
are required; the control file is a single-link regular file with restricted
mode. The host binds an exact independently reviewed authority head, bounded
credential reference/revision/slot mapping and secret-byte digest. The
optional grant binds the exact initialize/switch/rollback request and expires
within five minutes. A grant is not a signature, and the host OS/root trust
boundary remains required. The controlled root provision helper publishes only explicit grants and
pins, and the service reads exact named systemd credential slots. No secret
discovery, secret value output or automatic pin promotion is supplied. A credential revision mismatch,
control change, expired grant or stale head holds without fallback. The
credential digest and slot configuration are private, not evidence to publish
or Git configuration.

The managed routed sender uses the independent control guard and rechecks it
before provider construction and again before dispatch. Initialize/transition
does not silently update the independent root pin: review the published head
and separately promote the root control record. Until both agree, the routed
sender holds. This is intentionally not a cross-file atomic commit; a crash
between publication and pin promotion requires explicit reconciliation.
Existing Gotify service wiring and credentials are unchanged.

The independent backup helper captures route authority plus any neutral
sampled status state under the existing sender lock when authority exists.
An incomplete authority publication or incompatible sampled pending state
holds. The v2 checkpoint binds and rehearses these extra bytes in disposable
scratch. The independent root pin, grants, credential digests/bytes and live
producer freshness are not backed up or restored by this feature. Retain
control and actual credentials through their separate private custody.
Production managed selection is opt-in via explicit publication, never merely by installation.
See [managed route activation](runbooks/quietmesh-notification-managed-route.md).
