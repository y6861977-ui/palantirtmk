#!/usr/bin/env bash
# Build a palantirtmk offline installation kit on the build computer.
#
# The kit is a directory that fits on a USB drive and installs the system on a
# fresh Debian or Ubuntu server without internet:
#
#   ptmk-kit-<version>/
#     kit.env                     versions of everything in the kit
#     image.tar                   the pinned system image (docker image save)
#     docker/docker-<v>.tgz       Docker Engine static binaries
#     docker/docker-compose-linux-x86_64
#     compose/docker-compose.yml  reference compose file
#     config/config.yml           starting configuration
#     scripts/install.sh          installer / updater / rollback / uninstall
#     scripts/ptmk                server-side command dispatcher
#     models/                     optional extra models for the customer
#     SHA256SUMS                  checksums of all of the above
#
# Usage:
#   build-kit.sh --image palantirtmk:0.1.0 --version 0.1.0 --output DIR \
#     --docker-version 29.10.2 --compose-version v5.8.1 [--models-dir DIR]
#
# --docker-version and --compose-version are required on purpose: the kit must
# pin every component. Downloads are verified against the checksums published
# by Docker on download.docker.com.

set -euo pipefail
IFS=$'\n\t'

usage() {
  sed -n '2,30p' "$0"
  exit "${1:-2}"
}

log() { printf 'build-kit: %s\n' "$*"; }
die() { printf 'build-kit: ERROR: %s\n' "$*" >&2; exit 1; }

IMAGE=""
KIT_VERSION=""
OUTPUT=""
DOCKER_VERSION=""
COMPOSE_VERSION=""
MODELS_DIR=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --image) IMAGE="${2:?}"; shift 2 ;;
    --version) KIT_VERSION="${2:?}"; shift 2 ;;
    --output) OUTPUT="${2:?}"; shift 2 ;;
    --docker-version) DOCKER_VERSION="${2:?}"; shift 2 ;;
    --compose-version) COMPOSE_VERSION="${2:?}"; shift 2 ;;
    --models-dir) MODELS_DIR="${2:?}"; shift 2 ;;
    -h|--help) usage 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[ -n "$IMAGE" ] || die "--image is required, for example palantirtmk:0.1.0"
[ -n "$KIT_VERSION" ] || die "--version is required, for example 0.1.0"
[ -n "$OUTPUT" ] || die "--output is required"
[ -n "$DOCKER_VERSION" ] || die "--docker-version is required, for example 29.10.2"
[ -n "$COMPOSE_VERSION" ] || die "--compose-version is required, for example v5.8.1"

case "$IMAGE" in
  *:latest) die "refusing to ship tag 'latest', pin an exact version" ;;
esac

command -v docker >/dev/null 2>&1 || die "docker is required on the build computer"
docker image inspect "$IMAGE" >/dev/null 2>&1 || die "image $IMAGE not found in local docker, build or pull it first"

SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_DIR="$(cd "$SCRIPTS_DIR/../compose" && pwd)"

KIT_DIR="$OUTPUT/ptmk-kit-$KIT_VERSION"
log "writing kit to $KIT_DIR"
rm -rf "$KIT_DIR"
mkdir -p "$KIT_DIR/docker" "$KIT_DIR/compose" "$KIT_DIR/config" "$KIT_DIR/scripts" "$KIT_DIR/models"

# --- system image -----------------------------------------------------------
log "saving image $IMAGE"
docker image save "$IMAGE" -o "$KIT_DIR/image.tar"

# --- docker engine + compose plugin (static, distro independent) ------------
DL="https://download.docker.com/linux/static/stable/x86_64"
DOC_TGZ="docker-$DOCKER_VERSION.tgz"
log "downloading $DL/$DOC_TGZ"
curl -fsSL "$DL/$DOC_TGZ" -o "$KIT_DIR/docker/$DOC_TGZ"
curl -fsSL "$DL/$DOC_TGZ.sha256" -o "$KIT_DIR/docker/$DOC_TGZ.sha256"
(
  cd "$KIT_DIR/docker"
  sha256sum -c "$DOC_TGZ.sha256"
  rm "$DOC_TGZ.sha256"
)

CC="docker-compose-linux-x86_64"
log "downloading compose plugin $COMPOSE_VERSION"
curl -fsSL "https://github.com/docker/compose/releases/download/$COMPOSE_VERSION/$CC" -o "$KIT_DIR/docker/$CC"
curl -fsSL "https://github.com/docker/compose/releases/download/$COMPOSE_VERSION/docker-compose-linux-x86_64.sha256" -o "$KIT_DIR/docker/$CC.sha256"
(
  cd "$KIT_DIR/docker"
  # the published file has "<hash>  <filename>" format
  sed "s|  .*|  $CC|" "$CC.sha256" | sha256sum -c -
  rm "$CC.sha256"
)
chmod +x "$KIT_DIR/docker/$CC"

# --- compose file, starting config, scripts ---------------------------------
cp "$COMPOSE_DIR/docker-compose.yml" "$KIT_DIR/compose/docker-compose.yml"
cp "$COMPOSE_DIR/config/config.yml" "$KIT_DIR/config/config.yml"
cp "$SCRIPTS_DIR/install.sh" "$KIT_DIR/scripts/install.sh"
cp "$SCRIPTS_DIR/ptmk" "$KIT_DIR/scripts/ptmk"
chmod +x "$KIT_DIR/scripts/install.sh" "$KIT_DIR/scripts/ptmk"

if [ -n "$MODELS_DIR" ]; then
  [ -d "$MODELS_DIR" ] || die "models dir $MODELS_DIR not found"
  log "copying models from $MODELS_DIR"
  cp -R "$MODELS_DIR/." "$KIT_DIR/models/"
fi

# --- version file + checksums -----------------------------------------------
cat > "$KIT_DIR/kit.env" <<EOF
# palantirtmk offline installation kit
KIT_VERSION=$KIT_VERSION
IMAGE=$IMAGE
DOCKER_VERSION=$DOCKER_VERSION
COMPOSE_VERSION=$COMPOSE_VERSION
ARCH=x86_64
BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

(
  cd "$KIT_DIR"
  find . -type f ! -name 'SHA256SUMS*' -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS.tmp
  mv SHA256SUMS.tmp SHA256SUMS
)

log "kit is ready:"
du -sh "$KIT_DIR" "$KIT_DIR"/* 2>/dev/null | sed 's/^/  /'
log "copy the whole directory $KIT_DIR to the USB drive"
