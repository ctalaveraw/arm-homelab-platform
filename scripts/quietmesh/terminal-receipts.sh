#!/bin/sh
# Local trusted controller operator only, never an MCP command.
set -eu
umask 077
[ "$(id -un)" = runner ] || { echo "HOLD: expected runner identity" >&2; exit 1; }
cd /usr/local/lib/quietmesh-terminal
exec env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/nonexistent /usr/bin/python3 -Bs -m ops.terminal_publish "$@"
