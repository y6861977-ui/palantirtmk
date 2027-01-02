#!/usr/bin/env bash
# "ptmk check": measures the installed system for the acceptance certificate.
#
#   sudo ptmk check [--hours 168]                    measure, ask, write the page
#   sudo ptmk check before power|disk|offline|zone   keep the state before a test
#   sudo ptmk check after power|disk|offline|zone    compare after it
#   sudo ptmk check ports                            ports from a second computer
#   sudo ptmk check report                           the page from what is known
#
# This script only collects what the host knows; site_check.py asks the program,
# judges and writes the page. It changes no settings and deletes no data. The page
# is put into the present folder, so start it from the stick or copy it there.

# the functions and paths of the installer; nothing of it runs here
# shellcheck source=install.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh"

CHECK_DIR="$PTMK_ROOT/site-check"

usage() { sed -n '4,8p' "${BASH_SOURCE[0]}" | cut -c5-; exit 2; }

# is there internet? A name and a connection, to hosts that answer from anywhere
internet() {
  local host
  for host in deb.debian.org ya.ru 1.1.1.1 8.8.8.8; do
    if timeout 4 bash -c "</dev/tcp/$host/443" 2>/dev/null || timeout 4 bash -c "</dev/tcp/$host/80" 2>/dev/null; then
      echo yes
      return
    fi
  done
  echo no
}

# seconds since 1970 of the first session of a person after the start. The login
# screen and the services of a user have sessions too. Empty: not known.
first_login() {
  journalctl -b -o short-unix --no-pager -q -u systemd-logind 2>/dev/null \
    | grep -E 'New session .* of user ' | grep -vE "of user '?(gdm|Debian-gdm|lightdm|sddm|greeter)|class '(manager|greeter|background|lock)" \
    | head -n 1 | cut -d. -f1
}

# did the computer shut down in order the last time? yes, no, or empty. Only the
# first process counts: the services of a user stop in order at every sign-out.
clean_stop() {
  local last
  last=$(journalctl -b -1 _PID=1 -n 30 -o cat --no-pager -q 2>/dev/null) || return 0
  [ -n "$last" ] || return 0
  if grep -qE '^Shutting down|Reached target .*(Shutdown|Power.?Off|Reboot|Halt)' <<<"$last"; then echo yes; else echo no; fi
}

# jumps of the clock in the journal, which keeps two clocks for every line: the one
# people set and one that only counts seconds. The first process writes often enough.
#   CLOCK_SINCE  the first line that was read
#   CLOCK_LAST   the difference of the two clocks in the last line
#   CLOCK_STEPS  moment:seconds of every jump; less than 2 seconds is none
clock_steps() {
  timeout 120 journalctl -o export --output-fields=_BOOT_ID --no-pager -q --since -32d _PID=1 2>/dev/null | awk -F= '
    $1 == "__REALTIME_TIMESTAMP" { real = $2 / 1000000 }
    $1 == "__MONOTONIC_TIMESTAMP" { count = $2 / 1000000 }
    $1 == "_BOOT_ID" {
      apart = real - count
      if (last == "") since = real
      # a start from a board whose clock is behind; one that is ahead leaves a visible hole
      else if ($2 != boot) { if (real < last) steps = steps sprintf("%.0f:%.0f ", last, real - last) }
      else if (apart - held > 2 || held - apart > 2) steps = steps sprintf("%.0f:%.0f ", last, apart - held)
      boot = $2; last = real; held = apart
    }
    END { if (last != "") printf "CLOCK_SINCE=%.0f\nCLOCK_LAST=%.3f\nCLOCK_STEPS=%s\n", since, held, steps }' || true
}

# lines of the log of the program that show a password in a camera address;
# masked ones hold an asterisk
leaks() {
  docker inspect "$CONTAINER" >/dev/null 2>&1 || return 0
  { docker logs "$CONTAINER" 2>&1 || true; } | grep -cE '://[^/@: *]+:[^*/@ ][^/@ ]*@|[?&](password|passwd|pwd|pass)=[^*& ]' || true
}

