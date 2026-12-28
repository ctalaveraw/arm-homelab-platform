"""Install one owner-admitted private route; never restart gateway or storage writers."""

import argparse
import grp
import hashlib
import json
import os
import pwd
import re
import stat
import subprocess
import sys
from pathlib import Path

STATE = Path("/srv/storage/state")
ROOT = STATE / "services/quietmesh-mcp"
CUSTODY = STATE / "services/quietmesh-operator/remote-endpoints"
RUN = Path("/run/quietmesh-device-routes")
UNIT = Path("/etc/systemd/system")
TMPFILES = Path("/etc/tmpfiles.d")
SHA = re.compile(r"[a-f0-9]{64}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
CONTROLLER = "home-phy-srv-deb-gitops-controller-01"
MOUNT_UUID = "03482d24-f6c3-4049-9abe-fa17889990b9"
PROXY = "/usr/lib/systemd/systemd-socket-proxyd"


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def command(*args):
    return subprocess.check_output(args, text=True, timeout=30).strip()


def canonical(path):
    need(path.is_absolute() and path.resolve() == path, "redirected path")


def private_file(path, owner, pin=None):
    canonical(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        need(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == owner
            and info.st_nlink == 1
            and not info.st_mode & 0o077
            and info.st_size <= 16384,
            "private source file",
        )
        data = stream.read(16385)
    need(
        len(data) <= 16384 and (pin is None or hashlib.sha256(data).hexdigest() == pin),
        "source pin",
    )
    return data


def directory(path, uid, gid, mode):
    canonical(path)
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        pass
    else:
        os.chown(path, uid, gid)
        os.chmod(path, mode)
    info = path.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (uid, gid, mode),
        "directory custody",
    )


def existing_or_new(path, data, uid, gid, mode):
    canonical(path)
    if path.exists():
        info = path.lstat()
        need(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
            == (uid, gid, mode)
            and info.st_size == len(data)
            and path.read_bytes() == data,
            "existing file differs",
        )
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        os.fchown(stream.fileno(), uid, gid)
        os.fchmod(stream.fileno(), mode)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def unit_text(device, source):
    need(NAME.fullmatch(device), "endpoint id")
    target = RUN / device / "quietmesh-native.sock"
    unit = "quietmesh-operator-" + device
    socket = f"""[Unit]
Description=QuietMesh gateway-private {device} listener
After=systemd-tmpfiles-setup.service

[Socket]
ListenStream={target}
SocketUser=quietmesh-mcp
SocketGroup=quietmesh-mcp
SocketMode=0600
RemoveOnStop=yes
Service={unit}.service

[Install]
WantedBy=sockets.target
"""
    service = f"""[Unit]
Description=QuietMesh scoped {device} Unix forward
Requires={unit}.socket
After={unit}.socket

[Service]
User=runner
Group=runner
ExecStart={PROXY} --connections-max=16 --exit-idle-time=30s {source}
NoNewPrivileges=yes
ProtectSystem=strict
InaccessiblePaths=/home /root
PrivateTmp=yes
RestrictAddressFamilies=AF_UNIX
CapabilityBoundingSet=
UMask=0077
"""
    return unit, target, socket.encode(), service.encode()


def descriptor(raw, device):
    doc = json.loads(raw)
    need(
        set(doc)
        == {"schema", "endpoint_id", "service", "profile_sha256", "tools", "transport"}
        and doc["schema"] == "quietmesh.native-registration.v1"
        and doc["endpoint_id"] == device
        and doc["transport"] == "owner_forwarded_unix"
        and doc["service"] == "identity_fingerprint_readonly"
        and doc["tools"] == ["machine_ids"]
        and isinstance(doc["profile_sha256"], str)
        and SHA.fullmatch(doc["profile_sha256"]),
        "descriptor scope",
    )
    return doc


def traverse(path, allow):
    argv = (
        "/usr/sbin/runuser",
        "-u",
        "quietmesh-mcp",
        "--",
        "/usr/bin/test",
        "-x",
        str(path),
    )
    if subprocess.run(argv, check=False).returncode == 0:
        return
    # Only this exact private service parent; never alter a credential directory.
    need(path == ROOT and allow, "gateway traverse denied; explicit exact ACL needed")
    info = path.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and stat.S_IMODE(info.st_mode) == 0o700,
        "parent ACL baseline",
    )
    acl = command("/usr/bin/getfacl", "-cp", str(path))
    need(
        set(acl.splitlines()) == {"user::rwx", "group::---", "other::---"},
        "existing ACL needs review",
    )
    command("/usr/bin/setfacl", "-m", "u:quietmesh-mcp:--x,m::--x", str(path))
    need(subprocess.run(argv, check=False).returncode == 0, "gateway traverse failed")


