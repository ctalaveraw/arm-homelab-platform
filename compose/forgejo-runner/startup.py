#!/usr/bin/env python3
"""Check the Forgejo listener and catch early exits after detached startup."""

import http.client
import ipaddress
import subprocess
import sys
import time


def inspect(container, template):
    return subprocess.check_output(
        ["/usr/bin/docker", "inspect", "--format", template, container],
        text=True,
        timeout=5,
    ).strip()


def listener_status():
    address = ipaddress.IPv4Address(inspect(
        "forgejo-server-1",
        '{{(index .NetworkSettings.Networks "forgejo_default").IPAddress}}',
    ))
    connection = http.client.HTTPConnection(str(address), 3000, timeout=3)
    try:
        connection.request("GET", "/api/v1/version")
        return connection.getresponse().status
    finally:
        connection.close()


def wait_for_listener():
    deadline = time.monotonic() + 120
    last = "no response"
    while time.monotonic() < deadline:
        try:
            status = listener_status()
            # Private instances can deny anonymous access before runner auth.
            if status in (200, 401, 403):
                print(f"Forgejo HTTP listener responded with {status}")
                return
            last = f"HTTP {status}"
        except (OSError, http.client.HTTPException, ValueError, subprocess.SubprocessError) as exc:
            last = type(exc).__name__
        time.sleep(2)
    sys.exit(f"Forgejo listener timeout ({last})")


def verify_runner():
    for sample in range(11):
        if sample:
            time.sleep(1)
        state = inspect("forgejo-runner-runner-1", "{{.State.Status}}")
        if state != "running":
            sys.exit(f"Runner startup failed: {state}")
    print("Runner stayed running through startup checks")


if __name__ == "__main__":
    if sys.argv[1:] == ["wait"]:
        wait_for_listener()
    elif sys.argv[1:] == ["verify"]:
        verify_runner()
    else:
        sys.exit("Expected wait or verify")
