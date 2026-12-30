#!/bin/bash
# First process of the lab container: real systemd needs a writable cgroup.
mount -o remount,rw /sys/fs/cgroup
mount -o remount,rw /sys
# "disk present at boot" is a choice of the test; without it the power cut
# test starts with the archive disk missing
if [ -e /etc/ptmk-lab/disks-at-boot ]; then bash /lab/disks.sh nodes; fi

# Docker's data is in a file next to the other disks, not in the Docker
# storage of the host
mkdir -p /var/lib/docker /var/lib/containerd /docker-data
if ! d=$(bash /lab/disks.sh dev docker 2>/dev/null); then d=$(bash /lab/disks.sh add docker); /usr/sbin/mkfs.ext4 -q -F "$d"; fi
bash /lab/disks.sh node docker
mount "$d" /docker-data
mkdir -p /docker-data/docker /docker-data/containerd
mount --bind /docker-data/docker /var/lib/docker
mount --bind /docker-data/containerd /var/lib/containerd
exec /sbin/init
