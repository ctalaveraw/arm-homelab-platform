# Native QuietMesh release build

The ARM platform owns the host build and service lifecycle; the MCP repository
owns application code, dependency locks and application tests. The build
stage does **not** activate a release or touch the running tunnel.

## One-command approved storage rollout

After reviewing and merging the MCP and platform PRs, on the development
workstation update the ARM checkout to main and run in a foreground terminal:

```sh
bash scripts/quietmesh/stage-release.sh --rollout /path/to/mcp-control-plane-infra
```

This explicit rollout mode fetches MCP main from the existing canonical
GitHub remote (github or origin), accepts repository-specific SSH aliases only
when OpenSSH resolves them to github.com or ssh.github.com, resolves the immutable commit, archives
only tracked source, computes the source SHA-256 and transfers the archive
with SSH host identity checking. It opens a foreground controller SSH
session, fast-forwards the clean platform main checkout, and calls the
existing storage rollout helper. Its build, activation, observer upgrades,
dedicated PBS audit identity provisioning, PBS LVM opt-in and local acceptance
checks remain unchanged. Normal SSH/sudo authentication remains interactive.
The optional third argument is a full reviewed commit SHA on fetched main.

If both repositories already exist on the controller, run the same command
there as runner from /srv/platform; the archive is staged locally, without
a self-SSH session. The helper does not install Git credentials or clone the
private MCP repository for the operator. It needs existing access to both
repositories, pinned host keys and the existing site setup.

The current site's defaults are the already-installed uv builder and
pve01-install-media-20261220.json. Override them with QUIETMESH_UV_PATH and
QUIETMESH_EVIDENCE_FILENAME if those locations change. The build still
checks the pinned uv version and archive identity independently. The
staged archive and printed receipt remain available on the controller if
rollout fails. No passwords or API tokens are passed as arguments.

The manual build-only and activation workflows below remain available.

## 1. Stage a reviewed Git commit

On the development workstation, update the ARM and MCP repositories to their
reviewed commits. From the ARM repository, run in the foreground:

```sh
bash scripts/quietmesh/stage-release.sh /path/to/mcp-control-plane-infra FULL_COMMIT_SHA
```

The helper creates a Git archive of that commit (not the working tree),
computes SHA-256, sends it to the existing controller runner account using
strict SSH host identity checking, and prints the exact release SHA, archive
path and digest. Authenticate normally in this foreground process. Do not
put interactive SSH or sudo commands inside a piped or background heredoc.
No secrets or local virtual environment are transferred.

## 2. Build on the R5C

On the GitOps controller, from /srv/platform:

```sh
sudo -v
ansible-playbook -K ansible/playbooks/quietmesh-build.yml \
  -e quietmesh_release_sha=FULL_COMMIT_SHA \
  -e quietmesh_archive=/home/runner/quietmesh-FULL_COMMIT_SHA-UNIQUE.tar.gz \
  -e quietmesh_archive_sha256=PRINTED_SHA256 \
  -e quietmesh_uv_path=/absolute/path/to/existing/uv
```

Use the values printed by the workstation helper. The uv executable must be
the existing pinned 0.13.9 builder tool under /var/lib/quietmesh-build, or
/usr/local/bin/uv. The playbook does not fetch or execute uv as root.

The build needs the existing controller prerequisites and sufficient disk
space. It verifies the pinned archive checksum, embedded Git archive commit,
regular file types, bounded size and paths. It rejects symlinks, hardlinks,
device files, path traversal, duplicate names and preexisting environments.
The builder installs the locked development dependencies, runs make check,
then installs production dependencies only. A unique cache and copy link
mode prevent sealing from changing ownership of shared cache inodes.

The release is built at its final versioned path (virtual environment scripts
can contain absolute paths). It is not usable by the runtime until sealed.
Root checks for multiply-linked files and special files, seals the release
as root:quietmesh-mcp, tests imports as the runtime user, and publishes a
receipt only after successful validation. Repeating the identical build
with a valid receipt is a no-op. A failed build is retained below the
root-owned application directory for diagnosis and is never activated.
The existing running service and protected state are not modified.

## 3. Activate separately

After the build reports PASS sealed release, use the existing
quietmesh-deploy.yml with the reviewed release SHA and existing protected
deployment variables. Explicit activation is required. Validate the TLS,
service health, exact MCP catalog and both host observation targets from
the running gateway before changing collectors.

If the release introduces a collector schema, deploy the backward-compatible
gateway first, then update the PVE/PBS collectors through their existing
pinned, operator-authorized paths. This build helper does not transfer
privileged collector files or grant additional remote rights.

For rollback, use the previous sealed release SHA with the existing
deployment playbook. No automatic activation or recovery mutation is part
of the build stage.


