#!/usr/bin/env bash
# The fast test, under a minute: install.sh runs with fake disks, a fake Docker
# and a fake clock in a throw-away container without network and without rights
# over any device. It covers the refusals and questions; whether the real tools
# behave like the fakes is shown by run-lab.sh.
# Needs docker and the image debian:12. Works on Linux and in Git Bash.
set -euo pipefail
export MSYS_NO_PATHCONV=1
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tar -C "$HERE/.." -cf - offline compose tests/fast \
  | docker run --rm -i --network none --memory 512m --memory-swap 512m debian:12 \
    bash -c 'mkdir /src && tar -xf - -C /src && ln -s /src/tests /t && exec bash /t/fast/cases.sh'
