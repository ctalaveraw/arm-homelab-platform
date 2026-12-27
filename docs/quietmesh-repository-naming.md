# QuietMesh platform repository naming

Use names that describe operational responsibility, not conversation
milestones. Prefer kebab-case for scripts, playbooks, templates and
documentation, snake_case for Python. Keep wave references in release
history, not new runtime paths. Machine identities, evidence IDs, schema
versions, service user names and systemd units are compatibility contracts.

| Existing path | Proposed responsibility-based name |
| --- | --- |
| scripts/quietmesh/portable-p2-offline-accept.sh | scripts/quietmesh/portable-capability-acceptance.sh (compatibility alias retained) |
| scripts/quietmesh/recovery-wave.py | scripts/quietmesh/recovery-comparison-orchestrator.py (review scope first) |
| docs/quietmesh-portable-wave-acceptance.md | docs/quietmesh-portable-contract-acceptance.md |
| docs/quietmesh-portable-p2.md | docs/quietmesh-portable-capability-review.md |

Only the first entry is implemented in this change, with the former name
forwarding to the canonical helper. No deployment script, timer, service,
notification producer, on-host artifact, path policy or privileged execution
contract is renamed. The remaining entries are candidates, to be checked
against actual responsibilities and all references before moving them.

Before a subsequent rename, inventory all references in Ansible, CI, shell,
systemd, documentation, Python, operator runbooks and the MCP repo; preserve
old entry points where needed; test both invocation paths and rollback.
Any runtime migration is a separately cleared maintenance operation.

## Implemented source-document migration

The portable capability review and portable contract acceptance documents now use descriptive canonical filenames. The old paths remain navigation aliases. No deployed path, systemd identity, recovery runner or notification contract changes.
