# Controller custody audit

After boot-evidence and exact completed receipt copies have passed, audit the
selected copies with controller-custody-audit.py as the runner owner. Supply the
admitted state UUID, exact boot directory name and receipt name/SHA256 pairs.
No recursive discovery, migration, writes, service changes, deletion or backup
claim. A missing or drifted copy is HOLD, not permission to repair it.

The independent remote endpoint uses an owner-established private Unix socket
forward and separate client registration. Keep that transient socket in the
user runtime directory, not SD; keep reviewed descriptor and source under the
approved /srv operator role, not notification state or active gateway config.
No server SSH policy, ingress, credential, connector or service modification is
authorized by this documentation. Native PVE/PBS activation still requires the
existing storage-specific maintenance contract and explicit owner clearance.

## Remote endpoint registration custody

A separately admitted private `remote-endpoints` operator SD role can store
exact registration descriptors after a live remote probe. Use the existing
role helper with `--role remote-endpoints`; review first, then apply.
The registration copy helper accepts only the caller's private
`/run/user/UID/qm-reg.RANDOM` directory containing `registration.json`.
Pass `--source`, `--sha256` and `--state-uuid`; review by default, then
`--apply` to copy. No socket, credentials, live configuration or service
changes. Descriptor custody is not proof of peer authentication, remote
connectivity, durable tunnel or independent backup. No cleanup or active
migration is authorized.
