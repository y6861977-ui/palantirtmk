#!/usr/bin/env bash
# Test entry point for the palantirtmk installation kit (runs on a developer
# machine with docker; nothing is installed on the host).
#
#   1. shellcheck on all scripts (in a container, no host tools needed)
#   2. the installer suite in throw-away Debian 12 and Ubuntu 24.04
#      containers with --network none (docker and system tools are stubbed;
#      the real install script runs end to end)
#   3. the no-AVX preflight case with a fake /proc/cpuinfo
#
# What cannot be tested here (needs a real computer): real disk formatting
# and mounting, real docker engine inside the containers, BIOS settings,
# power-loss recovery, and the real palantirtmk image start.
set -euo pipefail
IFS=$'\n\t'
# keep docker/linux paths (e.g. /work) untouched by MSYS path conversion
export MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALLER="$(cd "$HERE/.." && pwd)"
HOST_WORK="${PTMK_TEST_WORK:-$HERE/.work}"
FAKES="$HERE/fakes"

rm -rf "$HOST_WORK"
mkdir -p "$HOST_WORK"

step() { printf '\n### %s\n' "$*"; }

step "pulling test images"
docker pull koalaman/shellcheck:stable
docker pull debian:12
docker pull ubuntu:24.04

step "shellcheck"
docker run --rm -v "$(cygpath -w "$INSTALLER"):/mnt:ro" koalaman/shellcheck:stable \
  /mnt/offline/build-kit.sh \
  /mnt/offline/install.sh \
  /mnt/offline/ptmk \
  /mnt/tests/make-kit.sh \
  /mnt/tests/run-suite.sh \
  /mnt/tests/run-tests.sh \
  /mnt/tests/fakes/bin/docker \
  /mnt/tests/fakes/bin/lsblk \
  /mnt/tests/fakes/bin/findmnt \
  /mnt/tests/fakes/bin/_disktool \
  /mnt/tests/fakes/bin/systemctl \
  /mnt/tests/fakes/bin/ss \
  /mnt/tests/fakes/bin/mount

step "building fake kits"
bash "$HERE/make-kit.sh" "$HOST_WORK/kits/v1" 0.1.0 "$INSTALLER" "$FAKES"
bash "$HERE/make-kit.sh" "$HOST_WORK/kits/v2" 0.2.0 "$INSTALLER" "$FAKES"

DEFAULT_TESTS="t_happy_install t_wrong_checksum t_small_disk t_missing_disk t_busy_port t_second_run_update t_interrupted_run t_guard_blocks_missing_disk t_support_info t_rollback_broken_image"

run_suite() { # run_suite <image> <only> [extra docker args...]
  local image="$1" only="$2"; shift 2
  local win_work
  win_work="$(cygpath -w "$HOST_WORK")"
  # export and pass by name: MSYS would rewrite "/work" inside -e K=V
  export WORK=/work KIT1=/work/kits/v1 KIT2=/work/kits/v2 FAKES=/work/fakes ONLY="$only"
  docker run --rm --network none \
    -v "$win_work:/work" \
    -e WORK -e KIT1 -e KIT2 -e FAKES -e ONLY \
    "$@" \
    "$image" bash /work/run-suite.sh
}

cp -R "$FAKES" "$HOST_WORK/fakes"
cp "$HERE/run-suite.sh" "$HOST_WORK/run-suite.sh"

for image in debian:12 ubuntu:24.04; do
  step "installer suite in $image (no network)"
  run_suite "$image" "$DEFAULT_TESTS"
done

step "preflight without AVX (fake /proc/cpuinfo)"
run_suite debian:12 t_noavx -v "$(cygpath -w "$HERE/fixtures/cpuinfo-noavx"):/proc/cpuinfo:ro"

step "all tests passed"
