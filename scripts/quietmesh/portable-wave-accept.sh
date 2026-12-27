#!/usr/bin/env bash
# Opt-in only, no service change, native SSH, notification send or action review.
set -euo pipefail
umask 077

die() { printf 'HOLD: %s\n' "$*" >&2; exit 1; }
[[ $# == 2 && $1 =~ ^[a-f0-9]{40}$ && $2 =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]{0,127}$ ]] ||
    die "Usage: portable-wave-accept.sh REVIEWED_RELEASE_SHA EXPECTED_HOSTNAME"
revision=$1
expected_host=$2
observed_host=$(hostname -s)
printf 'Controller: observed=%s expected=%s\n' "$observed_host" "$expected_host"
[[ $observed_host == "$expected_host" && $(id -un) == quietmesh-mcp && $(id -u) != 0 ]] ||
    die "Expected controller and nonroot quietmesh-mcp identity"
release="/srv/apps/quietmesh-mcp/releases/$revision"
receipt="$release/.quietmesh-build-receipt"
[[ $(realpath -e "$release") == "$release" && -d $release &&
   $(stat -c '%U:%G %a' "$release") == "root:quietmesh-mcp 750" &&
   -f $receipt && ! -L $receipt &&
   $(stat -c '%U:%G %a %h' "$receipt") == "root:quietmesh-mcp 640 1" ]] ||
    die "Expected sealed release and receipt"
mapfile -t seal < "$receipt"
[[ ${#seal[@]} == 2 && ${seal[0]} == "$revision" && ${seal[1]} =~ ^[a-f0-9]{64}$ ]] ||
    die "Release receipt mismatch"
[[ -x "$release/.venv/bin/python" ]] || die "Missing locked runtime"
cd "$release"
py="$release/.venv/bin/python"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
run() { timeout -k 5s 90s "$py" -B "$@"; }

echo '=== PORTABLE SOURCE CONTRACT ==='
run -m gateway.portable_entry smoke
run -m gateway.portable_entry manifest > "$work/manifest.json"
run -m gateway.legacy_portable catalog > "$work/legacy.json"
run -m gateway.portable_entry profile-template --provider linux.diagnostics \
    --device-id controller-portable --capability os.boot_identity > "$work/profile.json"
echo '=== INDEPENDENT MCP CLIENT ==='
run -m gateway.portable_client --profile "$work/profile.json" --capability os.boot_identity
echo '=== DETERMINISTIC SOURCE-ONLY BUNDLE ==='
run -m gateway.portable_bundle build "$work/one.pyz" > "$work/bundle.json"
run -m gateway.portable_bundle build "$work/two.pyz" > /dev/null
cmp -s "$work/one.pyz" "$work/two.pyz" || die "Bundle bytes differ"
run -m gateway.portable_bundle verify "$work/one.pyz" > /dev/null
run "$work/one.pyz" smoke
printf 'Bundle bytes=%s SHA256=' "$(stat -c %s "$work/one.pyz")"
sha256sum "$work/one.pyz" | cut -d' ' -f1
echo "PASS portable wave local acceptance; no action, deployment or storage clearance"
