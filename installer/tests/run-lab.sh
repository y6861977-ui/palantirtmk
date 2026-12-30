#!/usr/bin/env bash
# The real test: the kit from build-kit.sh with the real Docker packages is
# installed in a throw-away container with systemd, real mkfs, mount and fstab.
#
#   run-lab.sh [debian-12] [debian-13] [ubuntu-24.04]     default: all three
#   PTMK_ONLY_LOSS=1 run-lab.sh debian-13                 only the lost system disk
#
# It can never touch a real disk of this computer:
#   1. the container may open only loop devices (cgroup device rules), and
#      partitions or device-mapper only if the host has none of its own;
#   2. every loop device is checked twice against its backing file, whose name
#      holds a random token of this run (lab/disks.sh);
#   3. lsblk lists only these devices, and wipefs, mkfs.ext4 and blockdev
#      refuse every other one (lab/shims).
# The container cannot change the clock of the host either.
#
# Needs docker, internet for the packages, about 5 GB of disk and up to 3 GB of
# memory. PTMK_TEST_WORK: folder for kits and disk files, default tests/.work.
set -euo pipefail
export MSYS_NO_PATHCONV=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${PTMK_TEST_WORK:-$HERE/.work}"
SYSTEMS=("$@")
[ "${#SYSTEMS[@]}" -gt 0 ] || SYSTEMS=(debian-12 debian-13 ubuntu-24.04)
DOCKER_VERSION=29.10.2 CONTAINERD_VERSION=2.4.3 COMPOSE_VERSION=5.8.1

host_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else echo "$1"; fi; }
step() { printf '\n### %s\n' "$*"; }

step "building stand-in images and kits"
for v in 1 2 3; do
  # a tar on stdin instead of a path: works the same in Git Bash and on Linux
  tar -C "$HERE/standin" -cf - . -C "$HERE/../../frigate/action_log" storage.py | docker build -q --build-arg "V=$v" -t "palantirtmk:standin-$v" - >/dev/null
  if [ ! -d "$WORK/kits/ptmk-kit-lab$v" ] || [ -z "${PTMK_KEEP_KITS:-}" ]; then
    rm -rf "$WORK/kits/ptmk-kit-lab$v"
    bash "$HERE/../offline/build-kit.sh" --image "palantirtmk:standin-$v" --version "lab$v" --output "$WORK/kits" \
      --docker-version "$DOCKER_VERSION" --containerd-version "$CONTAINERD_VERSION" \
      --compose-version "$COMPOSE_VERSION" --systems "${SYSTEMS[*]}" | tail -n 4
  fi
done

host_blocks=$(docker run --rm --memory 512m debian:12 ls /sys/block)
rules=(--device-cgroup-rule 'b 7:* rmw' --device-cgroup-rule 'c 10:* rmw')
parts=no dm=no
if ! grep -q '^nvme' <<<"$host_blocks"; then parts=yes; rules+=(--device-cgroup-rule 'b 259:* rmw'); fi
if ! grep -qE '^(dm-|md)' <<<"$host_blocks"; then dm=yes; rules+=(--device-cgroup-rule 'b 253:* rmw'); fi

LAB="" failed=0
DISKS="$WORK/disks"

new_disk() { # an empty file of 120 GB that takes no space
  : > "$1"
  if command -v fsutil >/dev/null 2>&1; then fsutil sparse setflag "$(cygpath -w "$1")" >/dev/null; fi
  truncate -s 120G "$1"
}
free_disks() { docker exec "$LAB" bash -c 'systemctl stop ptmk docker docker.socket; umount /media /mnt/ptmk-archive /var/lib/docker /var/lib/containerd /docker-data; bash /lab/disks.sh free' >/dev/null 2>&1 || true; }