facts() {
  local image last created log state rtc files rc
  image=$(value "$ENV_FILE" PTMK_IMAGE)
  echo "VERSION=${image##*:}"
  echo "BOOT_TIME=$(awk '$1 == "btime" { print $2 }' /proc/stat)"
  echo "BOOT_ID=$(cat /proc/sys/kernel/random/boot_id)"
  echo "ZONE=$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  echo "NTP=$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)"
  echo "ZONE_CHANGES=$(journalctl -o short-unix --no-pager -q --since -7d 2>/dev/null | grep 'Changed time zone to' | cut -d. -f1 | tr '\n' ' ' || true)"
  rtc=$(cat "${PTMK_RTC:-/sys/class/rtc/rtc0/since_epoch}" 2>/dev/null || true)
  [ -z "$rtc" ] || echo "RTC_OFFSET=$((rtc - $(date +%s)))"
  clock_steps

  echo "CONTAINER=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONTAINER" 2>/dev/null || true)"
  echo "CONTAINER_ZONE=$(docker exec "$CONTAINER" date +%z 2>/dev/null || true)"
  if state=$(docker port "$CONTAINER" 2>/dev/null); then
    # 8971/tcp -> 0.0.0.0:8971; what listens only on this computer does not count
    echo "PUBLISHED=$(awk '$3 !~ /^(127\.|\[::1\])/ { print $1 }' <<<"$state" | sort -u | tr '\n' ' ')"
  fi
  if state=$(ss -H -ln 2>/dev/null); then
    # ss of iproute2 says "tcp" for IPv6 too; "tcp6" is taken as well, to miss nothing
    echo "LISTEN=$(awk '$1 ~ /^tcp6?$/ { print $5 }' <<<"$state" | grep -vE '^(127\.|\[::1\]|\[::ffff:127\.)' | sed 's/.*://' | sort -un | tr '\n' ' ')"
  fi
  echo "LEAKS=$(leaks)"

  echo "UNIT_SYSTEM=$(systemctl is-enabled ptmk.service 2>/dev/null || true)"
  echo "UNIT_DOCKER=$(systemctl is-enabled docker.service 2>/dev/null || true)"
  echo "UNIT_BACKUP=$(systemctl is-enabled ptmk-backup.timer 2>/dev/null || true)"
  echo "FIRST_LOGIN=$(first_login || true)"
  echo "CLEAN_STOP=$(clean_stop)"

  if archive_ready; then
    echo ARCHIVE=yes
    # the names begin with the time
    last=$(find "$SETTINGS_ON_ARCHIVE" -mindepth 1 -maxdepth 1 -type d ! -name '*.part' ! -name '*-kept*' -printf '%f\n' 2>/dev/null | LC_ALL=C sort | tail -n 1 || true)
    if [ -z "$last" ]; then
      echo BACKUP=none
    else
      created=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" CREATED)
      log=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" LOG)
      if ! (cd "$SETTINGS_ON_ARCHIVE/$last" && sha256sum -c --quiet --strict config.sha256) >/dev/null 2>&1; then
        echo BACKUP=broken
      elif [ "$log" = damaged ]; then
        echo BACKUP=damaged
      else
        echo BACKUP=ok
      fi
      [ -z "$created" ] || echo "BACKUP_HOURS=$((($(date +%s) - created) / 3600))"
    fi
  else
    echo ARCHIVE=no
  fi
  # the second place is optional; its copies are read by "ptmk copies"
  if [ -z "$(state SECOND_ID)" ]; then
    echo SECOND=none
  else
    bash "$SCRIPT_DIR/install.sh" copies >/dev/null 2>&1 < /dev/null && rc=0 || rc=$?
    case "$rc" in 0) echo SECOND=ok ;; 2|3) echo SECOND=bad ;; esac
  fi

  # DB= and LOG=, both files opened for reading only
  settings_tool "$image" -v "$CONFIG_DIR:/check" -- check /check 2>/dev/null || true
  files=$(find "$CONFIG_DIR" -maxdepth 2 -name '*.db-wal' -printf '%s\n' 2>/dev/null | sort -n | tail -n 1)
  echo "WAL_MB=$((${files:-0} / 1048576))"
}

main_check() {
  local command="${1:-check}" kind="" image tty=() tool=() rc=0 stamp file owner
  case "$command" in
    before|after)
      kind="${2:-}"
      case "$kind" in power|disk|offline|zone) ;; *) usage ;; esac
      [ $# -eq 2 ] || usage
      tool=("$command" "$kind")
      ;;
    ports|report) [ $# -eq 1 ] || usage; tool=("$command") ;;
    check|--hours)
      [ "$command" != check ] || [ $# -eq 0 ] || shift
      if [ "${1:-}" = --hours ]; then
        [[ "${2:-}" =~ ^[1-9][0-9]{0,2}$ ]] && [ $# -eq 2 ] || usage
        tool=(check --hours "$2")
      else
        [ $# -eq 0 ] || usage
        tool=(check)
      fi
      ;;
    *) usage ;;
  esac
  need_root
  image=$(value "$ENV_FILE" PTMK_IMAGE)
  [ -n "$image" ] && [ -d "$CONFIG_DIR" ] || die "система не установлена"
  archive_ready || die "диск записей не подключён. Выключите компьютер, проверьте кабели диска и включите"

  mkdir -p "$CHECK_DIR"
  # two at once would share the notes and the container; gone with this process
  exec 7> "$CHECK_DIR/lock"
  flock -n 7 || die "проверка уже открыта в другом окне. Закончите её там"
  say "Собираю сведения о компьютере, до минуты..."
  rm -f "$CHECK_DIR/report.html" "$CHECK_DIR/ptmk-ports.cmd"
  {
    facts
    case "$kind" in offline|zone) echo "INTERNET=$(internet)" ;; esac
  } | write_file "$CHECK_DIR/facts.env"

  [ ! -t 0 ] || tty=(-t)
  docker rm -f ptmk-check >/dev/null 2>&1 || true
  # host network: the web port of this computer. The archive is writable only for
  # the nameless file of the speed test.
  docker run --rm -i "${tty[@]}" --name ptmk-check --network host --memory 512m --cpu-shares 128 \
    --entrypoint python3 -v "$SCRIPT_DIR/site_check.py:/site_check.py:ro" \
    -v "$CHECK_DIR:/state" -v "$PTMK_ARCHIVE:/archive" \
    "$image" /site_check.py "${tool[@]}" --state /state --archive /archive \
    --address "$(state ADDRESS)" || rc=$?

  stamp=$(date +%Y%m%d-%H%M%S)
  for file in report.html ptmk-ports.cmd; do
    [ -f "$CHECK_DIR/$file" ] || continue
    owner="$file"
    [ "$file" != report.html ] || owner="ptmk-check-$stamp.html"
    install -m 644 "$CHECK_DIR/$file" "./$owner" || die "сюда нельзя записать, перейдите в другую папку и наберите sudo ptmk check report"
    [ -z "${SUDO_UID:-}" ] || chown "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "./$owner" 2>/dev/null || true
    say "Готово: $(pwd)/$owner"
  done
  exit "$rc"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then main_check "$@"; fi
