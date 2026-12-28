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
