#!/usr/bin/env bash
# The fast test, about two minutes: install.sh runs with fake disks, a fake Docker
# and a fake clock in a throw-away container without network and without rights
# over any device. It covers the refusals and questions; whether the real tools
# behave like the fakes is shown by run-lab.sh.
# Copies and the action log are real: settings.py, SQLite and the storage of the
# action log run with the Python of the stand-in image.
# Needs docker, the first time also internet. Works on Linux and in Git Bash.
set -euo pipefail
export MSYS_NO_PATHCONV=1
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tar -C "$HERE/standin" -cf - . -C "$HERE/../../frigate/action_log" storage.py \
  | docker build -q --build-arg V=1 -t palantirtmk:standin-1 - >/dev/null
tar -C "$HERE/.." -cf - offline compose docs tests/fast tests/check \
  | docker run --rm -i --network none --memory 512m --memory-swap 512m --entrypoint bash palantirtmk:standin-1 \
    -c 'mkdir /src && tar -xf - -C /src && ln -s /src/tests /t && exec bash /t/fast/cases.sh'
