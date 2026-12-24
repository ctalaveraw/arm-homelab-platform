#!/usr/bin/env bash
# Run in the foreground on the development workstation. No sudo required.
set -euo pipefail
umask 077

die() { echo "FAIL: $*" >&2; exit 1; }

[[ $# == 2 ]] || die "Usage: stage-release.sh MCP_REPO FULL_COMMIT_SHA"
repo=$1
revision=$2
[[ $revision =~ ^[a-f0-9]{40}$ ]] || die "Expected a full commit SHA"
[[ "$(git -C "$repo" rev-parse --verify "$revision^{commit}")" == "$revision" ]] ||
    die "Commit is not available in the local MCP repository"

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
suffix=${work##*.}
file="quietmesh-$revision-$suffix.tar.gz"
git -C "$repo" archive --format=tar.gz --output="$work/$file" "$revision"
read -r digest _ < <(sha256sum "$work/$file")

echo "=== TRANSFER VERIFIED SOURCE ==="
echo "Revision: $revision"
echo "SHA256:   $digest"
scp -o StrictHostKeyChecking=yes "$work/$file" "runner@10.0.0.50:/home/runner/$file"
printf '\nRELEASE_SHA=%s\nARCHIVE=/home/runner/%s\nARCHIVE_SHA256=%s\n' "$revision" "$file" "$digest"