scrap_computer() { # stop it hard, let go of its disks, keep only the archive disk
  docker kill -s KILL "$LAB" >/dev/null
  docker start "$LAB" >/dev/null
  sleep 10 # systemd has to be up, or the mounts cannot be undone
  free_disks
  docker rm -f "$LAB" >/dev/null
  if grep -qF "$token" <<<"$(docker run --rm --memory 512m debian:12 bash -c 'cat /sys/block/loop*/loop/backing_file 2>/dev/null')"; then
    echo "the disks of the old computer are still in use" >&2; exit 1
  fi
  rm -f "$DISKS/$token"-{docker,stick,system,other}.img
}
cleanup() {
  [ -n "$LAB" ] || return 0
  if [ -n "${PTMK_KEEP_LAB:-}" ] && [ "$failed" -ne 0 ]; then
    step "kept for a look: $LAB; remove it with: docker rm -f $LAB, then delete $DISKS/$token-*.img"
    LAB=""
    return 0
  fi
  docker start "$LAB" >/dev/null 2>&1 || true
  free_disks
  docker rm -f "$LAB" >/dev/null 2>&1 || true
  rm -f "$DISKS/$token"-*.img
  LAB=""
}
trap cleanup EXIT

run_step() { step "$system: $1"; docker exec "$LAB" bash /lab/steps.sh "$1" || failed=1
  if [ "$failed" -ne 0 ] && [ -n "${PTMK_KEEP_LAB:-}" ]; then exit 1; fi; }
power_cut() { docker kill -s KILL "$LAB" >/dev/null; docker start "$LAB" >/dev/null; sleep 5; }

start_computer() { # with new disks, except for the archive disk
  local d v lab_files
  for d in docker stick system other; do new_disk "$DISKS/$token-$d.img"; done
  docker create --name "$LAB" --hostname kamera --memory 3g --memory-swap 3g \
    --cap-add ALL --cap-drop SYS_TIME --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
    --security-opt systempaths=unconfined --cgroupns private "${rules[@]}" \
    --tmpfs /run --tmpfs /run/lock -v "$(host_path "$DISKS"):/disks" "ptmk-lab:$system" >/dev/null
  # copied as archives; the only mounted folder holds the disk files
  tar -C "$HERE" -cf - lab | docker cp - "$LAB:/"
  lab_files=$(mktemp -d)
  mkdir "$lab_files/ptmk-lab"
  echo "$token" > "$lab_files/ptmk-lab/token"
  echo "$system" > "$lab_files/ptmk-lab/system"
  : > "$lab_files/ptmk-lab/names"; : > "$lab_files/ptmk-lab/devices"; echo none > "$lab_files/ptmk-lab/root"
  [ "$parts" = no ] || : > "$lab_files/ptmk-lab/parts"
  [ "$dm" = no ] || : > "$lab_files/ptmk-lab/dm"
  tar -C "$lab_files" -cf - ptmk-lab | docker cp - "$LAB:/etc"
  rm -rf "$lab_files"
  docker start "$LAB" >/dev/null
  sleep 5
  run_step prepare
  # straight to the "stick", not into the Docker storage of the host
  for v in 1 2 3; do
    docker exec "$LAB" mkdir "/media/kit$v"
    tar -C "$WORK/kits/ptmk-kit-lab$v" -cf - . | docker exec -i "$LAB" tar -xf - -C "/media/kit$v"
  done
}

for system in "${SYSTEMS[@]}"; do
  step "$system: starting the container"
  tar -C "$HERE/lab" -cf - Dockerfile | docker build -q --build-arg "BASE=${system/-/:}" -t "ptmk-lab:$system" - >/dev/null
  token="lab$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
  LAB="ptmk-$token"
  mkdir -p "$DISKS"
  new_disk "$DISKS/$token-archive.img"
  start_computer

  if [ -n "${PTMK_ONLY_LOSS:-}" ]; then
    run_step install
  else
    for s in disks kit install again update nightly; do run_step "$s"; done
    step "$system: power cut, the archive disk is missing at start"
    power_cut
    run_step power_no_disk
    step "$system: power cut, all disks present"
    docker exec "$LAB" touch /etc/ptmk-lab/disks-at-boot
    power_cut
    run_step power
    run_step uninstall
    run_step interrupted
  fi
  run_step before_loss
  step "$system: the system disk is lost, a new computer gets the old archive disk"
  scrap_computer
  LAB="ptmk-$token"
  start_computer
  run_step lost
  cleanup
done

step "$([ "$failed" -eq 0 ] && echo 'all lab tests passed' || echo 'LAB TESTS FAILED')"
exit "$failed"
