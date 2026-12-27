# P2 portable runtime acceptance

QuietMesh P2 adds an independent, opt-in local CLI and MCP stdio runtime.
It does not launch another unit or change the existing recovery tunnel,
PVE/PBS native artifacts, notification services, credentials or receipts.

The existing sealed ARM release build calls the portable smoke check
under quietmesh-mcp (never root) before writing the sealed receipt. It
also rechecks a reused release. All four required portable artifacts
must exist as regular non-symlink files, or all must be absent (pre-P2
migration compatibility). It applies a 30-second timeout with a 5-second
kill grace and a 256 MiB virtual-address-space cap. The smoke reads
local bounded OS metrics and exercises paging/scope; no persistent
state, external connections or recovery operations.

This is a build acceptance gate, not provision of a portable endpoint.
Existing stage-release, source SHA/digest, isolated uv build, native
artifact comparison, active-job guards and activation rollback remain
unchanged. Keep the prior release for rollback. No new deployment
parameters or root SSH to native hosts are needed for a gateway-only
change when the existing native artifact comparison succeeds.

After storage QA and P1 acceptance, use the normal reviewed
gateway-only rollout (unless native artifact drift requires a full
rollout). Expected log: PASS portable local contract followed by the
existing exact 18-tool acceptance and enabled service state. For
standalone Linux installations, see the MCP repository's
docs/portable-runtime.md; no dependency on the ARM controller is required.

Do not interpret a green build as independent native recovery
acceptance, Android validation, or permission to initiate capture or
release. Owner reviews/merges/deploys; active MANUAL02 remains untouched.
