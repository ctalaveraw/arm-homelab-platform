#!/usr/bin/env bash
# Compatibility entry point; retain the historical invocation.
set -euo pipefail
exec bash "$(dirname -- "${BASH_SOURCE[0]}")/portable-capability-acceptance.sh" "$@"
