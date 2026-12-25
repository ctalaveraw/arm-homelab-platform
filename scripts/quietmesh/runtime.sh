#!/usr/bin/env bash
set -euo pipefail
umask 077

BASE=/srv/apps/quietmesh-mcp
STATE=/srv/storage/state/services/quietmesh-mcp
RUN=/run/quietmesh-mcp
CLIENT="$BASE/tunnel-client/v0.0.23/tunnel-client"

die() {
    echo "FAIL: $*" >&2
    exit 1
}

guard() {
    [[ "$(id -u)" == 0 ]] ||
        die "Guard requires root"

    local release="${QUIETMESH_RELEASE:?release required}"
    local evidence="${QUIETMESH_EVIDENCE:?evidence required}"

    [[ "$release" =~ ^/srv/apps/quietmesh-mcp/releases/[a-f0-9]{40}$ ]] ||
        die "Invalid release"

    [[ "$evidence" =~ ^/srv/storage/state/services/quietmesh-mcp/evidence/[A-Za-z0-9._-]+\.json$ ]] ||
        die "Invalid evidence path"

    stat "$STATE" >/dev/null

    [[ "$(findmnt -kn -M /srv/storage/state -t ext4 -o LABEL)" == storage_sdcard ]] ||
        die "Expected SD backing"

    [[ "$(realpath -e "$release")" == "$release" ]] ||
        die "Redirected release"

    [[ "$(stat -c '%U:%G %a' "$release")" == "root:quietmesh-mcp 750" ]] ||
        die "Unsealed release"

    [[ -x "$release/scripts/quietmesh-managed" &&
       -x "$release/scripts/quietmesh-evidence" ]] ||
        die "Missing launchers"

    if [[ ${QUIETMESH_UNIFIED:-no} == yes ]]; then
        [[ -x "$release/scripts/quietmesh-unified" ]] || die "Missing unified launcher"
    fi

    local file

    for file in \
        "$STATE/config/pve.toml" \
        "$STATE/config/tunnel-id" \
        "$STATE/trust/ca.pem" \
        "$STATE/credentials/pve-token" \
        "$STATE/credentials/openai-tunnel-key" \
        "$evidence"
    do
        [[ -f "$file" &&
           "$(realpath -e "$file")" == "$file" ]] ||
            die "Missing or redirected protected file"

        [[ "$(stat -c '%U:%G %a %h' "$file")" == "root:root 600 1" ]] ||
            die "Invalid protected file metadata"
    done

    if [[ -n ${QUIETMESH_OBSERVATION_TARGETS:-} ]]; then
        [[ ${QUIETMESH_UNIFIED:-no} == yes ]] || die "Observations require unified mode"
        [[ $QUIETMESH_OBSERVATION_TARGETS =~ ^(pve|pbs)(,(pve|pbs))?$ ]] || die "Invalid targets"
        local target
        local -a targets
        IFS=, read -r -a targets <<< "$QUIETMESH_OBSERVATION_TARGETS"
        local -a observation_files=(targets.json)
        for target in "${targets[@]}"; do
            observation_files+=("$target.key" "$target.known_hosts")
        done
        for file in "${observation_files[@]}"; do
            file="$STATE/observations/$file"
            [[ -f "$file" && "$(realpath -e "$file")" == "$file" &&
                "$(stat -c '%U:%G %a %h' "$file")" == "root:root 600 1" ]] || die "Invalid observation credential"
        done
    fi

    [[ "$(realpath -e "$CLIENT")" == "$CLIENT" &&
       "$(stat -c '%U:%G %a' "$CLIENT")" == "root:root 755" ]] ||
        die "Unexpected client metadata"

    printf '%s  %s\n' \
        e1377314e2488f8a51a5a27243f380164c2b92a40e1ae34e1f1a9b4908c4ff49 \
        "$CLIENT" | sha256sum -c -

    echo "PASS QuietMesh storage and release guard"
}