## COMPARE02 operator wave (separate launch)

After a successful paired rollout, both native hosts should report
`PASS COMPARE02 wave runner staged (not executed)`. The existing MCP remains
read-only. On the controller, as runner in a foreground terminal, run:

```sh
cd /srv/platform
python3 scripts/quietmesh/recovery-wave.py run
```

The script exports the current reviewed plan, displays the exact 17 reviewed
bulk rows, and requires the literal COMPARE02 approval. Confirm no competing
storage jobs, authenticate to each pinned host, and keep the printed run ID.
A detached controller unit coordinates detached native units; a lost terminal
does not cancel them. Root SSH multiplexers are private to the operator UID
while running; they are closed when the controller worker exits. The
existing restore-only credential never enters MCP or Git.

```sh
python3 scripts/quietmesh/recovery-wave.py status RUN_ID
python3 scripts/quietmesh/recovery-wave.py pause RUN_ID
python3 scripts/quietmesh/recovery-wave.py resume RUN_ID
```

Resume requires the same unexpired scope. Pause is between rows, not a forced
termination. A missing or HOLD native receipt is not retried automatically.
After interrupted transport/reboot, inspect the named native unit and its
durable intent/result before retrying. No automatic boot-time execution.
A cleanup hold may retain the restore credential on PBS in a root-only /run
directory until reconciliation; never delete it while qualification could be
active. Capture, hot pool, release and new storage backend support are excluded.

### Wave 9A controller summary

After pulling the reviewed platform revision, run from /srv/platform as runner:

    python3 scripts/quietmesh/recovery-wave.py summary RUN_ID

It reads the bounded private approval and event journal, checks the exact
17 work IDs, completion marker, and service state. It reports only aggregate
dispositions and controller-recorded cleanup, not private tokens or payload.
A partial journal, missing marker, unknown unit state, or cleanup hold is not
success. This also works with an existing Wave 8 run; no redeploy or replay
is required for the controller summary. It does not verify live native
credential absence or independently authorize capture.

Gateway-only release: from the development checkout use
`bash scripts/quietmesh/stage-release.sh --gateway-only MCP_REPO` after merge.
It checks the fetched canonical main, builds and seals as before, compares all
staged native artifacts byte-for-byte against the active release (fail closed
on missing or changed file), activates the gateway and runs the local MCP
acceptance. It skips root SSH, host collector upgrade and PBS account changes.
Only use for a reviewed backward-compatible gateway-only release; a native
artifact change requires the full rollout. This does not stage the new release
path on native hosts, so do not launch a new operator wave against it until
native runner staging has been explicitly completed. Existing workers retain
their original release path.

### Wave 9B — exact capture preflight (no capture)

Deploy both merged revisions using the full rollout after other recovery jobs
finish. The existing native rollout includes the updated recovery_wave.py.
On R5C as runner, in a foreground terminal:

```sh
cd /srv/platform
python3 scripts/quietmesh/recovery-wave.py capture-preflight
```

One PREFLIGHT prompt and pinned root SSH authentication per native host.
The command checks the exact EFI canary and fresh native guards; it prints a
compact receipt and stores it in the private controller state directory.
It does not launch a capture, enable a writer, change maintenance mode,
reserve capacity or release sources. If a competing job or drift is detected,
stop and reconcile; do not retry by weakening the guards.

### Optional recovery notifications

See [QuietMesh recovery notifications](quietmesh-notifications.md) for the independent controller-only Gotify service. No native rollout is required.

### CAPTURE02 source-check integration (paired P0 candidate)

After the matching MCP native release is deployed and independently reviewed,
the controller operator may explicitly run
`python3 scripts/quietmesh/recovery-wave.py capture-source-check` from
`/srv/platform` and type `SOURCECHECK`. It first runs the existing exact
preflight, performs a bounded fresh kernel-read-only source check, rechecks
PBS admission, and stores a private non-authorizing receipt. Do not run while
another recovery operation is active. No backup, reservation, writer token,
maintenance window or release is created. This still is not the capture writer.

### CAPTURE02 operator-only rollout and execution

The paired MCP release adds native capture modules, a pinned 30-row scope and a
terminal producer. A full native rollout is required to stage those modules;
staging alone neither installs the PBS fence nor opens the vault. After storage
QA confirms the 89-point predecessor still holds and no competing manual wave
is running, use the existing local controller recovery-wave helper with
`capture-canary`. It prints the exact scope and asks for explicit approval.
After independent canary acceptance, `capture-cohort <canary-run-id>` approves
the other 29 rows as a separate serial job. A changed predecessor or incomplete
item stops the wave. Do not use these commands against a catalog advanced by
MANUAL02 without a new reviewed scope. No source release is implemented.
