# Gateway-private operator route activation

This installer is an actual, independently deployable controller route. It
does not restart the gateway, notification services, PVE/PBS collectors or
recovery producers. It admits the existing owner-managed reverse Unix route
and exact copied registration; no new SSH account, key, TCP listener, generic
shell or sudo policy is installed. The existing runner socket is not chmodded
or transferred to the gateway.

The systemd socket is owned by quietmesh-mcp, 0600, in its own 0700 runtime
directory. The socket-activated systemd-socket-proxyd runs as runner and
connects only to the one existing private upstream socket. The gateway still
checks the exact registration, catalog, capability and registry digest. The
proxy itself is not proof of protocol or peer identity; run the MCP
operator_acceptance module as quietmesh-mcp after activation.

Run pinned source on the exact controller as root:

```sh
sudo python3 -IB scripts/quietmesh/operator-route-install.py \
  --device elitebook-01 --sha256 "$REVIEWED_REGISTRATION_SHA256" \
  --allow-private-parent-traverse --apply
```

The explicit traverse option permits only a named-user execute ACL on the
root-owned, otherwise inaccessible 0700 quietmesh-mcp service parent, and
only if it has the plain basic ACL. It grants no directory listing or access
to protected credential children; existing unrelated ACLs and inaccessible
higher ancestors hold. Requires existing getfacl/setfacl if that exact ACL is
needed. The operator directory and descriptor/registry are gateway-private
and the installer refuses to replace an existing different registry or unit.
It only admits the already accepted identity_fingerprint_readonly/machine_ids
scope. Additional devices/scopes need their own exact registration and
reviewed multi-route registry transition.

The socket is enabled and runtime directory recreated by tmpfiles on boot.
The upstream owner-managed route has its own lifecycle; its disconnect is a
target-unavailable condition. No reboot or synthetic notification is needed
for acceptance. Rollback: disable/stop only quietmesh-operator-elitebook-01.socket
and stop its matching .service; retain registry, registration, ACL evidence
and unit files for reviewed retirement, do not remove old source state.
Do not activate the connector marker until the gateway-identity protocol
probe passes. Use notification workstream's existing marker playbook and one
coordinated gateway release after storage owner clearance. No migration or
cleanup authority is conferred.