start() {
    [[ "$(id -un)" == quietmesh-mcp ]] ||
        die "Expected runtime identity"

    local creds="${CREDENTIALS_DIRECTORY:?missing credential directory}"
    local id

    id="$(cat "$creds/tunnel-id")"

    [[ "$id" =~ ^tunnel_[A-Za-z0-9_-]+$ ]] ||
        die "Invalid tunnel identifier"

    install -d -m 0700 "$RUN/gateway"

    install -m 0400 "$creds/pve.toml" "$RUN/gateway/pve.toml"
    if [[ ${QUIETMESH_EXTENDED_PVE:-no} == yes ]]; then
        # Only the service-private copy changes; persistent credentials stay untouched.
        /usr/bin/python3 -I - "$RUN/gateway/pve.toml" <<'PYTHON'
import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path
path = Path(sys.argv[1])
with path.open("rb") as handle:
    cfg = tomllib.load(handle)
assert set(cfg) == {"origin", "nodes", "tools", "token_id"}
assert isinstance(cfg["tools"], list)
cfg["tools"] = sorted(set(cfg["tools"]) | {"vm_config", "tasks_list"})
with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
    for key, value in cfg.items():
        handle.write(f"{key} = {json.dumps(value)}\n")
    os.fchmod(handle.fileno(), 0o400)
    temporary = handle.name
os.replace(temporary, path)
PYTHON
    fi
    install -m 0400 "$creds/token" "$RUN/gateway/token"
    install -m 0400 "$creds/ca.pem" "$RUN/gateway/ca.pem"
    install -m 0400 "$creds/evidence.json" "$RUN/evidence.json"

    if [[ -n ${QUIETMESH_OBSERVATION_TARGETS:-} ]]; then
        install -d -m 0700 "$RUN/observations"
        install -m 0400 "$creds/targets.json" "$RUN/observations/targets.json"
        local target
        local -a targets
        IFS=, read -r -a targets <<< "$QUIETMESH_OBSERVATION_TARGETS"
        for target in "${targets[@]}"; do
            install -m 0400 "$creds/$target.key" "$RUN/observations/$target.key"
            install -m 0400 "$creds/$target.known_hosts" "$RUN/observations/$target.known_hosts"
        done
    fi

    local -a channels
    if [[ ${QUIETMESH_UNIFIED:-no} == yes ]]; then
        channels=(--control-plane.poll-channel main
            --mcp.command "command=/usr/local/sbin/quietmesh-unified-stdio,channel=main")
    else
        channels=(--control-plane.poll-channel main --control-plane.poll-channel evidence
            --mcp.command "command=/usr/local/sbin/quietmesh-pve-stdio,channel=main"
            --mcp.command "command=/usr/local/sbin/quietmesh-evidence-stdio,channel=evidence")
    fi

    printf '%s\n' "${QUIETMESH_RELEASE:?}" > "$RUN/release"

    exec env -i \
        PATH=/usr/bin:/bin \
        LANG=C.UTF-8 \
        HOME=/nonexistent \
        CONTROL_PLANE_TUNNEL_ID="$id" \
        "$CLIENT" run \
        --control-plane.api-key "file:$creds/openai-tunnel-key" \
        "${channels[@]}" \
        --mcp.stdio-failure-policy exit \
        --health.listen-addr 127.0.0.1:0 \
        --health.url-file "$RUN/health.url"
}

ready() {
    local url i

    for ((i=0; i<30; i++)); do

        if [[ -s "$RUN/health.url" ]]; then

            url="$(cat "$RUN/health.url")"

            [[ "$url" =~ ^http://127\.0\.0\.1:[0-9]+/?$ ]] ||
                die "Unexpected health URL"

            url="${url%/}"

            if [[ "$(curl -q --noproxy '*' -s --max-time 1 -o /dev/null -w '%{http_code}' "$url/readyz")" == 200 &&
                  "$(curl -q --noproxy '*' -s --max-time 1 -o /dev/null -w '%{http_code}' "$url/healthz")" == 200 ]]; then

                echo "PASS QuietMesh tunnel readiness"
                return

            fi
        fi

        sleep 1

    done

    die "Tunnel readiness timeout"
}

case "${0##*/}" in
    quietmesh-unified-stdio)
        release="$(cat "$RUN/release")"
        if [[ -n ${QUIETMESH_OBSERVATION_TARGETS:-} || -f "$RUN/observations/targets.json" ]]; then
            exec "$release/scripts/quietmesh-unified" "$RUN/gateway" "$RUN/evidence.json" "$RUN/observations"
        fi
        exec "$release/scripts/quietmesh-unified" "$RUN/gateway" "$RUN/evidence.json"
        ;;

    quietmesh-pve-stdio)
        release="$(cat "$RUN/release")"
        exec "$release/scripts/quietmesh-managed" "$RUN/gateway"
        ;;

    quietmesh-evidence-stdio)
        release="$(cat "$RUN/release")"
        exec "$release/scripts/quietmesh-evidence" "$RUN/evidence.json"
        ;;

    *)
        case "${1:-}" in
            guard) guard ;;
            start) start ;;
            ready) ready ;;
            *) die "Usage: quietmesh-runtime guard|start|ready" ;;
        esac
        ;;
esac
