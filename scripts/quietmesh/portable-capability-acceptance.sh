#!/usr/bin/env bash
# Workstation-only review of an explicitly selected trusted MCP commit.
set -euo pipefail
if [[ $# != 2 || ! $2 =~ ^[a-f0-9]{40}$ || $(id -u) == 0 ]]; then
    echo 'Usage (nonroot): portable-capability-acceptance.sh MCP_CHECKOUT REVIEWED_COMMIT' >&2
    exit 2
fi
repo=$(realpath -- "$1")
sha=$2
[[ $(git -C "$repo" rev-parse --verify "$sha^{commit}") == "$sha" ]]
# No fetch, checkout movement, SSH, service action or persistent artifact.
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
git -C "$repo" archive "$sha" | tar -xf - -C "$tmp"
cd "$tmp"
printf '=== OFFLINE SOURCE ACCEPTANCE %s ===\n' "$sha"
python3 -B -m unittest discover -s tests -p test_portable_p2.py -v
if [[ -f tests/test_portable_legacy_wave.py ]]; then
    python3 -B -m unittest discover -s tests -p test_portable_legacy_wave.py -v
    python3 -B -m gateway.legacy_portable inventory --service network_stats_readonly
else
    echo 'Legacy expansion suite absent on this earlier reviewed commit; not accepted'
fi
if [[ -f tests/test_portable_inventory_providers.py ]]; then
    python3 -B -m unittest discover -s tests -p test_portable_inventory_providers.py -v
else
    echo "Inventory and scope suite absent on this earlier reviewed commit; not accepted"
fi
if [[ -f tests/test_portable_host_inventory.py ]]; then
    python3 -B -m unittest discover -s tests -p test_portable_host_inventory.py -v
    python3 -B -m gateway.portable_entry manifest --registry host-inventory
else
    echo 'Host inventory and route disposition suite absent on this earlier reviewed commit; not accepted'
fi
if [[ -f tests/test_portable_reviewed_exports.py ]]; then
    python3 -B -m unittest discover -s tests -p test_portable_reviewed_exports.py -v
    python3 -B -m gateway.reviewed_exports manifest --service http_readonly
else
    echo 'Reviewed export and process topology suite absent on this earlier reviewed commit; not accepted'
fi
if [[ -f tests/test_reviewed_source_rows.py ]]; then
    python3 -B -m unittest discover -s tests -p test_reviewed_source_rows.py -v
    python3 -B -m gateway.reviewed_source_rows manifest --service docker_readonly
else
    echo 'Reviewed source-row suite absent on this earlier reviewed commit; not accepted'
fi
if [[ -f tests/test_local_unit_bindings.py ]]; then
    python3 -B -m unittest discover -s tests -p test_local_unit_bindings.py -v
    python3 -B -m unittest discover -s tests -p test_managed_source_bindings.py -v
else
    echo 'Native target binding suite absent on this earlier reviewed commit; not accepted'
fi
python3 -B -m gateway.portable_benchmark --attempts 3
python3 -B -m gateway.portable_bundle build "$tmp/review.pyz"
python3 -B -m gateway.portable_bundle verify "$tmp/review.pyz"
python3 -B "$tmp/review.pyz" legacy inventory --service openwrt_readonly
if [[ -f gateway/reviewed_source_rows.py ]]; then
    python3 -B "$tmp/review.pyz" source-rows manifest --service repo_readonly
fi
echo 'PASS offline reviewed portable suites; no live rollout or authorization changes'
