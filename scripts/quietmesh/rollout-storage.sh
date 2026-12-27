#!/bin/bash
# Run in a foreground interactive SSH session as runner on the R5C.
set -euo pipefail
umask 077
die() { echo "FAIL: $*" >&2; exit 1; }
[[ $# == 5 ]] || die "Usage: rollout-storage.sh SHA ARCHIVE SHA256 UV_PATH EVIDENCE_FILENAME"
revision=$1 archive=$2 digest=$3 uv=$4 evidence=$5
[[ $(hostname -s) == home-phy-srv-deb-gitops-controller-01 && $(id -un) == runner ]] || die "Run as controller runner"
[[ -t 0 && -t 1 ]] || die "Run in foreground terminal, not heredoc"
[[ $revision =~ ^[a-f0-9]{40}$ && $digest =~ ^[a-f0-9]{64}$ && $evidence =~ ^[A-Za-z0-9._-]+\.json$ ]] || die "Invalid rollout inputs"
gateway_only=${QUIETMESH_GATEWAY_ONLY:-no}
[[ $gateway_only == yes || $gateway_only == no ]] || die "Invalid gateway-only mode"
if [[ $gateway_only == no ]]; then
    [[ ${QUIETMESH_PROVISION_PBS_AUDIT:-no} == yes ]] || die "Set QUIETMESH_PROVISION_PBS_AUDIT=yes to approve the dedicated vault-01 audit identity"
fi
cd /srv/platform
[[ -z $(git status --porcelain) ]] || die "Platform checkout modified"
# Explicit privilege validation is intentionally separate from SSH login.
echo "=== PRIVILEGE PREFLIGHT (sudo) ==="
sudo -v
# Do not replace the producer or staged native adapters during an active capture.
state=/home/runner/.local/state/quietmesh-recovery
if [[ -d "$state" && ! -L "$state" ]]; then
    exec 9>>"$state/lock"
    if [[ $gateway_only == no ]]; then
        flock -n 9 || die "Native recovery lane busy; retry when idle"
    elif systemctl list-units 'quietmesh-capture02-*.service' --state=running,activating --no-legend | grep -q .; then
        die "Capture active; defer controller activation"
    fi
fi
work=$(mktemp -d)
ssh_options=()
ssh_target=
cleanup() {
    if [[ -n $ssh_target ]]; then
        ssh "${ssh_options[@]}" -O exit "$ssh_target" >/dev/null 2>&1 || true
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
python3 - "$revision" "$archive" "$digest" "$uv" "$evidence" >"$work/deploy.json" <<'PY'
import json,sys
sha,archive,digest,uv,evidence=sys.argv[1:]
print(json.dumps(dict(quietmesh_release_sha=sha,quietmesh_archive=archive,
    quietmesh_archive_sha256=digest,quietmesh_uv_path=uv,
    quietmesh_evidence_filename=evidence,quietmesh_activate=True,
    quietmesh_unified=True,quietmesh_extended_pve=True,quietmesh_enable=True,
    quietmesh_observation_targets=["pve","pbs"])))
PY
echo "=== 1/4 BUILD SEALED RELEASE (Ansible become prompt) ==="
ansible-playbook -K ansible/playbooks/quietmesh-build.yml -e "@$work/deploy.json"
release=/srv/apps/quietmesh-mcp/releases/$revision
if [[ $gateway_only == yes ]]; then
    previous=$(sudo cat /run/quietmesh-mcp/release)
    [[ $previous =~ ^/srv/apps/quietmesh-mcp/releases/[a-f0-9]{40}$ ]] || die "Invalid active release"
    # Only skip native deployment if every staged native artifact is identical.
    for item in ops/host_observe.py scripts/upgrade-host-observer scripts/enable-host-observer-lvm scripts/configure-pbs-audit ops/recovery_operator.py ops/recovery_engine.py ops/recovery_wave.py config/recovery-compare02.json ops/recovery_capture.py ops/capture_fence.py config/recovery-capture02.json; do
        sudo cmp -s "$previous/$item" "$release/$item" || die "Native artifact changed or missing: $item; full rollout required"
    done
    echo "PASS native artifacts identical; gateway-only activation"
fi
for item in ops/host_observe.py scripts/upgrade-host-observer scripts/enable-host-observer-lvm scripts/configure-pbs-audit; do
    # Redirection intentionally runs as runner into its private staging directory.
    # shellcheck disable=SC2024
    sudo -u quietmesh-mcp cat "$release/$item" >"$work/${item##*/}"
done
operator_files=()
if sudo test -f "$release/ops/recovery_operator.py"; then
    for item in recovery_operator.py recovery_engine.py; do
        # shellcheck disable=SC2024
        sudo -u quietmesh-mcp cat "$release/ops/$item" >"$work/$item"
        operator_files+=("$item")
    done
fi
wave_files=()
if sudo test -f "$release/ops/recovery_wave.py"; then
    # shellcheck disable=SC2024
    sudo -u quietmesh-mcp cat "$release/ops/recovery_wave.py" >"$work/recovery_wave.py"
    # shellcheck disable=SC2024
    sudo -u quietmesh-mcp cat "$release/config/recovery-compare02.json" >"$work/recovery-compare02.json"
    wave_files=(recovery_wave.py recovery-compare02.json)
    if sudo test -f "$release/ops/recovery_capture.py"; then
        for item in ops/recovery_capture.py ops/capture_fence.py config/recovery-capture02.json; do
            # shellcheck disable=SC2024
            sudo -u quietmesh-mcp cat "$release/$item" >"$work/${item##*/}"
            wave_files+=("${item##*/}")
        done
    fi
fi
(cd "$work"; sha256sum host_observe.py upgrade-host-observer enable-host-observer-lvm configure-pbs-audit "${operator_files[@]}" "${wave_files[@]}" > SHA256SUMS)
source_digest=$(sha256sum "$work/host_observe.py" | cut -d' ' -f1)
# Preserve the previous controller unit/helper for activation rollback.
rollback=$(sudo mktemp -d /root/quietmesh-rollout.XXXXXXXX)
sudo cp -p /etc/systemd/system/quietmesh-mcp.service "$rollback/unit"
sudo cp -p /usr/local/sbin/quietmesh-runtime "$rollback/runtime"
echo "Controller rollback: $rollback"
echo "=== 2/4 ACTIVATE CONTROLLER (Ansible become prompt) ==="
if ! ansible-playbook -K ansible/playbooks/quietmesh-deploy.yml -e "@$work/deploy.json"; then
    sudo install -m 0644 "$rollback/unit" /etc/systemd/system/quietmesh-mcp.service
    sudo install -m 0755 "$rollback/runtime" /usr/local/sbin/quietmesh-runtime
    sudo systemctl daemon-reload
    sudo systemctl restart quietmesh-mcp.service
    die "Activation failed; previous controller service restored"
fi
sudo systemctl is-active --quiet quietmesh-mcp.service || die "Tunnel inactive"
echo "=== 3/4 NATIVE HOST ROLLOUT ==="
if [[ $gateway_only == no ]]; then
# Root SSH is the operator's existing access, not the MCP observation key.
# Use the already-pinned observer public host keys; never use its private key.
for role in pve pbs; do
    if [[ $role == pve ]]; then
        host=10.0.0.3
        expected=phy-home-srv-deb-proxmox-01
    else
        host=10.0.0.121
        expected=proxmox-backup-server-01
    fi
    remote="/root/quietmesh-rollout-$revision"
    # The destination is a runner-owned private staging file, by design.
    # shellcheck disable=SC2024
    sudo cat "/srv/storage/state/services/quietmesh-mcp/observations/$role.known_hosts" >"$work/$role.known_hosts"
    ssh-keygen -F "$host" -f "$work/$role.known_hosts" >/dev/null || die "Missing pinned host key for $role"
    ssh_options=(-o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$work/$role.known_hosts"
        -o GlobalKnownHostsFile=/dev/null -o HostKeyAlgorithms=ssh-ed25519
        -o ForwardAgent=no -o ForwardX11=no
        -o ControlMaster=auto -o ControlPersist=300
        -o "ControlPath=$work/$role.sock")
    ssh_target="root@$host"
    echo "=== $role: authenticate once (controller SSH identity or password) ==="
    # Fixed, validated revision expands locally into the remote path.
    # shellcheck disable=SC2029
    ssh "${ssh_options[@]}" "root@$host" "umask 077; mkdir -p '$remote'; test ! -L '$remote'"
    transfer=("$work/host_observe.py" "$work/upgrade-host-observer" "$work/enable-host-observer-lvm" "$work/configure-pbs-audit" "$work/SHA256SUMS")
    for item in "${operator_files[@]}" "${wave_files[@]}"; do transfer+=("$work/$item"); done
    scp "${ssh_options[@]}" "${transfer[@]}" "root@$host:$remote/"
    stage_operator=
    if (( ${#operator_files[@]} )); then
        stage_operator=" && test ! -L ops && install -d -m 0700 ops && install -m 0600 host_observe.py recovery_operator.py recovery_engine.py ops/ && cmp recovery_operator.py ops/recovery_operator.py && cmp recovery_engine.py ops/recovery_engine.py && cmp host_observe.py ops/host_observe.py && python3 -B -m ops.recovery_operator --help >/dev/null && echo 'PASS operator runner staged (not executed)'"
    fi
    if (( ${#wave_files[@]} )); then
        stage_operator+=" && chmod 0600 recovery-compare02.json && install -m 0600 recovery_wave.py ops/ && cmp recovery_wave.py ops/recovery_wave.py && python3 -B -m ops.recovery_wave --help >/dev/null && echo 'PASS COMPARE02 wave runner staged (not executed)'"
    fi
    if [[ -f "$work/recovery_capture.py" ]]; then
        stage_operator+=" && chmod 0600 recovery-capture02.json && install -m 0600 recovery_capture.py capture_fence.py ops/ && cmp recovery_capture.py ops/recovery_capture.py && cmp capture_fence.py ops/capture_fence.py && python3 -B -m ops.recovery_capture --help >/dev/null && echo 'PASS CAPTURE02 writer staged (not executed)'"
    fi
    if [[ $role == pbs ]]; then
        ssh -t "${ssh_options[@]}" "root@$host" "cd '$remote' && sha256sum -c SHA256SUMS && bash configure-pbs-audit --provision-vault-audit"
    fi
    ssh -t "${ssh_options[@]}" "root@$host" "cd '$remote' && sha256sum -c SHA256SUMS && bash upgrade-host-observer '$role' '$expected' '$remote/host_observe.py' '$source_digest'$stage_operator"
    if [[ $role == pbs ]]; then
        ssh -t "${ssh_options[@]}" "root@$host" "cd '$remote' && bash enable-host-observer-lvm '$expected' pbs"
    fi
    # Close the temporary per-host connection even on successful rollout.
    ssh "${ssh_options[@]}" -O exit "$ssh_target" >/dev/null 2>&1 || true
    ssh_target=
done
else
    echo "PASS native rollout skipped; no root SSH or PBS authorization changes"
fi
echo "=== 4/4 LOCAL LIVE MCP ACCEPTANCE ==="
echo "=== LOCAL LIVE MCP ACCEPTANCE ==="
sudo -u quietmesh-mcp -- /bin/bash -c 'cd "$1" && exec .venv/bin/python -B -m ops.observer_probe --extended /run/quietmesh-mcp/gateway /run/quietmesh-mcp/evidence.json /run/quietmesh-mcp/observations' _ "$release"
sudo systemctl show quietmesh-mcp.service -p MainPID -p NRestarts -p ActiveState -p UnitFileState
echo "PASS deployment complete; review section errors before declaring acceptance"

