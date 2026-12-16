# Controller startup and diagnostics

Ansible installs and enables the units. At boot, systemd starts Compose after
the storage guard passes. Docker restart policies remain disabled. Reaching
network-online.target does not guarantee that the LAN lease is present.
On one boot Docker tried to publish ports around 33 seconds and a DHCP lease
appeared around 138 seconds. A later successful play can mask the failed boot.

## What waits

Forgejo (both publications), Gotify, Uptime Kuma, APT-Cacher-NG, Grafana and
optional private Caddy run a shared check after their storage guard. The
check renders the same Compose file and environment in the unit working
directory, selects only the target service and checks all published IPv4
addresses against up interfaces. Grafana uses /dev/null as its env file.
The helper never sources shell settings or logs rendered configuration.

Poll every two seconds for up to 180 seconds, with ten seconds per subprocess
and a 510-second unit startup timeout. An absent address at timeout fails the
unit. Missing, wildcard or malformed host bindings and inspection failures
also fail closed. There is no automatic restart loop. This checks address
assignment only. Docker still detects occupied ports and subsequent address loss.

Prometheus is loopback-only. The runner depends on Forgejo. Public ingress
publishes no host ports. Diagnose their failures separately. Never bypass a
storage rejection, widen a binding or change the network manager to work around it.

## Inspect first

Run from /srv/platform as the controller operator. Use the existing CI virtual
environment or a matching installed Ansible. Keep the full journal local.

```bash
cd /srv/platform
AP=.ci-venv/bin/ansible-playbook
test -x "$AP" || AP=ansible-playbook
"$AP" -i ansible/inventories/local.ini --list-hosts ansible/playbooks/11-caddy.yml
"$AP" -i ansible/inventories/pi-nodes.ini --list-hosts ansible/playbooks/10-pi-exporters.yml
ip -br -4 address show up
systemctl --failed --no-pager
journalctl -b -o short-monotonic --no-pager \
  -u systemd-networkd -u docker -u forgejo -u gotify -u uptime-kuma \
  -u apt-cacher-ng -u grafana -u prometheus -u caddy -u caddy-public
```

For the remote Pi exporter inventory, test SSH, Python and kubelet first.
Keep strict host key checking. The deployment play runs serially and also
checks the expected hostname, address, architecture and Debian distribution.

```bash
A=.ci-venv/bin/ansible
test -x "$A" || A=ansible
"$A" -i ansible/inventories/pi-nodes.ini pi_nodes -m ansible.builtin.ping
"$A" -i ansible/inventories/pi-nodes.ini pi_nodes -m ansible.builtin.command \
  -a '/usr/bin/systemctl is-active kubelet.service'
```

The private 11-caddy.yml profile needs operator-supplied compose/caddy/.env.
Skip it for the standard Forgejo HTTP/SSH setup. An already enabled unit
remains enabled if the play is skipped. Confirm intended exposure before
changing it. Public chat uses [a different playbook](zulip-controller.md).
Its preparation play can change files. Activation requires a separate flag.
Never activate either profile just to collect logs.

Ansible does not retain a transcript here by default. For an approved Pi
deployment rerun, capture output privately. This command changes remote hosts.
Check mode skips command probes and cannot reproduce the real lifecycle.

```bash
umask 077
log=$(mktemp) && "$AP" -i ansible/inventories/pi-nodes.ini \
  ansible/playbooks/10-pi-exporters.yml >| "$log" 2>&1
rc=$?
printf 'Exit %s, private log %s\n' "$rc" "$log"
```

Share only the failing task name, redacted reason and recap. Avoid verbose
output, rendered Compose data, credentials, full metrics or environment files.

## Roll out in a maintenance window

Review the checkout and storage first. Each play installs the root-owned
helper before installing its unit. Running plays can start services and
Grafana can restart on changes. Keep private HTTPS separate.

```bash
"$AP" -i ansible/inventories/local.ini --ask-become-pass \
  ansible/playbooks/02-forgejo.yml ansible/playbooks/04-gotify.yml \
  ansible/playbooks/05-uptime-kuma.yml ansible/playbooks/06-apt-cacher-ng.yml \
  ansible/playbooks/08-grafana.yml
```

Confirm installed checks with systemctl cat for each unit. On the next
planned boot, compare monotonic journal timestamps. Expect storage success,
address readiness, then Compose startup. Verify unit state, actual containers
and the expected bound addresses with docker ps and ss -lnt. If DHCP times
out, correct the lease first and start only the affected units through
systemd, followed by dependent units. Check the first failing guard separately.

For rollback, restore the previous reviewed repository revision and rerun the
same affected plays. Confirm the installed units no longer reference the new
helper before removing it. Preserve all state and local configuration.

## Public tunnel startup

The connector can start before DHCP even when the storage check passes.
The public unit waits up to 180 seconds after the guard for host IPv4
resolution and a non-loopback route with a source address to either regional
tunnel hostname. Each lookup has a five-second limit. This check opens no
tunnel. Container DNS, connectivity and authentication can still fail.
The existing Compose health checks and 900-second wait remain in effect.

