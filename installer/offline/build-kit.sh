#!/usr/bin/env bash
# Build a palantirtmk offline installation kit on the build computer.
#
# The result is a directory for a USB stick. It installs the system without
# internet on Debian 12, Debian 13 or Ubuntu 24.04 (64-bit):
#
#   ptmk-kit-<version>/
#     install.sh                  what the installer person starts
#     GUIDE-RU.txt                the guide for this person
#     kit.env                     versions of everything in the kit
#     image.tar                   the system image (docker image save)
#     docker/<system>/            Docker packages for each target system
#     compose/ config/ scripts/   compose file, starting settings, scripts
#     client/                     Windows client installer (with --client-exe)
#     SHA256SUMS                  checksums of all of the above
#
# Usage:
#   build-kit.sh --image palantirtmk:0.1.0 --version 0.1.0 --output DIR \
#     --docker-version 29.10.2 --containerd-version 2.4.3 \
#     --compose-version 5.8.1 [--systems "debian-13 ubuntu-24.04"] \
#     [--client-exe installer/client/dist/PalantirmkClient-Setup-0.1.0.exe] \
#     [--downloads DIR]
#
# --downloads keeps the licence source code and the Docker packages in DIR. A
# later build checks these files and uses them again, without internet.
#
# All versions are required on purpose: the kit pins every component.

set -euo pipefail
IFS=$'\n\t'
umask 022

log() { printf 'build-kit: %s\n' "$*"; }
die() { printf 'build-kit: ERROR: %s\n' "$*" >&2; exit 1; }

IMAGE="" KIT_VERSION="" OUTPUT="" CLIENT_EXE="" DOWNLOADS=""
DOCKER_VERSION="" CONTAINERD_VERSION="" COMPOSE_VERSION=""
SYSTEMS="debian-12 debian-13 ubuntu-24.04"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --image) IMAGE="${2:?}"; shift 2 ;;
    --version) KIT_VERSION="${2:?}"; shift 2 ;;
    --output) OUTPUT="${2:?}"; shift 2 ;;
    --docker-version) DOCKER_VERSION="${2:?}"; shift 2 ;;
    --containerd-version) CONTAINERD_VERSION="${2:?}"; shift 2 ;;
    --compose-version) COMPOSE_VERSION="${2:?}"; shift 2 ;;
    --systems) SYSTEMS="${2:?}"; shift 2 ;;
    --client-exe) CLIENT_EXE="${2:?}"; shift 2 ;;
    --downloads) DOWNLOADS="${2:?}"; shift 2 ;;
    -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

for pair in "image:$IMAGE" "version:$KIT_VERSION" "output:$OUTPUT" "docker-version:$DOCKER_VERSION" \
  "containerd-version:$CONTAINERD_VERSION" "compose-version:$COMPOSE_VERSION"; do
  [ -n "${pair#*:}" ] || die "--${pair%%:*} is required, see --help"
done
[[ "$KIT_VERSION" =~ ^[A-Za-z0-9._-]+$ ]] || die "the version may contain only letters, digits, dot, dash and underscore"
[[ "$IMAGE" =~ ^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+$ ]] || die "give the image as name:tag"
case "$IMAGE" in *:latest) die "refusing to ship tag 'latest', pin an exact version" ;; esac
CLIENT_NAME=""
if [ -n "$CLIENT_EXE" ]; then
  [ -f "$CLIENT_EXE" ] || die "client installer not found: $CLIENT_EXE"
  CLIENT_EXE="$(cd "$(dirname "$CLIENT_EXE")" && pwd)/$(basename "$CLIENT_EXE")"
  CLIENT_NAME="$(basename "$CLIENT_EXE")"
fi

# Git Bash on Windows must not rewrite container paths
export MSYS_NO_PATHCONV=1
command -v docker >/dev/null 2>&1 || die "docker is required on the build computer"
docker image inspect "$IMAGE" >/dev/null 2>&1 || die "image $IMAGE not found in local docker"
[ "$(docker image inspect -f '{{.Architecture}}' "$IMAGE")" = amd64 ] || die "image $IMAGE is not for amd64"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$HERE/.." && pwd)"