def install(device, pin, allow):
    need(
        os.geteuid() == 0 and os.uname().nodename == CONTROLLER, "controller root only"
    )
    need(NAME.fullmatch(device) and SHA.fullmatch(pin), "invalid identity")
    need(
        command("/usr/bin/findmnt", "-kn", "-M", str(STATE), "-t", "ext4", "-o", "UUID")
        == MOUNT_UUID,
        "state mount",
    )
    need(Path(PROXY).is_file(), "systemd proxy missing")
    runner = pwd.getpwnam("runner")
    gateway = pwd.getpwnam("quietmesh-mcp")
    gid = grp.getgrnam("quietmesh-mcp").gr_gid
    need(gateway.pw_uid != runner.pw_uid and gateway.pw_uid != 0, "identity separation")
    raw = private_file(CUSTODY / f"{device}-{pin}.json", runner.pw_uid, pin)
    doc = descriptor(raw, device)
    parent = Path(f"/run/user/{runner.pw_uid}/qm-reg.{pin[:24]}")
    source = parent / "quietmesh-native.sock"
    canonical(source)
    info = parent.lstat()
    sock = source.lstat()
    need(
        info.st_uid == runner.pw_uid
        and stat.S_IMODE(info.st_mode) == 0o700
        and stat.S_ISSOCK(sock.st_mode)
        and sock.st_uid == runner.pw_uid
        and stat.S_IMODE(sock.st_mode) == 0o600,
        "private upstream socket",
    )
    need(
        private_file(parent / "registration.json", runner.pw_uid, pin) == raw,
        "upstream registration mismatch",
    )
    for path in (STATE, STATE / "services", ROOT):
        canonical(path)
        traverse(path, allow)
    operator = ROOT / "operator"
    directory(operator, gateway.pw_uid, gid, 0o700)
    registered = operator / f"{device}-{pin}.json"
    unit, target, socket, service = unit_text(device, source)
    registry = operator / "registry.json"
    row = {"registration": str(registered), "sha256": pin, "socket": str(target)}
    content = (
        json.dumps(
            {"schema": "quietmesh.operator-registry.v1", "routes": [row]},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    # Exact idempotent single-route contract; never replace an existing different registry.
    existing_or_new(registered, raw, gateway.pw_uid, gid, 0o400)
    existing_or_new(registry, content, gateway.pw_uid, gid, 0o400)
    directory(RUN, 0, 0, 0o755)
    directory(target.parent, gateway.pw_uid, gid, 0o700)
    tmp = f"d {RUN} 0755 root root -\nd {target.parent} 0700 quietmesh-mcp quietmesh-mcp -\n".encode()
    existing_or_new(TMPFILES / f"{unit}.conf", tmp, 0, 0, 0o644)
    existing_or_new(UNIT / f"{unit}.socket", socket, 0, 0, 0o644)
    existing_or_new(UNIT / f"{unit}.service", service, 0, 0, 0o644)
    command(
        "/usr/bin/systemd-analyze",
        "verify",
        str(UNIT / f"{unit}.socket"),
        str(UNIT / f"{unit}.service"),
    )
    command("/usr/bin/systemctl", "daemon-reload")
    command("/usr/bin/systemctl", "enable", "--now", unit + ".socket")
    need(
        command("/usr/bin/systemctl", "is-active", unit + ".socket") == "active",
        "listener inactive",
    )
    return {
        "ok": True,
        "device": device,
        "profile_sha256": doc["profile_sha256"],
        "registry_sha256": hashlib.sha256(content).hexdigest(),
        "registry": str(registry),
        "socket": str(target),
        "unit": unit + ".socket",
        "gateway_restarted": False,
        "protocol_accepted": False,
        "external_connector_verified": False,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--device", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--allow-private-parent-traverse", action="store_true")
    p.add_argument("--apply", action="store_true", required=True)
    a = p.parse_args()
    try:
        print(
            json.dumps(
                install(a.device, a.sha256, a.allow_private_parent_traverse),
                sort_keys=True,
            )
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        if reason not in {
            "controller root only",
            "invalid identity",
            "state mount",
            "systemd proxy missing",
            "identity separation",
            "private source file",
            "source pin",
            "descriptor scope",
            "private upstream socket",
            "upstream registration mismatch",
            "redirected path",
            "gateway traverse denied; explicit exact ACL needed",
            "parent ACL baseline",
            "existing ACL needs review",
            "gateway traverse failed",
            "directory custody",
            "existing file differs",
            "listener inactive",
            "FileNotFoundError",
            "PermissionError",
            "CalledProcessError",
            "TimeoutExpired",
        }:
            reason = "route_install_unavailable"
        print(
            json.dumps(
                {
                    "ok": False,
                    "reason": reason,
                    "gateway_restarted": False,
                    "external_connector_verified": False,
                }
            )
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
