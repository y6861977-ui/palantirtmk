#!/usr/bin/env bash
# Starts palantirtmk only when the archive disk is really mounted, so that
# recordings never fill the system disk. Run by ptmk.service, which repeats
# it every minute until the disk is there.
set -euo pipefail
PTMK_ROOT="${PTMK_ROOT:-/opt/palantirtmk}"
PTMK_ARCHIVE="${PTMK_ARCHIVE:-/mnt/ptmk-archive}"

refuse() {
  echo "ptmk: $*, система не запускается" >&2
  exit 1
}

mountpoint -q "$PTMK_ARCHIVE" || mount "$PTMK_ARCHIVE" || true
mountpoint -q "$PTMK_ARCHIVE" || refuse "диск записей не подключён к $PTMK_ARCHIVE"
[ -f "$PTMK_ARCHIVE/.ptmk-archive" ] || refuse "на диске в $PTMK_ARCHIVE нет метки .ptmk-archive"
[ -d "$PTMK_ARCHIVE/recordings" ] || refuse "на диске в $PTMK_ARCHIVE нет папки recordings"

exec docker compose -f "$PTMK_ROOT/compose/docker-compose.yml" --env-file "$PTMK_ROOT/compose/.env" up -d