KIT_DIR="$OUTPUT/ptmk-kit-$KIT_VERSION"
[ ! -e "$KIT_DIR" ] || die "$KIT_DIR already exists, delete it or choose another version"
mkdir -p "$OUTPUT"
OUTPUT="$(cd "$OUTPUT" && pwd)"
KIT_DIR="$OUTPUT/ptmk-kit-$KIT_VERSION"
WORK="$KIT_DIR.building"
rm -rf "$WORK"
# a refused or interrupted build leaves nothing that looks like a kit; a finished
# kit has its final name by then
trap 'rm -rf "$WORK" "$OUTPUT/$KIT_VERSION.sums" || true' EXIT
if [ -n "$DOWNLOADS" ]; then
  mkdir -p "$DOWNLOADS/source" "$DOWNLOADS/docker"
  DOWNLOADS="$(cd "$DOWNLOADS" && pwd)"
  case "$DOWNLOADS/" in "$WORK/"*|"$KIT_DIR/"*) die "--downloads must not be inside the kit" ;; esac
fi
mkdir -p "$WORK/docker" "$WORK/compose" "$WORK/config" "$WORK/scripts" "$WORK/client"

log "copying scripts and settings"
cp "$HERE/kit-install.sh" "$WORK/install.sh"
cp "$HERE/install.sh" "$HERE/ptmk" "$HERE/guard-and-start.sh" "$HERE/settings.py" "$HERE/check.sh" "$HERE/site_check.py" "$WORK/scripts/"
cp "$SRC/compose/docker-compose.yml" "$WORK/compose/"
cp "$SRC/compose/config/config.yml" "$WORK/config/"
cp "$SRC/docs/installer-guide-ru.md" "$WORK/GUIDE-RU.txt"
if [ -n "$CLIENT_EXE" ]; then
  log "copying Windows client installer"
  cp "$CLIENT_EXE" "$WORK/client/"
fi
if grep -rlI $'\r' "$WORK"; then
  die "the files above have Windows line endings and would not run on Linux; check out the repository again (.gitattributes)"
fi
chmod +x "$WORK/install.sh" "$WORK"/scripts/*

log "checking the licence texts and the source list of the image"
# a kit without licences must never be built; this comes first, before gigabytes
# are saved (docs/product/license-kit.md)
command -v python3 >/dev/null 2>&1 || die "python3 is required on the build computer for the licence source code"
command -v git >/dev/null 2>&1 || die "git is required on the build computer for the licence source code"
rc=0
docker run --rm --network none --entrypoint python3 "$IMAGE" /opt/frigate/licenses/collect.py check || rc=$?
case "$rc" in
  0) ;;
  3) die "no kit: the image lacks the licence texts or the source code listed above. The program may not be handed over without them, see docs/product/license-kit.md" ;;
  *) die "no kit: the licences in the image could not be checked. Is /opt/frigate/licenses/collect.py in the image? Build the image from the current sources" ;;
esac

log "saving image $IMAGE"
# the shell opens the file, so the path needs no conversion on Windows
docker image save "$IMAGE" > "$WORK/image.tar"

log "measuring the unpacked image"
unpacked=0
layers=$(tar -xOf "$WORK/image.tar" manifest.json | sed 's/.*"Layers":\[\([^]]*\)\].*/\1/' | tr -d '"' | tr ',' '\n')
[ -n "$layers" ] || die "no layers found in the saved image"
while read -r layer; do
  magic=$(tar -xOf "$WORK/image.tar" "$layer" 2>/dev/null | head -c 4 | od -An -tx1 | tr -d ' \n' || true)
  if [ "$magic" = 28b52ffd ]; then die "layer $layer is packed with zstd, save the image with gzip layers"; fi
  size=$(tar -xOf "$WORK/image.tar" "$layer" | gzip -dcf | wc -c)
  unpacked=$((unpacked + size))
done <<<"$layers"
image_mb=$(( $(wc -c < "$WORK/image.tar") / 1048576 + unpacked / 1048576 + 1 ))

log "collecting the licence texts and the source code"
docker run --rm --network none --entrypoint python3 "$IMAGE" /opt/frigate/licenses/collect.py export \
  | tar -x -C "$WORK" \
  || die "the licence texts did not export from the image: is there room on the work disk?"
