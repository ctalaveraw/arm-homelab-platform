# Notification boot and genuine delivery closeout

PR96/97 already provide offline phone/fence acceptance and opt-in independent
backup. This addition does not install a service or change a production cursor,
fence, provider, source, backup, timer or native runner.

After actual storage maintenance clearance, retain private pre/post JSON
objects on an independent review machine. Each has exactly these keys:

- hostname: actual controller hostname
- boot_id: /proc/sys/kernel/random/boot_id
- state_mount_uuid: actual mounted persistent filesystem UUID (not autofs)
- units: map of quietmesh-mcp.service, quietmesh-eligible-source.timer,
  quietmesh-notify-sample.timer and quietmesh-notify-send.timer, each with
  enabled and active strings from systemctl is-enabled/is-active
- status: unmodified JSON status from notify-accept.sh --read-only
- source_review: unmodified authenticated_contract_review JSON from the existing
  read-only progress producer review (fresh stream, prefix and terminal cursor)
- receipt_audit: unmodified actual audit-receipt JSON described in
  quietmesh-notification-disaster-recovery.md, same exact genuine receipt

Use the independently captured phone witness and the existing PR96
notification_acceptance_evidence.py result as the third input. Do not
manufacture an event or reset a fence just to obtain a passing report.
Retain the raw command receipts, timestamps and source custody separately.

    python3 scripts/quietmesh/notification_boot_evidence.py \
      --before /private/before.json --after /private/after.json \
      --phone-evidence /private/phone-evidence-result.json

A result of consistent_for_owner_review means the supplied evidence is
internally consistent: new boot ID, same state UUID and host, healthy units,
fresh sample, unchanged cursor, terminal/provider settlement, exact fence
and correlated owner phone witness. It does not independently authenticate
the captures or prove a physical reboot or exactly-once provider delivery.
If real events arrived across reboot, reconcile those receipts separately
rather than suppressing them or changing the input to pass the comparison.
No reboot, storage mutation, provider request, replay or enablement is
performed. Keep the independent backup and retention work separate.
