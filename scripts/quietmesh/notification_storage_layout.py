"""Bounded local block ancestry review; no scans, mount changes or payload reads."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

DEVICE = re.compile(r"[0-9]{1,10}:[0-9]{1,10}")
SINGLE_BLOCK_FS = {"ext4", "xfs"}
CONTROLLER = "home-phy-srv-deb-gitops-controller-01"
MAX_NODES = 64


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def controller():
    require(os.uname().nodename.split(".")[0] == CONTROLLER, "wrong_controller")


def binding(path, exact=False):
    require(path.is_absolute() and path.resolve(strict=True) == path, "noncanonical_path")
    fields = json.loads(subprocess.run(
        ["/usr/bin/findmnt", "--json", "--list", "--first-only", "--target", str(path),
         "--output", "TARGET,FSTYPE,UUID,MAJ:MIN"], check=True, capture_output=True, text=True,
        timeout=5).stdout)["filesystems"]
    require(len(fields) == 1, "ambiguous_mount")
    result = fields[0]
    require(isinstance(result["target"], str) and (not exact or result["target"] == str(path)), "wrong_mount")
    require(result["fstype"] in SINGLE_BLOCK_FS and isinstance(result["uuid"], str)
            and re.fullmatch(r"[A-Za-z0-9-]{4,64}", result["uuid"]), "unsupported_mount")
    dev = path.stat().st_dev
    require(result["maj:min"] == f"{os.major(dev)}:{os.minor(dev)}", "mount_device_changed")
    return result


def read_small(path, limit=512):
    with path.open("r", encoding="ascii") as handle:
        value = handle.read(limit + 1).strip()
    require(0 < len(value) <= limit, "invalid_sysfs_attribute")
    return value


def block_tokens(device, sysroot=Path("/sys")):
    """Follow partitions and every stacked slave; reject unknown virtual leaves/cycles."""
    sysroot = sysroot.resolve(strict=True)
    seen = set()
    active = set()
    cached = {}

    def canonical(path):
        node = path.resolve(strict=True)
        require(sysroot in node.parents, "sysfs_escape")
        return node

    def visit(node):
        node = canonical(node)
        require(node not in active, "block_cycle")
        if node in cached:
            return cached[node]
        seen.add(node)
        require(len(seen) <= MAX_NODES, "block_graph_limit")
        active.add(node)
        identity = read_small(node / "dev")
        require(DEVICE.fullmatch(identity), "invalid_block_identity")
        if (node / "partition").exists():
            require((node.parent / "dev").is_file(), "unknown_partition_parent")
            result = visit(node.parent)
        else:
            slaves = sorted((node / "slaves").iterdir())
            require(len(slaves) <= MAX_NODES, "block_graph_limit")
            if slaves:
                result = set()
                for slave in slaves:
                    result |= visit(slave)
            else:
                # Loop, zram and unbacked virtual devices do not prove independence.
                physical = canonical(node / "device")
                require((sysroot / "devices") in physical.parents, "unresolved_block_leaf")
                result = {("block", identity), ("device", str(physical))}
                for candidate in (node / "wwid", physical / "wwid"):
                    if candidate.is_file():
                        value = read_small(candidate).lower()
                        result.add(("wwid", hashlib.sha256(value.encode("ascii")).hexdigest()))
        active.remove(node)
        cached[node] = result
        return result

    require(DEVICE.fullmatch(device), "invalid_block_identity")
    origin = canonical(sysroot / "dev/block" / device)
    require(read_small(origin / "dev") == device, "block_identity_changed")
    return visit(origin)


def review_target(mount, uuid, protected_paths, sysroot=Path("/sys")):
    controller()
    target = binding(mount, exact=True)
    require(target["uuid"] == uuid, "target_uuid_changed")
    target_tokens = block_tokens(target["maj:min"], sysroot)
    for path in protected_paths:
        source = binding(path)
        require(source["uuid"] != uuid, "shared_filesystem")
        require(target_tokens.isdisjoint(block_tokens(source["maj:min"], sysroot)), "shared_block_ancestry")
    # Topology is observed, not an attestation of separate physical enclosures.
    return {"state": "disjoint_visible_block_ancestry", "protected_paths_checked": len(protected_paths),
            "physical_failure_domain_proven": False}


def classify_paths(paths):
    """Only inspect declared path metadata, not directories, files or credentials."""
    controller()
    rows = []
    for role, path in paths:
        row = {"role": role, "path": str(path), "migration_authorized": False}
        try:
            info = binding(path)
            tokens = block_tokens(info["maj:min"])
            row.update(state="bound_pinned", mount=info["target"], filesystem=info["fstype"],
                       uuid=info["uuid"], observed_block_leaves=sum(kind == "block" for kind, _ in tokens))
        except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
            row.update(state="hold_unresolved")
        rows.append(row)
    return {"state": "review_only", "paths": rows, "source_writes": False, "migration_authorized": False}
