#!/usr/bin/env bash
# The second copy on real file systems, about three minutes: FAT, exFAT and ext4 on
# loop devices over files in memory, real mount, blkid, wipefs and mkfs. A stick
# that changes its name, is full, write-protected or away; then a new computer
# with an empty archive disk that gets everything back from the stick alone.
#
# Uses the stand-in image of run-fast.sh (build it once by running that) and
# builds nothing. Docker and systemd are fakes here. It cannot touch a real disk:
# the container may open only loop devices, and disks.sh and the write guard of
# the lab accept only files with the random token of this run.
set -euo pipefail
export MSYS_NO_PATHCONV=1
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tar -C "$HERE/.." -cf - offline compose docs tests/fast tests/lab tests/second \
  | docker run --rm -i --name "${PTMK_TEST_NAME:-ptmk-second-test}" --network none --memory 2g --memory-swap 2g \
    --cap-add SYS_ADMIN --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
    --device-cgroup-rule 'b 7:* rmw' --device-cgroup-rule 'c 10:237 rmw' \
    --tmpfs /disks:size=1g --tmpfs /opt:exec --tmpfs /tmp:exec --tmpfs /run --entrypoint bash palantirtmk:standin-1 \
    -c 'mkdir /src && tar -xf - -C /src && exec bash /src/tests/second/steps.sh'
