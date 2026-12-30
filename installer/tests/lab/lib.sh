# shellcheck shell=bash
# shared by the lab steps
# shellcheck disable=SC2034,SC1091  # used by steps.sh; the kit exists only in the lab
R=/opt/palantirtmk
A=/mnt/ptmk-archive
FAILED=0
export PTMK_HEALTH_TIMEOUT=60
# /proc/swaps shows the swap disk of the host, which this container cannot see
export PTMK_SWAPS=/dev/null

ok() { printf 'PASS %s\n' "$1"; }
bad() { printf 'FAIL %s\n' "$1"; FAILED=1; }
check() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
refuse() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then bad "$d"; else ok "$d"; fi; }
has() { grep -qF -- "$2" "$1"; }
hasnt() { ! grep -qF -- "$2" "$1"; }
db() { # db <sql> [file]: ask the database with the python of the stand-in image
  docker run --rm --network none --entrypoint python3 -v "${2:-$R/config}:/c" palantirtmk:standin-1 -c \
    "import sqlite3, sys; print(' '.join(str(r[0]) for r in sqlite3.connect('/c/${3:-frigate.db}').execute(sys.argv[1])))" "$1"
}
actions() { db "select distinct action from action_log where action != 'tick' order by seq" "$R/config" action_log/action_log.db; }
last_action() { db "select max(seq) from action_log" "$R/config" action_log/action_log.db; }
intact() { # the program's own check of the chain
  docker run --rm --network none --entrypoint python3 -e PYTHONPATH=/app -v "$R/config:/c" palantirtmk:standin-1 -c \
    "from storage import ActionLog; r = ActionLog.open('/c/action_log/action_log.db').verify(); raise SystemExit(not r.valid)"
}
recorded() { find "$A/recordings/recordings" -name '*.mp4' | grep -q .; }
visible() { # every recording in the list exists on the disk, and there are some
  docker exec palantirtmk python3 -c "
import os, sqlite3
names = [r[0] for r in sqlite3.connect('/config/frigate.db').execute('select path from recordings')]
raise SystemExit(not (len(names) > 5 and all(os.path.exists('/media/frigate/' + n) for n in names)))"
}
nightly() { find "$A/ptmk-settings" -maxdepth 1 -name '*-nightly' | wc -l; }
wait_for() { # wait_for <seconds> <command...>
  local end=$((SECONDS + $1)); shift
  until "$@" >/dev/null 2>&1; do [ "$SECONDS" -lt "$end" ] || return 1; sleep 1; done
}
running() { [ "$(docker inspect -f '{{.State.Status}}' palantirtmk 2>/dev/null)" = running ]; }
healthy() { [ "$(docker inspect -f '{{.State.Health.Status}}' palantirtmk 2>/dev/null)" = healthy ]; }
# number of a disk in the installer's list
number_of() {
  ( set +eu; . /media/kit1/scripts/install.sh; set +eu; make_tmp; find_protected_disks
    n=0; for d in $(lsblk -dnrpo NAME,TYPE | awk '$2=="disk"{print $1}'); do
      inspect_disk "$d"; [ -n "$REFUSE" ] || { n=$((n+1)); [ "$d" != "$1" ] || echo "$n"; }; done ) 2>/dev/null
}
run() { # run <log> <answers> <command...>: show what failed
  local log="$1" answers="$2"; shift 2
  printf %b "$answers" | "$@" > "$log" 2>&1
  local rc=$?
  return $rc
}
