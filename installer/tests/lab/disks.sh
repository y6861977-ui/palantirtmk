#!/bin/bash
# Loop devices of the lab. Every device is checked twice against its backing
# file, whose name holds the random token of this run; nothing else is touched.
set -euo pipefail
TOKEN=$(cat /etc/ptmk-lab/token)
[ "${#TOKEN}" -ge 12 ] || { echo "not a lab container" >&2; exit 1; }

is_ours() { # is_ours <loopN> <disk name>
  local f
  f=$(cat "/sys/block/$1/loop/backing_file" 2>/dev/null) || return 1
  [ "${f##*/}" = "$TOKEN-$2.img" ]
}

find_loop() {
  local l
  for l in /sys/block/loop*; do
    if is_ours "${l##*/}" "$1"; then echo "${l##*/}"; return 0; fi
  done
  return 1
}

node() { [ -e "/dev/$1" ] || mknod "/dev/$1" b "$(cut -d: -f1 "/sys/class/block/$1/dev")" "$(cut -d: -f2 "/sys/class/block/$1/dev")"; }

case "$1" in
  add) # add <name> [-r]: the file was made by run-lab.sh; -r: write-protected
    [ -e /dev/loop-control ] || mknod /dev/loop-control c 10 237
    [ -f "/disks/$TOKEN-$2.img" ]
    for i in $(seq 40 99); do
      [ -e "/dev/loop$i" ] || mknod "/dev/loop$i" b 7 "$i"
      [ ! -s "/sys/block/loop$i/loop/backing_file" ] || continue
      if losetup ${3:+"$3"} "/dev/loop$i" "/disks/$TOKEN-$2.img" 2>/dev/null; then break; fi
    done
    l=$(find_loop "$2") && is_ours "$l" "$2" || { echo "wrong loop device" >&2; exit 1; }
    echo "$2" >> /etc/ptmk-lab/names
    # the disk with Docker's own data is not part of the "computer"
    [ "$2" = docker ] || echo "/dev/$l" >> /etc/ptmk-lab/devices
    udevadm trigger "/sys/block/$l" 2>/dev/null || true
    echo "/dev/$l"
    ;;
  dev) # dev <name>
    l=$(find_loop "$2") && is_ours "$l" "$2" && echo "/dev/$l" ;;
  remove) # remove <name>: pull it out
    l=$(find_loop "$2") || exit 0
    is_ours "$l" "$2" && losetup -d "/dev/$l"
    sed -i "\\#^/dev/$l\$#d" /etc/ptmk-lab/devices
    sed -i "/^$2\$/d" /etc/ptmk-lab/names
    ;;
  nodes) # after a restart: /dev is empty
    while read -r n; do l=$(find_loop "$n") && node "$l"; done < /etc/ptmk-lab/names
    ;;
  node) node "$(find_loop "$2")" ;;
  udev) # what udev does by itself on a real computer
    while read -r n; do udevadm trigger --settle "/sys/block/$(find_loop "$n")" 2>/dev/null || true; done < /etc/ptmk-lab/names
    ;;
  free)
    while read -r n; do
      if l=$(find_loop "$n") && is_ours "$l" "$n"; then node "$l"; losetup -d "/dev/$l"; fi
    done < /etc/ptmk-lab/names
    ;;
esac
