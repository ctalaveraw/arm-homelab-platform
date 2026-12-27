#!/usr/bin/env bash
set -euo pipefail
release="$(cat /run/quietmesh-mcp/release)"
[[ "$release" =~ ^/srv/apps/quietmesh-mcp/releases/[a-f0-9]{40}$ ]] || exit 1
[[ "$(realpath -e "$release")" == "$release" ]] || exit 1
[[ "$(stat -c '%U:%G %a' "$release")" == "root:quietmesh-mcp 750" ]] || exit 1
if [[ $# -eq 0 ]]; then
    mode=sample
elif [[ $# -eq 1 && "$1" == --audit-journal ]]; then
    mode=journal-audit
elif [[ $# -eq 1 && "$1" == --init-shadow ]]; then
    mode=journal-shadow-init
elif [[ $# -eq 1 && "$1" == --review-cutover ]]; then
    mode=journal-cutover-review
elif [[ $# -eq 1 && "$1" == --check-shadow ]]; then
    mode=journal-shadow-check
else
    echo "Usage: quietmesh-notify-sample [--audit-journal|--init-shadow|--check-shadow|--review-cutover]" >&2
    exit 2
fi
exec "$release/.venv/bin/python" -IB /usr/local/libexec/quietmesh-recovery-notify.py "$mode"
