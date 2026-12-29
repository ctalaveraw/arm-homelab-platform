#!/usr/bin/env bash
# Operator-run controller acceptance. Never reads provider credentials.
set -euo pipefail

mode=${1:---read-only}
if [[ ( ( "$mode" == --activate-trusted-source || "$mode" == --activate-progress ) && $# != 2 ) || ( "$mode" != --activate-trusted-source && "$mode" != --activate-progress && $# -gt 1 ) || ( "$mode" != --read-only && "$mode" != --test-delivery && "$mode" != --test-receipt && "$mode" != --test-source && "$mode" != --test-policy && "$mode" != --test-journal && "$mode" != --audit-journal && "$mode" != --test-shadow && "$mode" != --init-shadow && "$mode" != --check-shadow && "$mode" != --test-health && "$mode" != --test-provider && "$mode" != --test-wave && "$mode" != --test-lifecycle && "$mode" != --test-readiness && "$mode" != --test-archive && "$mode" != --test-integration && "$mode" != --review-cutover && "$mode" != --test-progress && "$mode" != --test-progress-state && "$mode" != --test-bounded-provider && "$mode" != --test-paired && "$mode" != --backup-paired && "$mode" != --review-trusted-source && "$mode" != --review-trusted-progress && "$mode" != --test-activation && "$mode" != --prepare-activation && "$mode" != --activate-trusted-source && "$mode" != --pause-activation && "$mode" != --resume-activation && "$mode" != --test-live-progress && "$mode" != --prepare-progress-activation && "$mode" != --activate-progress && "$mode" != --pause-progress-activation && "$mode" != --resume-progress-activation ) ]]; then
    echo "Usage: sudo bash scripts/quietmesh/notify-accept.sh [--read-only|--test-delivery|--test-receipt|--test-source|--test-policy|--test-journal|--audit-journal|--test-shadow|--init-shadow|--check-shadow|--test-health|--test-provider|--test-wave|--test-lifecycle|--test-readiness|--test-archive|--test-integration|--review-cutover|--test-progress|--test-progress-state|--test-bounded-provider|--test-paired|--backup-paired|--review-trusted-source|--review-trusted-progress|--test-activation|--prepare-activation|--activate-trusted-source SHA256|--pause-activation|--resume-activation|--test-live-progress|--prepare-progress-activation|--activate-progress SHA256|--pause-progress-activation|--resume-progress-activation]" >&2
    exit 2
fi
expected=home-phy-srv-deb-gitops-controller-01
observed=$(hostname -s)
echo "Controller: observed=$observed expected=$expected"
if [[ "$observed" != "$expected" || $EUID != 0 ]]; then
    echo "HOLD: run as root on the notification controller" >&2
    exit 1
fi
label=$(findmnt -kn -M /srv/storage/state -t ext4 -o LABEL || true)
echo "State mount: observed=${label:-missing} expected=storage_sdcard"
if [[ "$label" != storage_sdcard ]]; then
    echo "HOLD: notification state mount unavailable" >&2
    exit 1
fi
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
program=/usr/local/libexec/quietmesh-recovery-notify.py
for pair in "recovery-notify.py:$program" "notification_core.py:/usr/local/libexec/notification_core.py" "notification_activation.py:/usr/local/libexec/notification_activation.py" "notification_archive.py:/usr/local/libexec/notification_archive.py" "notification_provider.py:/usr/local/libexec/notification_provider.py" "notification_gotify.py:/usr/local/libexec/notification_gotify.py" "notification_adapters.py:/usr/local/libexec/notification_adapters.py" "notification_route_authority.py:/usr/local/libexec/notification_route_authority.py" "notification_route_control.py:/usr/local/libexec/notification_route_control.py" "notification_route_host.py:/usr/local/libexec/notification_route_host.py" "notification_route_provision.py:/usr/local/libexec/notification_route_provision.py" "notification_routing.py:/usr/local/libexec/notification_routing.py" "notification_portable.py:/usr/local/libexec/notification_portable.py" "notification_receipts.py:/usr/local/libexec/notification_receipts.py" "notification_source.py:/usr/local/libexec/notification_source.py" "notification_trusted_source.py:/usr/local/libexec/notification_trusted_source.py" "notification_policy.py:/usr/local/libexec/notification_policy.py" "notification_focus.py:/usr/local/libexec/notification_focus.py" "notification_progress.py:/usr/local/libexec/notification_progress.py" "notification_progress_runtime.py:/usr/local/libexec/notification_progress_runtime.py" "notification_progress_source.py:/usr/local/libexec/notification_progress_source.py" "notification_progress_state.py:/usr/local/libexec/notification_progress_state.py" "notification_journal_audit.py:/usr/local/libexec/notification_journal_audit.py" "notify-sample.sh:/usr/local/libexec/quietmesh-notify-sample"; do
    src=${pair%%:*}
    dest=${pair#*:}
    if ! cmp -s -- "$source_dir/$src" "$dest"; then
        echo "HOLD: installed $src differs from checkout" >&2
        exit 1
    fi
    echo "PASS installed $src"
done

notify() {
    /usr/sbin/runuser -u quietmesh-notify -- /usr/bin/python3 -IB "$program" "$@"
}

# Match User, Group and SupplementaryGroups in the sampler systemd unit.
# Do not grant permanent group membership or inherit unrelated groups.
run_as_sampler() {
    /usr/sbin/runuser -u quietmesh-mcp -g quietmesh-mcp -G quietmesh-notify -- "$@"
}
# Report exact service/timer state; no journal payloads or environment values.
systemctl list-timers 'quietmesh-notify-*' --no-pager
for unit in quietmesh-notify-sample.timer quietmesh-notify-send.timer; do
    enabled=$(systemctl is-enabled "$unit" || true)
    active=$(systemctl is-active "$unit" || true)
    echo "$unit enabled=$enabled active=$active"
done
echo "=== Notification state before test (loaded sender policy) ==="
notify diagnose-deployed
if [[ "$mode" == --test-source ]]; then
    notify source-self-test
elif [[ "$mode" == --test-paired ]]; then
    notify paired-integration-self-test
    notify trusted-source-review
elif [[ "$mode" == --backup-paired ]]; then
    notify pair-archive-export
elif [[ "$mode" == --review-trusted-source || "$mode" == --review-trusted-progress ]]; then
    if [[ "$mode" == --review-trusted-source ]]; then
        review=$(notify trusted-source-review)
        expected_review=eligible_contract_review
    else
        review=$(notify trusted-progress-review)
        expected_review=authenticated_contract_review
    fi
    printf '%s\n' "$review"
    if ! /usr/bin/python3 -I -c 'import json,sys; sys.exit(json.load(sys.stdin).get("state") != sys.argv[1])' "$expected_review" <<< "$review"; then
        echo "HOLD: producer publication not ready; no activation or delivery attempted." >&2
        exit 1
    fi
elif [[ "$mode" == --test-live-progress ]]; then
    notify progress-live-self-test
elif [[ "$mode" == --prepare-progress-activation || "$mode" == --pause-progress-activation || "$mode" == --resume-progress-activation ]]; then
    /usr/bin/python3 -IB "$program" "${mode#--}"
elif [[ "$mode" == --activate-progress ]]; then
    /usr/bin/python3 -IB "$program" activate-progress "$2"
elif [[ "$mode" == --test-activation ]]; then
    notify activation-self-test
elif [[ "$mode" == --prepare-activation ]]; then
    /usr/bin/python3 -IB "$program" prepare-activation
elif [[ "$mode" == --activate-trusted-source ]]; then
    /usr/bin/python3 -IB "$program" activate-trusted-source "$2"
elif [[ "$mode" == --pause-activation ]]; then
    /usr/bin/python3 -IB "$program" pause-activation
elif [[ "$mode" == --resume-activation ]]; then
    /usr/bin/python3 -IB "$program" resume-activation
elif [[ "$mode" == --test-progress-state ]]; then
    notify progress-state-self-test
elif [[ "$mode" == --test-progress ]]; then
    notify progress-self-test
elif [[ "$mode" == --test-integration ]]; then
    notify integration-self-test
elif [[ "$mode" == --test-archive ]]; then
    notify archive-self-test
elif [[ "$mode" == --test-readiness ]]; then
    notify readiness-self-test
elif [[ "$mode" == --test-lifecycle ]]; then
    notify lifecycle-self-test
elif [[ "$mode" == --test-wave ]]; then
    notify wave-self-test
elif [[ "$mode" == --test-provider ]]; then
    notify provider-self-test
elif [[ "$mode" == --test-health ]]; then
    notify delivery-health-self-test
elif [[ "$mode" == --test-policy ]]; then
    notify policy-self-test
elif [[ "$mode" == --test-journal ]]; then
    notify journal-self-test
elif [[ "$mode" == --test-shadow ]]; then
    notify journal-shadow-self-test
elif [[ "$mode" == --audit-journal || "$mode" == --init-shadow || "$mode" == --check-shadow || "$mode" == --review-cutover ]]; then
    notify_root=/srv/storage/state/services/quietmesh-notify
    if ! run_as_sampler /usr/bin/test -x "$notify_root" || ! run_as_sampler /usr/bin/test -x "$notify_root/feed"; then
        echo "HOLD: sampler service identity cannot traverse notification state" >&2
        exit 1
    fi
    if [[ "$mode" != --audit-journal && "$mode" != --review-cutover ]] && ! run_as_sampler /usr/bin/test -w "$notify_root/feed"; then
        echo "HOLD: sampler service identity cannot write shadow checkpoint directory" >&2
        exit 1
    fi
    echo "PASS sampler service identity state access"
    if [[ "$mode" == --review-cutover ]]; then
        notify integration-self-test
    fi
    run_as_sampler /usr/local/libexec/quietmesh-notify-sample "$mode"
fi
if [[ "$mode" == --test-bounded-provider ]]; then
    canary_unit=quietmesh-notify-canary.service
    canary_fragment=/etc/systemd/system/$canary_unit
    if ! cmp -s -- "$source_dir/../../ansible/templates/$canary_unit.j2" "$canary_fragment" ||
        [[ "$(systemctl show "$canary_unit" -p FragmentPath --value)" != "$canary_fragment" ||
           -n "$(systemctl show "$canary_unit" -p DropInPaths --value)" ||
           "$(systemctl show "$canary_unit" -p NeedDaemonReload --value)" != no ]]; then
        echo "HOLD: static canary unit differs from the reviewed checkout or loaded definition" >&2
        exit 1
    fi
    echo "=== Explicit synthetic bounded-provider canary; no sample refresh or queue writes ==="
    if ! systemctl start quietmesh-notify-canary.service; then
        echo "HOLD: canary not accepted; outcome may be unknown. Check phone before retrying." >&2
        systemctl show quietmesh-notify-canary.service --property=Id,Result,ExecMainStatus --no-pager
        exit 1
    fi
    systemctl show quietmesh-notify-canary.service --property=Id,Result,ExecMainStatus --no-pager
    echo "Check phone for QuietMesh bounded provider test (synthetic only)."
fi
if [[ "$mode" == --test-delivery || "$mode" == --test-receipt ]]; then
    echo "=== Refresh observation and queue explicitly synthetic event ==="
    systemctl start quietmesh-notify-sample.service
    if [[ "$mode" == --test-receipt ]]; then
        notify enqueue-receipt-test concise
    else
        notify enqueue-test concise
    fi
    # Only the existing isolated service has provider credentials and sends.
    if ! systemctl start quietmesh-notify-send.service; then
        echo "HOLD: sender service failed; inspect redacted service results" >&2
        notify diagnose-deployed
        exit 1
    fi
    echo "=== Notification state after sender ==="
    notify diagnose-deployed
    if [[ "$mode" == --test-receipt ]]; then
        echo "Check phone for QuietMesh receipt test · Operation accepted (synthetic only)."
    else
        echo "Check phone for QuietMesh notification · Delivery test (synthetic only)."
    fi
fi
for unit in quietmesh-notify-sample.service quietmesh-notify-send.service; do
    systemctl show "$unit" --property=Id,Result,ExecMainStatus --no-pager
done
if [[ "$mode" == --test-source ]]; then
    echo "PASS controller inspection and isolated source cursor test; no delivery attempted."
elif [[ "$mode" == --test-paired ]]; then
    echo "PASS controller inspection, isolated paired source/restore and read-only producer review; no delivery attempted."
elif [[ "$mode" == --backup-paired ]]; then
    echo "PASS explicit private paired archive and disposable restore rehearsal; no production restoration."
elif [[ "$mode" == --review-trusted-source || "$mode" == --review-trusted-progress ]]; then
    echo "PASS read-only producer review; no activation or delivery."
elif [[ "$mode" == --test-live-progress ]]; then
    echo "PASS isolated live progress authorization and dispatch; no production activation or delivery."
elif [[ "$mode" == --prepare-progress-activation || "$mode" == --activate-progress || "$mode" == --pause-progress-activation || "$mode" == --resume-progress-activation ]]; then
    echo "PASS owner progress control; no synchronous provider delivery attempted."
elif [[ "$mode" == --test-activation ]]; then
    echo "PASS isolated activation, pause/resume and sender polling; no production activation or delivery attempted."
elif [[ "$mode" == --prepare-activation || "$mode" == --activate-trusted-source || "$mode" == --pause-activation || "$mode" == --resume-activation ]]; then
    echo "PASS explicit owner source control; no synchronous provider delivery attempted."
elif [[ "$mode" == --test-progress-state ]]; then
    echo "PASS controller inspection and isolated durable progress state test; no delivery attempted."
elif [[ "$mode" == --test-bounded-provider ]]; then
    echo "PASS synthetic canary service; phone receipt requires operator confirmation."
elif [[ "$mode" == --test-progress ]]; then
    echo "PASS controller inspection and isolated operation progress test; no delivery attempted."
elif [[ "$mode" == --test-integration || "$mode" == --review-cutover ]]; then
    echo "PASS controller inspection and isolated integration rehearsal; no production activation or delivery attempted."
elif [[ "$mode" == --test-archive ]]; then
    echo "PASS controller inspection and isolated archive restore rehearsal; no delivery attempted."
elif [[ "$mode" == --test-readiness ]]; then
    echo "PASS controller inspection and isolated journal readiness test; no delivery attempted."
elif [[ "$mode" == --test-lifecycle ]]; then
    echo "PASS controller inspection and isolated lifecycle test; no delivery attempted."
elif [[ "$mode" == --test-wave ]]; then
    echo "PASS controller inspection and isolated delivery wave test; no delivery attempted."
elif [[ "$mode" == --test-provider ]]; then
    echo "PASS controller inspection and isolated provider adapter test; no delivery attempted."
elif [[ "$mode" == --test-health ]]; then
    echo "PASS controller inspection and isolated delivery health test; no delivery attempted."
elif [[ "$mode" == --test-policy ]]; then
    echo "PASS controller inspection and isolated cadence policy test; no delivery attempted."
elif [[ "$mode" == --test-journal ]]; then
    echo "PASS controller inspection and isolated journal shadow audit; no delivery attempted."
elif [[ "$mode" == --audit-journal ]]; then
    echo "PASS controller inspection and read-only terminal journal audit; no delivery attempted."
elif [[ "$mode" == --test-shadow ]]; then
    echo "PASS controller inspection and isolated continuity checkpoint test; no delivery attempted."
elif [[ "$mode" == --init-shadow || "$mode" == --check-shadow ]]; then
    echo "PASS controller inspection and shadow continuity checkpoint; no delivery attempted."
else
    echo "PASS controller inspection; phone receipt and observer freshness require review."
fi

