# Wave 11G–H optional portable release acceptance

This companion runbook is separate from notification PR99 and native
storage QA. No changes to Ansible, deployment, notification, systemd,
controller service identity, remote host authorization or native artifacts.
Review and merge the MCP Wave11G–H release first. Do not run deployment
or the following CPU/memory probe during active storage work; the probe
does not determine maintenance clearance.

When storage QA explicitly clears the controller window, use the existing
gateway-only rollout documented in quietmesh-release.md. It checks the
native artifact equality guard and existing sealed receipt. If the guard
holds, stop and reconcile; do not fall back automatically to native rollout.

After deploying the reviewed release, from the controller /srv/platform
as runner in a foreground terminal, substitute the exact deployed full SHA
and independently verified controller hostname:

    sudo -u quietmesh-mcp bash scripts/quietmesh/portable-wave-accept.sh \
      REVIEWED_FULL_RELEASE_SHA home-phy-srv-deb-gitops-controller-01

Expected: controller and nonroot identity, sealed release receipt check,
portable smoke, actual independent stdio boot identity probe with resource
metrics, two identical source-only zipapps and successful smoke from the
archive. Archive copies are disposable temp outputs, never installed or
transferred by this command. The script cannot start a production service
or operation. The output is hardware-local acceptance of the read-only
portable path, not proof of local LLM/physical Android functionality,
privileged execution, safe storage release, phone delivery or boot
persistence. Separate owner acceptance remains required.

The EliteBook or a disposable Linux host can follow the MCP repository's
docs/wave11-gh-acceptance.md in a pinned independent checkout without the
controller. Do not use the source-only zipapp to replace the sealed service.
