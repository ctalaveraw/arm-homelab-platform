# Portable capability review-only acceptance

The controller and notification service remain untouched during the storage
QA maintenance hold. This helper is for a nonroot workstation with Python
3.11+ and an existing Git checkout of the reviewed MCP source. Select the
exact reviewed commit, not an unreviewed remote tip. It executes that
trusted source's tests in a temporary local archive and removes it on exit.
It does not fetch, SSH, build or seal a controller release, change services,
move PVE artifacts, or activate notifications.

    bash scripts/quietmesh/portable-capability-acceptance.sh /path/to/mcp-control-plane-infra REVIEWED_40_HEX_COMMIT

Offline code coverage: all historical legacy tool declarations, narrower
read projections, SDK fixture conformance, reproducible bundle verification
and cold interpreter manifest resource measurement. No physical Android,
ARM64 controller or local LLM client acceptance is implied. Keep separate
release gates for real target measurements, independent provider identity,
actual boot persistence and storage maintenance clearance. Do not use this
helper on the active PVE/PBS recovery hosts.

The expanded legacy wave adds an explicit fixture suite for all 60 new
Linux primitives and four USB ADB reads, scope denials, route inventory
and versioned bundle verification. The helper runs that suite when
present; earlier P2 commits explicitly report its absence rather than
claiming acceptance. Choose the merged legacy-wave commit to exercise it.
No live device or service is contacted by the tests.

The previous portable-p2-offline-accept.sh remains a compatibility alias.
Newer reviewed commits also run the aggregate inventory and scoped artifact
metadata fixtures, with an explicit absent-suite message on older commits.

On newer reviewed commits the helper also runs all remaining unrestricted legacy route dispositions and the host inventory fixtures. It prints the separate provider manifest without live collection. Context-only and scope-required routes are not full migrated RPCs.
