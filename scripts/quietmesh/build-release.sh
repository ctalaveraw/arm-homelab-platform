#!/usr/bin/env bash
# Build only. Does not start, stop, enable or restart services.
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

BASE=/srv/apps/quietmesh-mcp
BUILD_HOME=/var/lib/quietmesh-build

die() { echo "FAIL: $*" >&2; exit 1; }

[[ $# == 4 ]] || die "Usage: build-release.sh SHA ARCHIVE SHA256 UV_PATH"
[[ $(id -u) == 0 ]] || die "Run as root via Ansible or sudo"
revision=$1
archive=$2
digest=$3
uv=$4
[[ $revision =~ ^[a-f0-9]{40}$ && $digest =~ ^[a-f0-9]{64}$ ]] || die "Invalid SHA or digest"
[[ $archive =~ ^/home/runner/quietmesh-[a-f0-9]{40}-[A-Za-z0-9]+\.tar\.gz$ ]] ||
    die "Unexpected staged archive path"
[[ $archive == "/home/runner/quietmesh-$revision-"* ]] || die "Archive name does not match revision"
[[ $uv == "$BUILD_HOME/"* || $uv == /usr/local/bin/uv ]] || die "Unexpected uv path"
[[ $(hostname -s) == home-phy-srv-deb-gitops-controller-01 && $(uname -m) == aarch64 ]] ||
    die "Expected ARM64 GitOps controller"
stat /srv/storage/state >/dev/null
[[ $(findmnt -kn -M /srv/storage/state -t ext4 -o LABEL) == storage_sdcard ]] ||
    die "Expected SD-backed state"
[[ $(stat -c '%U:%G %a' "$BASE") == "root:root 755" &&
   $(realpath -e "$BASE/releases") == "$BASE/releases" &&
   $(stat -c '%U:%G %a' "$BASE/releases") == "root:root 755" ]] ||
    die "Unexpected release parent"
id quietmesh-build >/dev/null
id quietmesh-mcp >/dev/null

release="$BASE/releases/$revision"
receipt="$release/.quietmesh-build-receipt"
expected=$(printf '%s\n%s' "$revision" "$digest")

# No network, native host access, credentials, or service activation.
# Older sealed releases without any P2 artifacts are still supported.
portable_check() {
    local item count=0
    local files=(gateway/portable.py gateway/portable_linux.py gateway/portable_entry.py config/portable-contract.schema.json)
    for item in "${files[@]}"; do
        if [[ -e "$release/$item" || -L "$release/$item" ]]; then
            [[ -f "$release/$item" && ! -L "$release/$item" ]] || die "Invalid portable artifact: $item"
            count=$((count + 1))
        fi
    done
    if [[ $count == 0 ]]; then
        echo "PASS pre-P2 release: portable runtime absent"
        return
    fi
    [[ $count == "${#files[@]}" ]] || die "Incomplete portable runtime"
    # The inner Bash expands its own positional parameter after privilege drop.
    # shellcheck disable=SC2016
    timeout --kill-after=5s 30s runuser -u quietmesh-mcp -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
        /bin/bash -c 'set -euo pipefail; cd "$1"; ulimit -v 262144; exec .venv/bin/python -B -m gateway.portable_entry smoke' _ "$release"
}


# Serialized by the root-owned release parent; no dependency on the live tunnel.
exec 9>"$BASE/.build.lock"
flock -n 9 || die "Another QuietMesh build is running"

if [[ -e $release || -L $release ]]; then
    [[ $(realpath -e "$release") == "$release" &&
       $(stat -c '%U:%G %a' "$release") == "root:quietmesh-mcp 750" &&
       -f $receipt && ! -L $receipt &&
       $(stat -c '%U:%G %a %h' "$receipt") == "root:quietmesh-mcp 640 1" &&
       $(cat "$receipt") == "$expected" ]] || die "Existing release does not match sealed receipt"
    runuser -u quietmesh-mcp -- "$release/.venv/bin/python" -I -c 'import mcp, httpx'
    portable_check
    echo "PASS already sealed: $revision"
    exit 0
fi

[[ -f $archive && ! -L $archive ]] || die "Staged regular archive missing"
[[ $(realpath -e "$archive") == "$archive" ]] || die "Redirected archive"
[[ $(stat -c %s "$archive") -le 16777216 ]] || die "Archive exceeds compressed limit"
uv_version=$(runuser -u quietmesh-build -- "$uv" --version)
[[ $uv_version == "uv 0.13.9" || $uv_version == "uv 0.13.9 "* ]] || die "Expected installed uv 0.13.9"

work=$(mktemp -d "$BASE/.build-$revision.XXXXXXXX")
chown root:quietmesh-build "$work"
chmod 0750 "$work"
created=no
completed=no
cleanup() {
    local code=$?
    if [[ $completed == yes ]]; then
        rm -rf -- "$work"
    else
        if [[ $created == yes && -d $release && ! -L $release ]]; then
            mv -T -- "$release" "$work/failed-release" || true
        fi
        echo "HOLD: incomplete build retained at $work (exit $code)" >&2
    fi
}
trap cleanup EXIT

# Read with runner's permissions, never resolve an operator staging path as root.
timeout 30 runuser -u runner -- head -c 16777217 -- "$archive" > "$work/source.tar.gz"
[[ $(stat -c %s "$work/source.tar.gz") -le 16777216 ]] || die "Archive exceeds compressed limit"
printf '%s  %s\n' "$digest" "$work/source.tar.gz" | sha256sum -c -
chown root:quietmesh-build "$work/source.tar.gz"
chmod 0440 "$work/source.tar.gz"
install -m 0440 -o root -g quietmesh-build "$(dirname "$0")/extract-release.py" "$work/extract-release.py"
install -d -m 0700 -o quietmesh-build -g quietmesh-build "$work/cache"
install -d -m 0700 -o quietmesh-build -g quietmesh-build "$release"
created=yes

echo "=== UNPRIVILEGED LOCKED ARM64 BUILD ==="
runuser -u quietmesh-build -- env -i \
    PATH=/usr/bin:/bin HOME="$BUILD_HOME" LANG=C.UTF-8 \
    UV_CACHE_DIR="$work/cache" UV_LINK_MODE=copy UV_NO_PROGRESS=1 \
    /bin/bash -s -- "$work" "$release" "$revision" "$uv" <<'BUILD'
set -euo pipefail
work=$1
release=$2
revision=$3
uv=$4
cd "$release"
/usr/bin/python3 -I "$work/extract-release.py" "$work/source.tar.gz" "$release" "$revision"
"$uv" sync --locked --extra legacy --python /usr/bin/python3 --link-mode copy
make check
"$uv" sync --locked --no-dev --python /usr/bin/python3 --link-mode copy
.venv/bin/python -B -c 'import gateway.unified, gateway.observations'
BUILD

echo "=== SEAL RELEASE ==="
linked=$(find -P "$release" -type f -links +1 -print -quit) || die "Link inspection failed"
[[ -z $linked ]] || die "Multiply-linked regular file; refusing to seal"
special=$(find -P "$release" ! -type d ! -type f ! -type l -print -quit) || die "Type inspection failed"
[[ -z $special ]] || die "Special file; refusing to seal"
chown -hR -P root:quietmesh-mcp "$release"
find -P "$release" -type d -exec chmod 0750 {} +
find -P "$release" -type f -exec chmod u=rwX,g=rX,o= {} +
runuser -u quietmesh-mcp -- /bin/bash -s -- "$release" <<'VERIFY'
set -euo pipefail
cd "$1"
test ! -w "$PWD"
test -x scripts/quietmesh-unified
test ! -w gateway/observations.py
.venv/bin/python -B -c 'import gateway.unified, gateway.observations'
VERIFY
portable_check
# Receipt is created only after runtime verification.
[[ ! -e $receipt && ! -L $receipt ]] || die "Unexpected build receipt path"
printf '%s\n' "$expected" > "$receipt"
chown root:quietmesh-mcp "$receipt"
chmod 0640 "$receipt"
completed=yes
echo "PASS sealed release: $revision"
