"""Local trusted source admission only; provider delivery remains independent."""
import grp
import importlib.util
import json
import os
import pwd
import subprocess
import sys
import time
from pathlib import Path

# Reuse installed notification implementation and common sender lock, without
# editing the notification thread's files or creating a second delivery path.
spec = importlib.util.spec_from_file_location(
    "quietmesh_notification_runtime", Path(__file__).with_name("recovery-notify.py"))
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)
trusted = runtime.trusted_source
source = runtime.sources


def load(current):
    gid = grp.getgrnam("quietmesh-notify").gr_gid
    uid = pwd.getpwnam("runner").pw_uid
    if os.geteuid() != pwd.getpwnam("quietmesh-notify").pw_uid:
        raise ValueError("sender identity required")
    snapshot = trusted.read_snapshot(runtime.ELIGIBLE_ROOT, uid, gid,
                                     runtime.ELIGIBLE_SOURCE, current)
    return gid, snapshot


def approval(gid):
    fd = os.open(runtime.ELIGIBLE_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        raw = trusted.read_file(fd, "approval.json", 0, 0o440, 4096, gid)
    finally:
        os.close(fd)
    return json.loads(raw, object_pairs_hook=trusted.unique)


def main():
    action, = sys.argv[1:]
    label = subprocess.check_output(["/usr/bin/findmnt", "-kn", "-M", "/srv/storage/state", "-t", "ext4", "-o", "LABEL"], text=True, timeout=5).strip()
    if label != "storage_sdcard":
        raise ValueError("persistent storage identity hold")
    current = time.time()
    gid, value = load(current)
    if action == "review":
        return trusted.candidate(value, current)
    approved = approval(gid)
    trusted.validate_candidate(value, approved, current)
    with runtime.sender_lock(runtime.STATE):
        if not runtime.EVENTS.exists():
            raise ValueError("existing event ledger required")
        if action == "activate":
            # Only the explicit owner-approved cutover invokes activation.
            changed = source.activate(runtime.EVENTS, value["source"], value["stream"],
                                      approved["initial_cursor"], approved["cutoff"], current)
            return {"activated": changed, **source.inspect_source(runtime.EVENTS, value["source"])}
        if action != "poll":
            raise ValueError("unknown action")
        result = trusted.admit_verified_snapshot(runtime.EVENTS, runtime.PROGRESS_STATE,
                                                 value, approved, current)
        return {**result, "head": len(value["rows"]),
                "cursor_lag": len(value["rows"]) - result["cursor"],
                "remaining": trusted.MAX_ROWS - len(value["rows"])}


if __name__ == "__main__":
    try:
        print(json.dumps(main(), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        sys.exit("HOLD eligible notification admission; inspect stream, approval and cursor")