# the collector and its list come out of the image, so that the source belongs
# to exactly these programs, also when the checkout has moved on
native() { # Windows python does not understand POSIX paths
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi
}
collect_py=$(native "$WORK/licenses/collect.py")
source_dir=$(native "$WORK/licenses/source")
# upgraded packages leave their old files in the lower layers
python3 "$collect_py" layers "$(native "$WORK/image.tar")" \
  || die "no kit: the Debian packages in the layers of the image could not be listed"
fetch_sources() {
  [ -n "$DOWNLOADS" ] || { python3 "$collect_py" sources "$source_dir"; return; }
  local kept
  kept=$(native "$DOWNLOADS/source")
  # only what the list names goes into the kit, the folder may hold older files
  python3 "$collect_py" sources "$kept" && python3 "$collect_py" sources "$source_dir" --from "$kept"
}
fetch_sources \
  || die "no kit: the source code listed above as missing could not be fetched. The licences promise it to the customer. Check the network and the work disk of the build computer, then build again; if an address is gone, see docs/product/license-kit.md"

fetch_docker() { # fetch_docker <system> <tar file>
  docker run --rm -i --memory 1g --memory-swap 1g -e DOCKER_VERSION="$DOCKER_VERSION" -e CONTAINERD_VERSION="$CONTAINERD_VERSION" \
    -e COMPOSE_VERSION="$COMPOSE_VERSION" "${1/-/:}" bash -s \
    < "$HERE/fetch-docker-debs.sh" > "$2" 2> "$WORK/debs.log" \
    || { tail -n 20 "$WORK/debs.log" >&2; die "no Docker packages for $1"; }
}

IFS=' '
for system in $SYSTEMS; do
  case "$system" in debian-12|debian-13|ubuntu-24.04) ;; *) die "unknown system $system" ;; esac
  mkdir "$WORK/docker/$system"
  debs="$WORK/debs.tar"
  if [ -n "$DOWNLOADS" ]; then
    debs="$DOWNLOADS/docker/$system-docker-$DOCKER_VERSION-containerd-$CONTAINERD_VERSION-compose-$COMPOSE_VERSION.tar"
  fi
  if [ -f "$debs.sha256" ] && [ "$(sha256sum < "$debs" | cut -d' ' -f1)" = "$(cat "$debs.sha256")" ]; then
    log "using the Docker packages for $system downloaded on $(date -r "$debs" +%Y-%m-%d); delete $debs to get newer ones"
  else
    log "downloading Docker packages for $system"
    rm -f "$debs.sha256"
    fetch_docker "$system" "$debs"
    sha256sum < "$debs" | cut -d' ' -f1 > "$debs.sha256"
  fi
  tar -xf "$debs" -C "$WORK/docker/$system"
  rm -f "$WORK"/debs.*
  [ -s "$WORK/docker/$system/Packages" ] || die "no Docker packages for $system"
done
IFS=$'\n\t'

cat > "$WORK/kit.env" <<EOF
KIT_VERSION=$KIT_VERSION
IMAGE=$IMAGE
IMAGE_MB=$image_mb
DOCKER_VERSION=$DOCKER_VERSION
CONTAINERD_VERSION=$CONTAINERD_VERSION
COMPOSE_VERSION=$COMPOSE_VERSION
CLIENT_INSTALLER=$CLIENT_NAME
SYSTEMS=${SYSTEMS// /,}
BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

(
  cd "$WORK"
  find . -type f ! -path ./SHA256SUMS -print0 | sort -z | xargs -0 sha256sum | sed 's/^\([0-9a-f]*\) [ *]/\1  /' > ../"$KIT_VERSION.sums"
  mv ../"$KIT_VERSION.sums" SHA256SUMS
)
mv "$WORK" "$KIT_DIR"

log "kit is ready: $KIT_DIR ($(du -sm "$KIT_DIR" | cut -f1) MB)"
if [ "$(wc -c < "$KIT_DIR/image.tar")" -ge 4294967295 ]; then
  log "image.tar is over 4 GB: a FAT32 stick cannot hold it, format the stick as exFAT"
fi
log "give this control code to the installer person separately from the stick (phone, message):"
log "  $(sha256sum < "$KIT_DIR/SHA256SUMS" | cut -c1-16)"
