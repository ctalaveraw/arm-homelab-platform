# Native activation and operator custody

Offline review does not grant a storage maintenance window. Do not activate
PVE/PBS while census, reconstruction, release, backup or other storage work
is running. Use the existing placement-aware native-release-stage verifier.
No host placement is created by activation. The separate PBS-only
`native-release-stage.py --prepare-engineering` mode can provision the
reviewed engineering role after maintenance clearance; it never creates
the control directory or a producer lock. PBS staging uses an 8 GiB
root free-space floor; PVE retains 40 GiB.

The existing PVE activation command is unchanged. The PBS variant requires
`--role pbs`, the PBS host identity and root filesystem UUID, exact sealed
revision/manifest/prior installed hash, and **an existing, independently
verified, root-owned lock used by all participating PBS storage producers**.
Supply `--pbs-lock`, `--pbs-lock-device`, `--pbs-lock-inode`,
`--pbs-all-producers-cooperate` and `--owner-maintenance-confirmed`.
No default PBS lock is guessed or created. If the storage owner has not
established this contract, HOLD. PBS checks the installed vault mount guard,
read-only vault settings and empty task list before and after activation.
A review-only execution does not change timers or code. Existing LVM/ACL
policy is preserved; acceptance requires fresh snapshot parity and PBS
inventory sections. Unit continuity compares the exact interpreter, role,
LVM flag and error policy, not systemd last execution timestamps or PID.
The raw ExecStart record remains in rollback evidence; malformed or changed
commands still HOLD. No capture, release or datastore write is authorized.

Controller boot evidence role missing is an expected review disposition.
Use the already reviewed controller-evidence-role helper with `--apply`
to create only private runner-owned directories on the admitted SD UUID.
Then use controller-evidence-copy as runner with the exact original
boot evidence directory and `--maintenance-closed`. Keep originals.
For completed preflight evidence, prepare the `recovery-receipts` role
using the same helper with `--role recovery-receipts`. Supply the *exact*
preflight receipt basename and its SHA-256 to controller-receipt-copy.py.
It rejects capture/release-authorized receipts and collisions. No bulk
or recursive migration, symlink traversal, chmod repair, deletion or active
state redirection. An SD copy is not independent backup custody.
Other live roles (credentials, notification queue, current producer ledgers,
runtime and repository checkout) are not migrated by these commands.
Their actual dependencies must be inventoried and cut over with the
respective service owner in a future maintenance window.
