"""Bound host network checks and report only fixed tunnel failure categories."""

import ipaddress
import json
import os
import subprocess
import sys
import time

REGIONS = ("region1.v2.argotunnel.com", "region2.v2.argotunnel.com")


def output(argv, timeout):
    result = subprocess.run(argv, capture_output=True, timeout=timeout, check=True)
    return result.stdout.decode(errors="replace")


def ready(deadline):
    def probe(argv):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return output(argv, min(5, remaining))

    for host in REGIONS:
        try:
            records = probe(["/usr/bin/getent", "ahostsv4", host])
            address = str(ipaddress.IPv4Address(records.split()[0]))
            routes = json.loads(probe(["/usr/sbin/ip", "-j", "-4", "route", "get", address]))
            route = routes[0]
            source = ipaddress.IPv4Address(route["prefsrc"])
            if route["dev"] != "lo" and not (source.is_loopback or source.is_unspecified):
                return True
        except (OSError, subprocess.SubprocessError, ValueError, IndexError, KeyError, TypeError):
            continue
    return False


def wait():
    deadline = time.monotonic() + 180
    print("Waiting for tunnel DNS and IPv4 route", flush=True)
    while time.monotonic() < deadline:
        if ready(deadline):
            print("Tunnel host DNS and IPv4 route ready")
            return
        time.sleep(max(0, min(2, deadline - time.monotonic())))
    raise SystemExit("Tunnel host DNS or IPv4 route unavailable at timeout")


def diagnose():
    if os.environ.get("SERVICE_RESULT") == "success":
        return
    try:
        logs = output([
            "/usr/local/sbin/zulip-compose", "logs", "--no-color",
            "--tail", "80", "cloudflared",
        ], 6).lower()
    except (OSError, subprocess.SubprocessError):
        print("Tunnel log summary unavailable")
        return
    patterns = {
        "dns": ("no such host", "failed to resolve", "dns lookup"),
        "route": ("network is unreachable", "no route to host"),
        "timeout": ("timeout", "timed out", "deadline exceeded"),
        "auth": ("unauthorized", "invalid tunnel secret", "invalid token"),
        "tls": ("x509:", "tls handshake"),
    }
    hits = [key for key, terms in patterns.items() if any(term in logs for term in terms)]
    print("Tunnel log hints:", ", ".join(hits) or "no recognized signature")


if __name__ == "__main__":
    if sys.argv[1:] == ["wait"]:
        wait()
    elif sys.argv[1:] == ["diagnose"]:
        diagnose()
    else:
        raise SystemExit("Expected wait or diagnose")
