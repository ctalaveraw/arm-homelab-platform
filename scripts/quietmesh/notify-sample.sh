#!/usr/bin/env bash
set -euo pipefail
release="$(cat /run/quietmesh-mcp/release)"
[[ "$release" =~ ^/srv/apps/quietmesh-mcp/releases/[a-f0-9]{40}$ ]] || exit 1
[[ "$(realpath -e "$release")" == "$release" ]] || exit 1
[[ "$(stat -c '%U:%G %a' "$release")" == "root:quietmesh-mcp 750" ]] || exit 1
exec "$release/.venv/bin/python" -IB /usr/local/libexec/quietmesh-recovery-notify.py sample
