# Trusted terminal source (separate from notification sender)

Use after the sealed MCP release is active and storage QA has finished its
current run. From the controller at /srv/platform:

    ansible-playbook -K ansible/playbooks/quietmesh-eligible-source.yml \
      -e quietmesh_release_sha=REVIEWED_MCP_RELEASE_SHA \
      -e quietmesh_eligible_enable=true

The playbook installs an independent boot-enabled heartbeat and imports the
exact historical MANUAL02 report. It does not write PBS/PVE or activate a
notification consumer. No IP addresses or SSH keys used. Inspect:

    systemctl is-enabled quietmesh-eligible-source.timer
    systemctl is-active quietmesh-eligible-source.timer
    systemctl show quietmesh-eligible-source.service -p Result -p ExecMainStatus
    sudo journalctl -u quietmesh-eligible-source.service -n 10 --no-pager

Use notification PR #92's existing sender (no competing consumer/timer).
After deploying that notification release, activate the exact owner-reviewed
future-only cutoff:

    sudo bash scripts/quietmesh/notify-accept.sh --test-activation
    sudo bash scripts/quietmesh/notify-accept.sh --review-trusted-source
    sudo bash scripts/quietmesh/notify-accept.sh --backup-paired
    sudo bash scripts/quietmesh/notify-accept.sh --prepare-activation
    sudo bash scripts/quietmesh/notify-accept.sh --activate-trusted-source CANDIDATE_SHA256

Replace CANDIDATE_SHA256 with the exact printed candidate digest within 15 minutes.

After activation, exercise an actual new local read-only evidence verification,
not a capture, restore, historical replay or release:

    (cd /usr/local/lib/quietmesh-terminal &&
      python3 -Bs -m ops.eligible_publish audit-manual02)
    sudo systemctl start quietmesh-eligible-source.service
    /usr/local/sbin/quietmesh-terminal-receipts publish
    sudo systemctl start quietmesh-notify-send.service

Run the audit as runner. Confirm the phone receives the distinct evidence audit
notification; check cursor lag, then rerun the producer and sender oneshot services and repeat
the same audit (it returns appended=false). Inspect sender acceptance and verify
no duplicate event. Test a controller reboot only after active recovery ends.
If cutover partially fails do not delete approval or reset the ledger; inspect
and reconcile explicitly.