During an approved rollout use the public preparation play described in the
[Zulip runbook](zulip-controller.md). It installs the helper and unit together.
Leave activation off during preparation. An already enabled service may
still start at boot. Verify the installed unit with systemctl cat caddy-public.
To roll back, rerun preparation from the previous reviewed revision, confirm
the unit has no helper reference and retain private state.

On failure, before teardown, the unit inspects up to 80 connector log lines
for six seconds at most and journals fixed categories only. Inspect locally
with the following command.

```bash
sudo journalctl -b -u caddy-public -o short-monotonic --no-pager \
  --grep='Tunnel host|Tunnel log|preflight FAILED|exited|unhealthy'
```

Hints can include transient errors or earlier messages. Missing hints do
not establish a healthy tunnel. Check the earliest failure first.

## Monitoring permissions after checkout

A restrictive umask can recreate configuration as 0600 even when Git shows
100644. Keep the private umask. After replacing monitoring files, check
prometheus.yml and Grafana provisioning and dashboard files against the
guards. Run the affected 07-prometheus.yml or 08-grafana.yml play in a
maintenance window to enforce 0644 on its declared public files. Grafana
also requires 0755 on its declared dashboard and provisioning directories.
These plays can restart services. Never recursively relax checkout permissions.

## Management network policy

Use `12-controller-boot.yml` only on the local R5C. Both policies default to
preserve. They are independent of the application plays. The play imports
the standard storage preflight and requires a working management link for
installation. It does not restart networking, apply Netplan or start ingress.

The observed Armbian override cleared Netplan's wait commands and used
`--any --timeout=20`. The wired link gained carrier early but DHCP completed
around 138 seconds into boot. The platform drop-in sorts after both files
and waits for routable IPv4 on one selected interface for up to 180 seconds
by default. An outage can therefore delay other network-online consumers.
A failed wait can still release the target. Retain all application guards.
Investigate slow DHCP separately. The wait does not promise DNS, a particular
address or a working upstream.

### Install and verify

From /srv/platform verify the management interface with networkctl and
the default route. Keep console access available for the reboot test.
Check systemctl cat for competing overrides. Supply the real link name
in place of the example. Accepted timeouts are 1 through 300 seconds.

```bash
AP=.ci-venv/bin/ansible-playbook
P=ansible/playbooks/12-controller-boot.yml
I=ansible/inventories/local.ini
"$AP" -i "$I" --limit r5c -K "$P" -e management_wait=install \
  -e management_interface=eth0 -e management_timeout=180

systemctl show systemd-networkd-wait-online.service --no-pager \
  -p ExecStart -p DropInPaths -p NeedDaemonReload
```

Require the selected interface, routable IPv4 and requested timeout as the
only effective command. Stop before reboot if a later override wins. Repeat
the play and expect zero changes. A daemon reload leaves earlier failed
results visible. After a planned boot check the current boot journal for
the lease, wait result and service starts. Confirm the LAN applications,
Pi scrapes and both public organization logins before accepting the change.

### Optional private HTTPS

For a LAN-only Forgejo installation with an existing failed or inactive
management unit and no private .env, explicitly retire its boot enablement.
Inspect dependencies and verify direct HTTP and SSH access first.

```bash
"$AP" -i "$I" --limit r5c -K "$P" -e private_https_boot=disable
systemctl is-enabled caddy.service caddy-public.service
```

Expect disabled and enabled respectively on a controller already serving
public chat. The play leaves the current runtime and certificate state
alone. It refuses active or configured private ingress. Running 11-caddy.yml
with valid settings later can re-enable private HTTPS.

### Rollback

```bash
"$AP" -i "$I" --limit r5c -K "$P" -e management_wait=remove
systemctl cat systemd-networkd-wait-online.service --no-pager
```

This removes only the marked platform file. Confirm the original effective
wait policy. To restore previous private enablement separately, first restore
valid private settings and review 11-caddy.yml before running it. Enabling
an unconfigured unit will bring back the previous boot failure.

### Runner exits during Forgejo initialization

The detached server unit may finish before port 3000 opens. After the SD
guard, the runner unit polls the server on forgejo_default for up to 120
seconds plus the last probe. HTTP 200, 401 or 403 confirms a listener.
Keep sign-in required. Only the registered runner can test its credentials.
The post-start check fails the unit on an observed exit during the first
ten seconds. Later crashes still require monitoring.

Update /srv/platform to the reviewed revision and apply
ansible/playbooks/03-forgejo-runner.yml with the controller inventory.
An already active oneshot will not rerun its checks. When Actions is idle,
save any needed logs before restarting forgejo-runner.service because
its stop command removes the runner container. Check the unit journal,
Docker status and online status in Forgejo Actions. Repeat after reboot.
On failure, inspect the journal and runner logs locally before retrying.
To revert, restore the prior unit from the previous revision and reload
systemd. Leave the storage guard and registration intact.
