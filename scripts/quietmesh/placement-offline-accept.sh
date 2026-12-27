#!/usr/bin/env bash
# Workstation-only rehearsal from exact Git blobs. No host/service calls.
set -euo pipefail
umask 077
if [[ $# != 2 || ! ${2:-} =~ ^[0-9a-f]{40}$ ]]; then
    echo "HOLD: usage: placement-offline-accept.sh MCP_CHECKOUT REVIEWED_FULL_SHA" >&2
    exit 2
fi
repo=$1
sha=$2
observed=$(git -C "$repo" rev-parse --verify "$sha^{commit}")
if [[ $observed != "$sha" ]]; then
    echo "HOLD: reviewed commit not available" >&2
    exit 1
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
files=(
    gateway/__init__.py
    gateway/asset_locations.py
    gateway/placement.py
    gateway/path_adapter.py
    tests/test_asset_locations.py
    tests/test_placement.py
)
mkdir -p "$work/gateway" "$work/tests"
for file in "${files[@]}"; do
    entry=$(git -C "$repo" ls-tree "$sha" -- "$file")
    if [[ $entry != "100644 blob "*$'\t'"$file" ]]; then
        echo "HOLD: missing or nonregular reviewed blob: $file" >&2
        exit 1
    fi
    git -C "$repo" show "$sha:$file" > "$work/$file"
done
(
    cd "$work"
    env -u PYTHONPATH -u PYTHONHOME python3 -B -m unittest discover -s tests -v
)
echo "PASS offline placement fixtures at $sha; no host admission, deployment or mutation"
