#!/usr/bin/env bash
# Stage a reviewed Git commit, or explicitly request a foreground rollout.
set -euo pipefail
umask 077

die() { echo "FAIL: $*" >&2; exit 1; }

rollout=no
gateway_only=no
audit=yes
if [[ ${1:-} == --rollout || ${1:-} == --gateway-only ]]; then
    rollout=yes
    if [[ $1 == --gateway-only ]]; then
        gateway_only=yes
        audit=no
    fi
    shift
    [[ $# == 1 || $# == 2 ]] || die "Usage: stage-release.sh --rollout|--gateway-only MCP_REPO [REVIEWED_SHA]"
    [[ -t 0 && -t 1 ]] || die "Run rollout from a foreground terminal"
else
    [[ $# == 2 ]] || die "Usage: stage-release.sh MCP_REPO FULL_COMMIT_SHA"
fi
repo=$1
revision=${2:-}

if [[ $rollout == yes ]]; then
    # Fetch only from the repository's existing authorized GitHub remote.
    remote=github
    if ! git -C "$repo" remote get-url "$remote" >/dev/null 2>&1; then
        remote=origin
    fi
    url=$(git -C "$repo" remote get-url "$remote")
    # SSH aliases are normal for separate GitHub deploy keys. Validate the
    # exact repository path and the effective OpenSSH hostname, not the alias.
    case "$url" in
        https://github.com/ctalaveraw/mcp-control-plane-infra|https://github.com/ctalaveraw/mcp-control-plane-infra.git) ;;
        *)
            if [[ $url =~ ^git@([A-Za-z0-9][A-Za-z0-9.-]*):ctalaveraw/mcp-control-plane-infra(\.git)?$ ]]; then
                alias_host=${BASH_REMATCH[1]}
            elif [[ $url =~ ^ssh://git@([A-Za-z0-9][A-Za-z0-9.-]*)(:(22|443))?/ctalaveraw/mcp-control-plane-infra(\.git)?$ ]]; then
                alias_host=${BASH_REMATCH[1]}
            else
                die "Expected canonical MCP GitHub repository URL (remote: $remote)"
            fi
            resolved=$(ssh -G -l git "$alias_host" 2>/dev/null | awk '$1 == "hostname" {print $2}')
            case "$resolved" in
                github.com|ssh.github.com) ;;
                *) die "MCP Git SSH alias does not resolve to GitHub (remote: $remote)" ;;
            esac
            ;;
    esac
    git -C "$repo" fetch --no-tags "$remote" refs/heads/main
    tip=$(git -C "$repo" rev-parse --verify 'FETCH_HEAD^{commit}')
    revision=${revision:-$tip}
fi
[[ $revision =~ ^[a-f0-9]{40}$ ]] || die "Expected a full commit SHA"
[[ "$(git -C "$repo" rev-parse --verify "$revision^{commit}")" == "$revision" ]] ||
    die "Commit is not available in the local MCP repository"

if [[ $rollout == yes ]]; then
    git -C "$repo" merge-base --is-ancestor "$revision" "$tip" ||
        die "Requested commit is not on fetched main"
    # Site defaults; the root build still verifies the exact pinned uv version.
    uv=${QUIETMESH_UV_PATH:-/var/lib/quietmesh-build/release-e3eab7c.s38g8VLZ/uv-aarch64-unknown-linux-musl/uv}
    evidence=${QUIETMESH_EVIDENCE_FILENAME:-pve01-install-media-20261220.json}
    [[ $uv =~ ^(/var/lib/quietmesh-build/[A-Za-z0-9._/-]+|/usr/local/bin/uv)$ ]] ||
        die "Invalid builder uv path"
    [[ $evidence =~ ^[A-Za-z0-9._-]+\.json$ ]] || die "Invalid evidence filename"
fi

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
suffix=${work##*.}
[[ $suffix =~ ^[A-Za-z0-9]+$ ]] || die "Unexpected staging suffix"
file="quietmesh-$revision-$suffix.tar.gz"
archive="/home/runner/$file"
git -C "$repo" archive --format=tar.gz --output="$work/$file" "$revision"
read -r digest _ < <(sha256sum "$work/$file")
[[ $digest =~ ^[a-f0-9]{64}$ ]] || die "Invalid computed digest"
[[ $(stat -c %s "$work/$file") -le 16777216 ]] || die "Archive exceeds compressed limit"

echo "=== TRANSFER VERIFIED SOURCE ==="
echo "Revision: $revision"
echo "SHA256:   $digest"
local_controller=no
if [[ $(hostname -s) == home-phy-srv-deb-gitops-controller-01 && $(id -un) == runner ]]; then
    local_controller=yes
    (set -o noclobber; cat "$work/$file" > "$archive")
else
    scp -o StrictHostKeyChecking=yes "$work/$file" "runner@10.0.0.50:$archive"
fi
printf '\nRELEASE_SHA=%s\nARCHIVE=%s\nARCHIVE_SHA256=%s\n' "$revision" "$archive" "$digest"

if [[ $rollout == yes ]]; then
    # All interpolated arguments have already passed strict validation.
    # Keep passwords and sudo prompts attached to a foreground terminal.
    cmd="cd /srv/platform && test \"\$(git branch --show-current)\" = main && test -z \"\$(git status --porcelain)\" && git pull --ff-only github main && QUIETMESH_GATEWAY_ONLY=$gateway_only QUIETMESH_PROVISION_PBS_AUDIT=$audit bash scripts/quietmesh/rollout-storage.sh '$revision' '$archive' '$digest' '$uv' '$evidence'"
    if [[ $local_controller == yes ]]; then
        bash -c "$cmd"
    else
        # The validated command is intentionally assembled on the operator host.
        # shellcheck disable=SC2029
        ssh -t -o StrictHostKeyChecking=yes runner@10.0.0.50 "$cmd"
    fi
fi
