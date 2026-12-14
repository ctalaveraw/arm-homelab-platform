"""Wait for all explicit IPv4 publications of one controller service."""

import ipaddress
import json
import subprocess
import sys
import time


def read_json(argv):
    # Rendered Compose data can contain secrets. Never echo stdout or stderr.
    result = subprocess.run(argv, capture_output=True, timeout=10, check=True)
    return json.loads(result.stdout)


def targets(config, service):
    ports = config["services"][service]["ports"]
    if not ports:
        raise ValueError
    addresses = {ipaddress.IPv4Address(port["host_ip"]) for port in ports}
    if any(ip.is_unspecified or ip.is_multicast for ip in addresses):
        raise ValueError
    return {str(ip) for ip in addresses}


def local_addresses():
    links = read_json(["/usr/sbin/ip", "-j", "-4", "address", "show", "up"])
    return {addr["local"] for link in links for addr in link["addr_info"]}


def wait_for(required, timeout=180):
    deadline = time.monotonic() + timeout
    while not required.issubset(local_addresses()):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("Bind readiness failed: address still missing at timeout")
        time.sleep(min(2, remaining))


def main(service, env_file):
    try:
        config = read_json([
            "/usr/bin/docker-compose", "--env-file", env_file,
            "-f", "compose.yml", "config", "--format", "json",
        ])
        required = targets(config, service)
        del config
        print("Checking configured IPv4 bind addresses", flush=True)
        wait_for(required)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        raise SystemExit("Bind readiness failed: check Compose ports and iproute2") from None
    print("Configured IPv4 bind addresses ready")


if __name__ == "__main__":
    main(*sys.argv[1:])
