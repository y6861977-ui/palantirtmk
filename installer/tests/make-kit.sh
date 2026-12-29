#!/usr/bin/env bash
# Build a small fake kit for tests: same layout as build-kit.sh produces,
# with a tiny image.tar and a docker tarball whose docker binary is the test
# stub. Usage: make-kit.sh <output-dir> <version> <installer-source-dir> <fakes-dir>
set -euo pipefail

out="$1"; version="$2"; src="$3"; fakes="$4"

rm -rf "$out"
mkdir -p "$out/docker" "$out/compose" "$out/config" "$out/scripts"

echo "fake image $version" > "$out/image.tar"
cp "$src/compose/docker-compose.yml" "$out/compose/docker-compose.yml"
cp "$src/compose/config/config.yml" "$out/config/config.yml"
cp "$src/offline/install.sh" "$out/scripts/install.sh"
cp "$src/offline/ptmk" "$out/scripts/ptmk"

# docker static tarball: bin/docker is the test stub
mkdir -p "$out/.tgz/docker/bin"
cp "$fakes/bin/docker" "$out/.tgz/docker/bin/docker"
chmod +x "$out/.tgz/docker/bin/docker"
tar -czf "$out/docker/docker-test.tgz" -C "$out/.tgz" docker
rm -rf "$out/.tgz"
printf '#!/bin/sh\nexit 0\n' > "$out/docker/docker-compose-linux-x86_64"

cat > "$out/kit.env" <<EOF
KIT_VERSION=$version
IMAGE=palantirtmk:$version
DOCKER_VERSION=test
COMPOSE_VERSION=test
ARCH=x86_64
BUILT_AT=test
EOF

(
  cd "$out"
  find . -type f ! -name 'SHA256SUMS*' -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS.tmp
  mv SHA256SUMS.tmp SHA256SUMS
)
