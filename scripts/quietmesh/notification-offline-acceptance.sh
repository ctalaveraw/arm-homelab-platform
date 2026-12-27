#!/usr/bin/env bash
# Local source fixtures only; no host discovery, deploy, provider or credentials.
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
python3 -B -m unittest discover -s scripts/ci/tests -p 'test_quietmesh_notification*.py'
python3 -B -m unittest discover -s scripts/ci/tests -p 'test_quietmesh_notify.py'
python3 -B -m unittest discover -s scripts/ci/tests -p 'test_quietmesh_delivery_faults.py'
bash -n scripts/quietmesh/notify-accept.sh scripts/quietmesh/notify-sample.sh
printf 'PASS offline notification acceptance; no infrastructure deployment or provider delivery\n'
