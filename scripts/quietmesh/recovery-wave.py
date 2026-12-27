"""R5C local operator: explicit COMPARE02 approval, private SSH, detached systemd jobs."""
import argparse
import fcntl
import hashlib
import json
import os
import pwd
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path("/home/runner/.local/state/quietmesh-recovery")
PROFILE = "pve01-vault01-compare02"
HOSTS = {"pve": "10.0.0.3", "pbs": "10.0.0.121"}
PINS = Path("/srv/storage/state/services/quietmesh-mcp/observations")
CANARY = "78bdba01c36a12e71bb9b819a2896b9a7a63738a151f6c11aa1d219f6346f55b"


def require(value, message):
    if not value:
        raise RuntimeError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def write(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def note(path, event):
    with (path / "events.jsonl").open("a") as stream:
        stream.write(json.dumps({"at": int(time.time()), **event}, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    print(json.dumps(event), flush=True)


def release_path():
    p = run(["sudo", "cat", "/run/quietmesh-mcp/release"], stdout=subprocess.PIPE).stdout.decode().strip()
    require(re.fullmatch(r"/srv/apps/quietmesh-mcp/releases/[a-f0-9]{40}", p), "release pointer")
    return Path(p)


def ssh_base(path, role):
    sockets = Path("/tmp") / ("quietmesh-wave-" + str(os.getuid()))
    sockets.mkdir(mode=0o700, exist_ok=True)
    require(sockets.resolve() == sockets and sockets.stat().st_uid == os.getuid() and not sockets.stat().st_mode & 0o077, "SSH socket directory")
    return ["ssh", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={path / (role + '.known_hosts')}", "-o", "GlobalKnownHostsFile=/dev/null", "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", f"ControlPath={sockets / (path.name[:20] + role)}", "-o", "ConnectTimeout=10"]


def connect(path):
    for role, host in HOSTS.items():
        pin = path / (role + ".known_hosts")
        if not pin.exists():
            write(pin, run(["sudo", "cat", str(PINS / (role + ".known_hosts"))], stdout=subprocess.PIPE).stdout)
        run(["ssh-keygen", "-F", host, "-f", str(pin)], stdout=subprocess.DEVNULL)
        args = ssh_base(path, role)
        if subprocess.run([*args, "-O", "check", "root@" + host], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode != 0:
            run([*args, "-M", "-N", "-f", "-o", "ControlPersist=24h", "root@" + host])


def remote(path, role, command, raw=None):
    args = ssh_base(path, role)
    host = "root@" + HOSTS[role]
    run([*args, "-O", "check", host], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return run([*args, "-o", "BatchMode=yes", host, command], input=raw, stdout=subprocess.PIPE).stdout


def cmd(path, approval, action, *args):
    stage = "/root/quietmesh-rollout-" + approval["release"]
    return "cd " + stage + " && " + shlex.join(["/usr/bin/python3", "-B", "-m", "ops.recovery_wave", action, path.name, *args])


def job(path, approval, role, work, mode, index=-1):
    args = ("--work-id", work, "--mode", mode, "--candidate", str(index))
    query = cmd(path, approval, "result", *args)
    ident = {"run_id": path.name, "work_id": work, "mode": mode, "candidate_index": index}
    unit = "qm-recovery-" + fingerprint(ident)[:40]
    result = json.loads(remote(path, role, query))
    if result["state"] == "not_started":
        note(path, {"phase": mode, "work_id": work, "candidate": index, "state": "submitted"})
        stage = "/root/quietmesh-rollout-" + approval["release"]
        launch = ["systemd-run", "--quiet", "--unit", unit, "--property=Type=exec", "--property=UMask=0077", "--working-directory=" + stage, "/usr/bin/python3", "-B", "-m", "ops.recovery_wave", "step", path.name, *args]
        remote(path, role, shlex.join(launch))
    while result["state"] in ("not_started", "pending_or_interrupted"):
        state = remote(path, role, "systemctl show " + unit + " -p ActiveState --value").decode().strip()
        if state not in ("active", "activating", "deactivating"):
            result = json.loads(remote(path, role, query))
            require(result["state"] == "accepted", "native step held or lost; inspect unit " + unit)
            break
        time.sleep(3)
        result = json.loads(remote(path, role, query))
    require(result["state"] == "accepted" and result["identity"] == ident, "native result hold or identity mismatch")
    receipt = path / (fingerprint(ident) + ".json")
    raw = json.dumps(result, sort_keys=True).encode()
    if receipt.exists():
        require(receipt.read_bytes() == raw, "replica receipt collision")
    else:
        write(receipt, raw)
    note(path, {"phase": mode, "work_id": work, "candidate": index, "state": "accepted", "seconds": result["finished"] - result["started"]})
    return result["result"]


def worker(path):
    approval = json.loads((path / "approval.json").read_bytes())
    require(fingerprint(approval) == path.name and int(time.time()) < approval["expires"], "approval identity or expiry")
    plan_raw = (path / "plan.json").read_bytes()
    require(hashlib.sha256(plan_raw).hexdigest() == approval["plan_sha"], "plan drift")
    with (BASE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        clean = False
        complete = False
        reader_removed = False
        ssh_closed = True
        try:
            bundle = json.dumps({"approval": approval, "plan": plan_raw.decode()}).encode()
            for role in HOSTS:
                remote(path, role, cmd(path, approval, "prepare"), bundle)
            # Secret travels only through authenticated SSH memory; no persistent controller copy.
            reader = remote(path, "pve", cmd(path, approval, "reader-export"))
            remote(path, "pbs", cmd(path, approval, "reader-stage"), reader)
            del reader
            rows = {r["work_id"]: r for r in json.loads(plan_raw)["queue"]}
            for work in approval["work_ids"]:
                if (path / "pause").exists():
                    note(path, {"state": "paused"})
                    clean = True
                    return
                require(int(time.time()) < approval["expires"], "approval expired")
                row = rows[work]
                source = job(path, approval, "pve", work, "census")
                if work == CANARY:
                    require(source["source"] == {"bytes": 4194304, "sha256": "b28eb90c6e5fda561d71ff21d7b25bed7dc21a0d46a37d71171c73f60fd627f0"}, "PVE canary receipt drift")
                receipt = remote(path, "pve", cmd(path, approval, "source-export", "--work-id", work))
                received = remote(path, "pbs", cmd(path, approval, "source-stage", "--work-id", work), receipt).decode().strip()
                require(received == hashlib.sha256(receipt).hexdigest(), "source transfer checksum")
                del receipt
                matched = False
                for index, _ in enumerate(row["candidates"]):
                    restored = job(path, approval, "pbs", work, "qualify", index)
                    require(restored["match"] == (restored["restored"] == source["source"]), "comparison disagreement")
                    if restored["match"]:
                        matched = True
                        break
                if not matched:
                    admission = job(path, approval, "pbs", work, "admission")
                    note(path, {"work_id": work, "state": "admission_preview", "fits": admission["fits_at_observation"], "bound_bytes": admission["bound_bytes"]})
                else:
                    note(path, {"work_id": work, "state": "historical_byte_match"})
            note(path, {"state": "complete", "release_authorized": False})
            clean = True
            complete = True
        except Exception as exc:
            # No subprocess output or arbitrary credential material.
            note(path, {"state": "hold", "reason": type(exc).__name__})
            raise
        finally:
            try:
                remote(path, "pbs", cmd(path, approval, "reader-clean"))
                reader_removed = True
            except Exception:
                note(path, {"state": "credential_cleanup_hold", "reason": "unresolved step or SSH loss; reader remains only in PBS /run"})
                if clean:
                    raise
            for role, host in HOSTS.items():
                result = subprocess.run([*ssh_base(path, role), "-O", "exit", "root@" + host], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                socket_path = Path("/tmp") / ("quietmesh-wave-" + str(os.getuid())) / (path.name[:20] + role)
                ssh_closed = ssh_closed and result.returncode == 0 and not socket_path.exists()
        if complete:
            write(path / "complete", b"complete\n")
            # This is a new native postcondition record, not a retroactive
            # terminal claim. Keep original completion semantics intact.
            try:
                write(path / "terminal-postconditions.json", json.dumps({
                "schema": 1, "run_id": path.name,
                "completion_sha256": hashlib.sha256(b"complete\n").hexdigest(),
                "approval_sha256": hashlib.sha256((path / "approval.json").read_bytes()).hexdigest(),
                "plan_sha256": hashlib.sha256(plan_raw).hexdigest(),
                "events_sha256": hashlib.sha256((path / "events.jsonl").read_bytes()).hexdigest(),
                "reader_cleanup": reader_removed, "ssh_exit": ssh_closed,
                "at": int(time.time()),
                }, sort_keys=True).encode())
            except OSError:
                print("HOLD: terminal marker unavailable; do not rerun recovery", flush=True)
    # Import after releasing the existing worker lock. Publication failure
    # must not relaunch payload work or invalidate the durable completion.
    if complete:
        try:
            result = subprocess.run(
                ["/usr/local/sbin/quietmesh-terminal-receipts", "import-native", path.name],
                check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if result.returncode:
                print("HOLD: terminal publication pending; do not rerun recovery", flush=True)
        except OSError:
            print("HOLD: terminal publisher unavailable; do not rerun recovery", flush=True)



def private_read(path, limit):
    """Read a bounded controller-owned regular file, never follow symlinks."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid()
                and not meta.st_mode & 0o077 and meta.st_nlink == 1
                and meta.st_size <= limit, "invalid status file")
        raw = stream.read(limit + 1)
        require(len(raw) <= limit, "status file exceeds limit")
        return raw


def status_summary(path, unit_state):
    """Controller status only; no SSH, sudo, credentials, or execution."""
    approval = json.loads(private_read(path / "approval.json", 65536))
    require(fingerprint(approval) == path.name and approval["profile"] == PROFILE,
            "approval identity")
    ids = approval["work_ids"]
    require(len(ids) == len(set(ids)) == 17
            and all(re.fullmatch(r"[a-f0-9]{64}", i) for i in ids), "approval scope")
    raw = private_read(path / "events.jsonl", 2**20) if (path / "events.jsonl").exists() else b""
    # A concurrent append may leave a partial last line. Do not accept it.
    partial = bool(raw and not raw.endswith(b"\n"))
    lines = raw.splitlines()
    if partial:
        lines.pop()
    events = [json.loads(line) for line in lines]
    dispositions = {}
    complete_event = None
    cleanup_hold = False
    terminal = "not_started"
    for event in events:
        state = event["state"]
        work = event.get("work_id")
        if work is not None:
            require(work in ids, "event scope")
        if state in ("historical_byte_match", "admission_preview"):
            require(work in ids, "disposition scope")
            if work in dispositions:
                require(dispositions[work] == state, "conflicting disposition")
            dispositions[work] = state
        elif state == "complete":
            require(event.get("release_authorized") is False, "complete event authority")
            complete_event = event
            cleanup_hold = False
        elif state == "credential_cleanup_hold":
            cleanup_hold = True
        terminal = state
    marker = False
    if (path / "complete").exists():
        marker = private_read(path / "complete", 64) == b"complete\n"
        require(marker, "invalid completion marker")
    accepted = (marker and complete_event is not None and not cleanup_hold
                and terminal == "complete" and not partial and set(dispositions) == set(ids))
    active = unit_state in ("active", "activating", "deactivating")
    controller_complete = accepted and unit_state == "inactive"
    state = ("complete" if controller_complete else "cleanup_hold" if cleanup_hold
             else "in_progress" if active else "paused" if terminal == "paused"
             else "hold_or_unconfirmed" if events or marker else "not_started")
    return {
        "run_id": path.name,
        "profile": PROFILE,
        "unit_state": unit_state,
        "state": state,
        "scope": len(ids),
        "historical_byte_matches": sum(v == "historical_byte_match" for v in dispositions.values()),
        "admission_previews": sum(v == "admission_preview" for v in dispositions.values()),
        "remaining": len(ids) - len(dispositions),
        "completion_marker": marker,
        "controller_recorded_cleanup": controller_complete,
        "journal_partial": partial,
        "release_authorized": False,
    }


def validate_fresh_receipt(value, approval, material, preflight):
    require(
        value.get("ok") is True
        and value.get("host") == "phy-home-srv-deb-proxmox-01"
        and value.get("proposal_id") == approval["proposal_id"]
        and value.get("source_run_id") == fingerprint(approval)
        and value.get("fresh_source") == material["source"]
        and value.get("source_identity") == material["identity"]
        and value.get("source_rehashed") is True
        and value.get("alias_removed") is True
        and value.get("qm_config_text_sha256") == preflight["qm_config_text_sha256"]
        and value.get("capture_authorized") is False
        and value.get("release_authorized") is False
        and type(value.get("checked_at")) is int
        and approval["expires"] - 900 <= value["checked_at"] <= approval["expires"],
        "fresh source receipt failed",
    )


def validate_pbs_preflight(value, key, material):
    admission = value["admission"]
    require(
        value.get("ok") is True
        and value.get("host") == "proxmox-backup-server-01"
        and value.get("proposal_id") == key
        and value.get("capture_authorized") is False
        and value.get("release_authorized") is False
        and admission["work_id"] == material["work_id"]
        and admission["identity"] == material["identity"]
        and admission["source"] == material["source"]
        and admission["fits_at_observation"] is True
        and admission["bound_bytes"] <= material["max_bound_bytes"]
        and admission["reservation_state"] == "not_reserved"
        and admission["execution_authorized"] is False
        and admission["release_authorized"] is False,
        "PBS admission receipt failed",
    )


def capture_preflight(*, fresh=False):
    """Foreground preflight, optionally rehash the exact source; never uploads."""
    run(["sudo", "-v"])
    release = release_path()
    raw = run(["sudo", "-u", "quietmesh-mcp", "--", "/bin/bash", "-c", 'cd "$1" && exec .venv/bin/python -B -m ops.export_recovery_plan /run/quietmesh-mcp/gateway /run/quietmesh-mcp/evidence.json /run/quietmesh-mcp/observations', "_", str(release)], stdout=subprocess.PIPE).stdout
    plan = json.loads(raw)
    require(plan["ok"] and plan["release_authorized"] is False, "plan unavailable")
    proposal = plan["capture_canary"]
    require(proposal["state"] == "preflight_required", "capture proposal held: " + str(proposal.get("reasons")))
    material = proposal["material"]
    key = proposal["proposal_id"]
    require(fingerprint(material) == key, "proposal identity")
    rows = [r for r in plan["queue"] if r["work_id"] == material["work_id"]]
    require(len(rows) == 1, "exact row")
    print("CAPTURE02", "fresh source check" if fresh else "preflight only", "—", material["volume"], "proposal", key)
    print("No capture, write window, reservation, or release. Wait for other recovery jobs to finish.")
    phrase = "SOURCECHECK" if fresh else "PREFLIGHT"
    require(input("Type " + phrase + " to check these two hosts: ") == phrase, "not approved")
    with (BASE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix="preflight-", dir=BASE) as directory:
            path = Path(directory)
            command = "cd /root/quietmesh-rollout-" + release.name + " && " + shlex.join(["/usr/bin/python3", "-B", "-m", "ops.recovery_wave", "capture-preflight", key])
            bundle = {"material": material, "row": rows[0]}
            try:
                connect(path)
                pve = json.loads(remote(path, "pve", command, json.dumps(bundle).encode()))
                require(pve["ok"] and pve["proposal_id"] == key and pve["host"] == "phy-home-srv-deb-proxmox-01" and pve["capture_authorized"] is False and pve["release_authorized"] is False, "PVE preflight failed")
                bundle["source"] = pve.pop("source_receipt")
                pbs = json.loads(remote(path, "pbs", command, json.dumps(bundle).encode()))
                validate_pbs_preflight(pbs, key, material)
                del bundle["source"]
                fresh_result = None
                if fresh:
                    approval = {
                        "schema": 1, "action": "capture-source-check",
                        "proposal_id": key, "release": release.name,
                        "nonce": secrets.token_hex(16), "expires": int(time.time()) + 900,
                    }
                    request = {"approval": approval, "bundle": bundle}
                    source_command = command.replace(" capture-preflight ", " capture-source-check ")
                    require(source_command != command, "native source action")
                    fresh_result = json.loads(remote(path, "pve", source_command, json.dumps(request).encode()))
                    validate_fresh_receipt(fresh_result, approval, material, pve)
                    # Recheck PBS native admission after the read. The hosts were not
                    # locked together; this remains a sample, not a reservation.
                    native_source = json.loads(remote(path, "pve", command, json.dumps(bundle).encode()))
                    require(native_source["qm_config_text_sha256"] == pve["qm_config_text_sha256"], "PVE config drift")
                    bundle["source"] = native_source["source_receipt"]
                    pbs = json.loads(remote(path, "pbs", command, json.dumps(bundle).encode()))
                    validate_pbs_preflight(pbs, key, material)
                    del bundle["source"]
                receipt = {"proposal_id": key, "release": release.name, "pve": pve, "pbs": pbs, "atomic_cross_host_sample": False, "reservation_state": "not_reserved", "capture_authorized": False, "release_authorized": False}
                if fresh_result is not None:
                    receipt["fresh_source_check"] = fresh_result
                dest = BASE / (("source-check-" if fresh else "preflight-") + key + "-" + secrets.token_hex(8) + ".json")
                write(dest, json.dumps(receipt, sort_keys=True).encode())
                print(json.dumps(receipt, sort_keys=True))
                print("PASS native preflight; not a capture approval. Receipt:", dest)
            finally:
                for role, host in HOSTS.items():
                    if (path / (role + ".known_hosts")).exists():
                        subprocess.run([*ssh_base(path, role), "-O", "exit", "root@" + host], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def capture_command(approval, action):
    stage = "/root/quietmesh-rollout-" + approval["release"]
    return "cd " + stage + " && " + shlex.join(["/usr/bin/python3", "-B", "-m", "ops.recovery_capture", action])


def capture_rows(plan, scope):
    require(plan["ok"] and plan["inventory_complete"] and plan["release_authorized"] is False and plan["plan_id"] == scope["plan_id"], "capture plan drift")
    by_id = {row["work_id"]: row for row in plan["queue"]}
    rows = [by_id[pin["work_id"]] for pin in scope["rows"]]
    require(len(rows) == len({row["work_id"] for row in rows}) == 30, "capture cohort cardinality")
    for row, pin in zip(rows, scope["rows"], strict=True):
        require(row["volume"] == pin["volume"] and row["source_receipt"] == pin["source"] and row["logical_bytes"] == 4194304 and row["vmid"] != 950 and row["operator_phase"] == "admission_observed_recheck_required", "capture row drift")
        require(all(c.get("comparison") in ("length_mismatch", "digest_mismatch") for c in row["candidates"]), "historical candidate not closed")
    return rows


def progress_checkpoint(work_id, run_id, completed, evidence_sha):
    """Best-effort telemetry only; never change the outcome of native recovery."""
    try:
        library = "/usr/local/lib/quietmesh-terminal"
        if library not in sys.path:
            sys.path.insert(0, library)
        from ops import progress_publish

        progress_publish.record(progress_publish.ROOT, work_id, run_id, completed, evidence_sha)
    except Exception:  # noqa: BLE001 - observation must not affect native execution
        print("Progress checkpoint unavailable; native recovery unchanged", file=sys.stderr, flush=True)


def progress_clear(work_id, run_id):
    try:
        library = "/usr/local/lib/quietmesh-terminal"
        if library not in sys.path:
            sys.path.insert(0, library)
        from ops import progress_publish

        progress_publish.clear(progress_publish.ROOT, work_id, run_id)
    except Exception:  # noqa: BLE001 - observation must not affect native execution
        print("Progress cleanup unavailable; observation expires", file=sys.stderr, flush=True)


def capture_pair(path, approval, row, predecessor):
    request = {"approval": approval, "row": row, "predecessor": predecessor}
    run_id = fingerprint({"approval": approval, "work_id": row["work_id"]})
    progress_checkpoint(row["work_id"], run_id, 0, fingerprint(request))
    args = ssh_base(path, "pve")
    # PVE native process holds both source locks until PBS has independently
    # verified the exact archive; no credentials or source payload on disk here.
    with subprocess.Popen([*args, "-o", "BatchMode=yes", "root@" + HOSTS["pve"], capture_command(approval, "source")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as source:
        try:
            source.stdin.write(json.dumps(request).encode() + b"\n")
            source.stdin.flush()
            # The native source read is bounded by its adapter; SSH must never
            # silently reconnect to a new principal or host.
            exported = json.loads(source.stdout.readline(9 * 2**20))
            require(exported["run_id"] == run_id and exported["receipt"]["source"] == row["source_receipt"], "source transport drift")
            progress_checkpoint(row["work_id"], run_id, 1, fingerprint(exported["receipt"]))
            result = json.loads(remote(path, "pbs", capture_command(approval, "launch"), json.dumps({"request": request, "exported": exported}).encode()))
            require(result["run_id"] == run_id and result["work_id"] == row["work_id"] and result["request_sha256"] == fingerprint(request) and result["source"] == row["source_receipt"] and result["predecessor"] == predecessor and result["successor"]["count"] == predecessor["count"] + 1 and result["restored"]["disk.img"] == row["source_receipt"] and all(result.get(key) is True for key in ("verified", "protected", "writer_revoked", "vault_read_only", "scratch_removed")) and result["release_authorized"] is False, "PBS capture evidence")
            progress_checkpoint(row["work_id"], run_id, 2, fingerprint(result))
            source.stdin.write(json.dumps({"run_id": run_id, "pbs_complete": True}).encode() + b"\n")
            source.stdin.flush()
            pve = json.loads(source.stdout.readline(65536))
            require(source.wait(timeout=120) == 0 and pve["run_id"] == run_id and pve["work_id"] == row["work_id"] and pve["source"] == row["source_receipt"] and pve["source_retained"] is True and pve["alias_removed"] is True and pve["release_authorized"] is False, "PVE terminal evidence")
        finally:
            if source.poll() is None:
                source.kill()
                source.wait()
    # Controller ledger: exact authenticated native responses, no payload.
    joined = {"schema": 1, "run_id": run_id, "approval": approval, "request_sha256": fingerprint(request), "pve": pve, "pbs": result, "at": int(time.time()), "release_authorized": False}
    write(path / (row["work_id"] + ".json"), json.dumps(joined, sort_keys=True).encode())
    progress_checkpoint(row["work_id"], run_id, 3, fingerprint(joined))
    return result["successor"]


def capture_worker(path):
    approval = json.loads(private_read(path / "approval.json", 65536))
    rows = json.loads(private_read(path / "rows.json", 8 * 2**20))
    predecessor = json.loads(private_read(path / "predecessor.json", 4096))
    require([row["work_id"] for row in rows] == approval["work_ids"] and [fingerprint(row) for row in rows] == approval["row_sha256"], "capture approval changed")
    require(fingerprint(approval) == path.name.removeprefix("capture-"), "capture run identity")
    with (BASE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # A durable one-shot launch latch prevents restarting a partially
        # completed capture after controller failure or manual systemd retry.
        # Existing P0 runs may lack the latch: reject any prior event or receipt.
        require(not any((path / name).exists() or (path / name).is_symlink()
                        for name in ("worker-started", "events.jsonl", "complete"))
                and not any((path / (r["work_id"] + suffix)).exists()
                            or (path / (r["work_id"] + suffix)).is_symlink()
                            for r in rows for suffix in (".json", ".hold.json")),
                "capture worker already started; reconcile receipts, do not replay")
        write(path / "worker-started", b"started\n")
        try:
            remote(path, "pbs", capture_command(approval, "install-fence"))
            for row in rows:
                require(time.time() < approval["expires"], "capture approval expired")
                note(path, {"phase": "capture", "work_id": row["work_id"], "state": "submitted"})
                try:
                    try:
                        predecessor = capture_pair(path, approval, row, predecessor)
                    except Exception:  # noqa: BLE001 - record uncertain native termination
                        # An interrupted or rejected pair may already have a PBS
                        # point. Record uncertainty, never invent cleanup or retry.
                        work_id = row["work_id"]
                        if not (path / (work_id + ".json")).exists():
                            hold = {"schema": 1, "run_id": fingerprint({"approval": approval, "work_id": work_id}), "work_id": work_id, "approval_sha256": fingerprint(approval), "row_sha256": fingerprint(row), "at": int(time.time()), "state": "uncertain", "release_authorized": False}
                            write(path / (work_id + ".hold.json"), json.dumps(hold, sort_keys=True).encode())
                            subprocess.run(["/usr/local/sbin/quietmesh-terminal-receipts", "import-capture-hold", path.name.removeprefix("capture-") + ":" + work_id], check=False)
                        note(path, {"phase": "capture", "work_id": work_id, "state": "held", "release_authorized": False})
                        raise RuntimeError("capture held; reconcile native intent and fence; no retry") from None
                    note(path, {"phase": "capture", "work_id": row["work_id"], "state": "accepted", "release_authorized": False})
                    result = subprocess.run(["/usr/local/sbin/quietmesh-terminal-receipts", "import-capture", path.name.removeprefix("capture-") + ":" + row["work_id"]], check=False)
                    require(result.returncode == 0, "terminal publication held; do not repeat capture")
                finally:
                    progress_clear(row["work_id"], fingerprint({"approval": approval, "work_id": row["work_id"]}))
            write(path / "complete", b"complete\n")
        finally:
            for role, host in HOSTS.items():
                subprocess.run([*ssh_base(path, role), "-O", "exit", "root@" + host], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def capture_start(action, canary_id):
    run(["sudo", "-v"])
    release = release_path()
    scope = json.loads(run(["sudo", "-u", "quietmesh-mcp", "cat", str(release / "config/recovery-capture02.json")], stdout=subprocess.PIPE).stdout)
    require(len(scope["rows"]) == 30, "capture scope")
    if action == "capture-canary":
        require(canary_id is None, "unexpected canary id")
        plan = json.loads(run(["sudo", "-u", "quietmesh-mcp", "--", "/bin/bash", "-c", 'cd "$1" && exec .venv/bin/python -B -m ops.export_recovery_plan /run/quietmesh-mcp/gateway /run/quietmesh-mcp/evidence.json /run/quietmesh-mcp/observations', "_", str(release)], stdout=subprocess.PIPE).stdout)
        all_rows = capture_rows(plan, scope)
        predecessor = scope["baseline"]
        rows = all_rows[:1]
        canary_receipt = None
    else:
        require(canary_id and re.fullmatch(r"[a-f0-9]{64}", canary_id), "accepted canary run ID required")
        prior = BASE / ("capture-" + canary_id)
        require(private_read(prior / "complete", 64) == b"complete\n", "canary incomplete")
        all_rows = json.loads(private_read(prior / "all-rows.json", 8 * 2**20))
        prior_approval = json.loads(private_read(prior / "approval.json", 65536))
        require(prior_approval["action"] == "capture02-canary" and prior_approval["release"] == release.name, "canary release changed")
        require([r["work_id"] for r in all_rows] == [r["work_id"] for r in scope["rows"]], "cohort drift")
        joined = json.loads(private_read(prior / (all_rows[0]["work_id"] + ".json"), 65536))
        require(joined["pve"]["source_retained"] is True and joined["pbs"]["verified"] is True and joined["pbs"]["protected"] is True and joined["pbs"]["vault_read_only"] is True, "canary native acceptance")
        predecessor = joined["pbs"]["successor"]
        canary_receipt = fingerprint(joined["pbs"])
        rows = all_rows[1:]
    print("CAPTURE02", len(rows), "exact 4MiB volumes; serial only; source retained; no release")
    for row in rows:
        print(row["volume"], row["work_id"][:12])
    phrase = "CAPTURE02-CANARY" if action == "capture-canary" else "CAPTURE02-COHORT " + canary_receipt[:16]
    if canary_receipt:
        print("Independently review canary evidence before approving the cohort.")
    require(input("Type " + phrase + " to authorize these writes with no competing jobs: ") == phrase, "not approved")
    approval = {"schema": 1, "action": "capture02-canary" if canary_receipt is None else "capture02-cohort", "release": release.name, "work_ids": [row["work_id"] for row in rows], "row_sha256": [fingerprint(row) for row in rows], "nonce": secrets.token_hex(16), "expires": int(time.time()) + 43200, "canary_receipt": canary_receipt}
    path = BASE / ("capture-" + fingerprint(approval))
    path.mkdir(mode=0o700)
    for name, value in (("approval", approval), ("rows", rows), ("all-rows", all_rows), ("predecessor", predecessor)):
        write(path / (name + ".json"), json.dumps(value, sort_keys=True).encode())
    shutil.copyfile(__file__, path / "runner.py")
    connect(path)
    unit = "quietmesh-capture02-" + fingerprint(approval)[:32]
    run(["sudo", "systemd-run", "--unit", unit, "--uid=runner", "--gid=runner", "--property=UMask=0077", "--collect", "/usr/bin/python3", str(path / "runner.py"), "capture-worker", fingerprint(approval)])
    print("Run ID:", fingerprint(approval))
    print("Monitor: sudo journalctl -fu " + unit)


def main():
    os.umask(0o077)
    require(socket.gethostname() == "home-phy-srv-deb-gitops-controller-01" and pwd.getpwuid(os.getuid()).pw_name == "runner", "R5C runner required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "resume", "status", "summary", "pause", "worker", "capture-preflight", "capture-source-check", "capture-canary", "capture-cohort", "capture-worker"))
    parser.add_argument("run_id", nargs="?")
    args = parser.parse_args()
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(BASE.resolve() == BASE and BASE.stat().st_uid == os.getuid() and not BASE.stat().st_mode & 0o077, "controller state path")
    if args.action in ("capture-canary", "capture-cohort"):
        capture_start(args.action, args.run_id)
        return
    if args.action == "capture-worker":
        require(args.run_id and re.fullmatch(r"[a-f0-9]{64}", args.run_id), "capture run identity")
        capture_worker(BASE / ("capture-" + args.run_id))
        return
    if args.action in ("capture-preflight", "capture-source-check"):
        require(not args.run_id, "unexpected run id")
        capture_preflight(fresh=args.action == "capture-source-check")
        return
    if args.action == "run":
        require(not args.run_id, "unexpected run id")
        run(["sudo", "-v"])
        for old in BASE.iterdir():
            if old.is_dir() and re.fullmatch(r"[a-f0-9]{64}", old.name):
                require((old / "complete").exists(), "unfinished wave: resume or inspect existing run")
        release = release_path()
        raw = run(["sudo", "-u", "quietmesh-mcp", "--", "/bin/bash", "-c", 'cd "$1" && exec .venv/bin/python -B -m ops.export_recovery_plan /run/quietmesh-mcp/gateway /run/quietmesh-mcp/evidence.json /run/quietmesh-mcp/observations', "_", str(release)], stdout=subprocess.PIPE).stdout
        plan = json.loads(raw)
        scope = json.loads(run(["sudo", "-u", "quietmesh-mcp", "cat", str(release / "config/recovery-compare02.json")], stdout=subprocess.PIPE).stdout)
        require(plan["ok"] and plan["inventory_complete"] and plan["plan_id"] == scope["plan_id"] and plan["release_authorized"] is False, "plan drift")
        rows = {row["work_id"]: row for row in plan["queue"]}
        ids = [r["work_id"] for r in scope["rows"]]
        require(len(ids) == len(set(ids)) == 17 and ids[0] == CANARY and all(rows[i]["pool"] == "vmdata-bulk" and rows[i]["state"] == "compare_or_census_required" for i in ids), "scope")
        print("COMPARE02 exact 17 bulk rows, first canary then serial reads; no capture or release.")
        for i in ids:
            print(rows[i]["volume"], rows[i]["logical_bytes"], i[:12])
        require(input("Type COMPARE02 to approve this exact plan (no competing jobs): ") == "COMPARE02", "not approved")
        approval = {"schema": 1, "profile": PROFILE, "plan_sha": hashlib.sha256(raw).hexdigest(), "release": release.name, "work_ids": ids, "expires": int(time.time()) + 82800, "nonce": secrets.token_hex(16)}
        path = BASE / fingerprint(approval)
        path.mkdir(mode=0o700)
        write(path / "plan.json", raw)
        write(path / "approval.json", json.dumps(approval, sort_keys=True).encode())
        shutil.copyfile(__file__, path / "runner.py")
    else:
        require(args.run_id and re.fullmatch(r"[a-f0-9]{64}", args.run_id), "exact run id required")
        path = BASE / args.run_id
        require(path.is_dir() and path.resolve() == path, "unknown run")
        if args.action == "summary":
            unit = "quietmesh-compare02-" + path.name[:32]
            observed = subprocess.run(["systemctl", "show", unit, "-p", "ActiveState", "--value"],
                                      check=False, capture_output=True, text=True)
            state = observed.stdout.strip() if observed.returncode == 0 else "unavailable"
            print(json.dumps(status_summary(path, state), sort_keys=True))
            return
        if args.action == "status":
            print((path / "events.jsonl").read_text() if (path / "events.jsonl").exists() else "Not launched")
            return
        if args.action == "pause":
            (path / "pause").touch()
            print("Pause requested after current item; no force-stop")
            return
        if args.action == "worker":
            worker(path)
            return
        require(not (path / "complete").exists(), "already complete")
        unit = "quietmesh-compare02-" + path.name[:32]
        active = subprocess.run(["systemctl", "is-active", "--quiet", unit], check=False)
        require(active.returncode != 0, "wave already active")
        (path / "pause").unlink(missing_ok=True)
        run(["sudo", "-v"])
    connect(path)
    unit = "quietmesh-compare02-" + path.name[:32]
    run(["sudo", "systemd-run", "--unit", unit, "--uid=runner", "--gid=runner", "--property=UMask=0077", "--collect", "/usr/bin/python3", str(path / "runner.py"), "worker", path.name])
    print("Run ID:", path.name)
    print("Monitor: sudo journalctl -fu " + unit)


if __name__ == "__main__":
    main()

