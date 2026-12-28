# Controller cutover admission

The existing active service and native collectors are not redeployed for this review. The
old recovery lock is a coordination identity, not a file to copy to a new filesystem.
A completed-run copy is evidence custody, not active state migration or a separate backup.

1. Run `controller-cutover-review.py` with the deployed platform revision and
   deployed MCP revision, not latest main. Use the explicit `--privileged-read-only`
   flag with sudo if the sealed source is inaccessible to the operator. Git is run
   as runner. Review reports distinguish missing and inaccessible modules.
2. Enumerate actual participating producer and consumer unit/entrypoint bindings,
   including external scheduler, rollback, operator and publisher paths. Literal
   references alone cannot establish dependency closure.
3. Provide a separate approved backup destination. For the exact completed run
   already copied to SD custody, independently transfer the selected completed
   files to the backup mount. Verify the SD copy and backup against the pinned
   COPIED.json using `controller-backup-verify.py --source SOURCE --backup BACKUP
   --receipt SOURCE/COPIED.json --sha256 PIN`. This checks byte parity and distinct
   filesystem device; physical independence and application restore require
   separate evidence. Never use an unrelated automatic disk mount as a backup.
4. Obtain storage-owner clearance and writer quiescence separately. Freeze
   scheduled and external producers; preserve the existing lock inode until all
   old participants are fenced. No copy of the lock is a substitute.
5. Review an exact coordinated cutover plan for recovery work, terminal journal
   and eligible publisher state, including mount identity, ownership, ACLs,
   stream IDs, cursor/fence continuity, journal parity, and rollback.
6. Under a separate maintenance window, perform one coordinated state transition
   only when every participant can use the same lock domain. Keep the old source
   intact. Validate producer, publisher, consumer, restart and rollback
   continuity before allowing writes to the new path.
7. Retire old paths only after dependency closure and rollback acceptance; never
   delete live state or lock files as part of copy-only evidence admission.

The live publisher and notification owner are separate lanes. These tools
report evidence, not migration or cleanup authority, and do not change
notification state, credentials, service configuration, or storage.
