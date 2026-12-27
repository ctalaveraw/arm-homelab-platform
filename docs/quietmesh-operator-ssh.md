# QuietMesh operator SSH and production acceptance

The rollout originates on the operator workstation. SCP and SSH to the
controller use the literal address 10.0.0.50, so a shell alias for a DNS
name is not consulted. Put existing key paths into the operator's
OpenSSH configuration (local only, not committed credentials).

```sshconfig
Host gitops-controller-01.lab.home.arpa 10.0.0.50
    User runner
    IdentityFile ~/.ssh/hosts/homelab/arm/gitops-controller-01
    IdentitiesOnly yes
    StrictHostKeyChecking yes

Host proxmox-01.lab.home.arpa 10.0.0.3
    User root
    IdentityFile ~/.ssh/hosts/homelab/proxmox/proxmox-01
    IdentitiesOnly yes
    StrictHostKeyChecking yes
```

Merge into existing host stanzas before broader Host * defaults; do not
overwrite the operator's SSH config or known_hosts. Verify the IP/name
host key against a trusted console or existing pinned host identity, do
not disable checking. Test the actual destinations with BatchMode=yes
and hostname; a failure means no unattended authentication is established.
An encrypted key may require ssh-add and a running local agent. A shell
alias or desktop password store alone is not a proof of public-key auth.

The native rollout's second hop originates on the controller, not the
workstation. It uses the existing pinned ED25519 host keys and a private,
temporary per-role OpenSSH control socket to reuse the first authenticated
connection. It disallows agent forwarding, preserves host identity checks
and closes the connection at exit. If the master disconnects, another
authentication may be necessary. No key transfer, automatic host
authorization, sudo policy change, or password persistence is added.
Do not reuse the forced-command observer key for operator root access.
Dedicated administrator keys on the controller require separate local
provisioning and authorization; no unrestricted credentials are added
to the MCP service.

Rollout prints four phases: build, activate, native (or skip), acceptance.
The two Ansible invocations still intentionally use -K for become.
Gateway-only does not authenticate to native hosts. Do not run native
rollout during a recovery operation.

Boot acceptance is separate: inspect enabled/active state of the
quietmesh-mcp.service and quietmesh-notify-sample.timer and
quietmesh-notify-send.timer, confirm the state mount and failed units,
then use the existing notify-accept.sh --read-only helper. Do not reboot
as a smoke test during recovery. An enabled unit is boot-configured, not
proof of a completed reboot acceptance. A portable local CLI installed in
the sealed release does not imply a registered standalone MCP endpoint.
