#!/usr/bin/env bash
# palantirtmk installer for a fresh Debian 12, Debian 13 or Ubuntu 24.04.
#
# From the USB kit:   sudo bash install.sh        install, or update
# On the server:      sudo ptmk status            is everything working?
#                     sudo ptmk address           the server got a new address
#                     sudo ptmk check             measure it for the acceptance certificate
#                     sudo ptmk backup            copy the settings now
#                     sudo ptmk copies            when was the last good copy made, and where
#                     sudo ptmk second-copy       choose or change the second place for the copy
#                     sudo ptmk rollback          back to the version before the update
#                     sudo ptmk support-info      report without passwords
#                     sudo ptmk uninstall         remove, keep recordings and settings
#
# Messages are in Russian for the installer person. Two rules guide the code:
# when in doubt about a disk, refuse it; never delete the only copy of the
# settings, the users, the database or the action log.

set -euo pipefail
IFS=$'\n\t'
umask 077

# the paths are changed only by the tests
PTMK_ROOT="${PTMK_ROOT:-/opt/palantirtmk}"
PTMK_ARCHIVE="${PTMK_ARCHIVE:-/mnt/ptmk-archive}"
PTMK_SECOND="${PTMK_SECOND:-/run/ptmk-second}"
HEALTH_TIMEOUT="${PTMK_HEALTH_TIMEOUT:-1200}"

CONTAINER=palantirtmk
COMPOSE_FILE="$PTMK_ROOT/compose/docker-compose.yml"
ENV_FILE="$PTMK_ROOT/compose/.env"
CONFIG_DIR="$PTMK_ROOT/config"
STATE_FILE="$PTMK_ROOT/state.env"
PENDING_FORMAT="$PTMK_ROOT/format-pending"
SETTINGS_ON_ARCHIVE="$PTMK_ARCHIVE/ptmk-settings"
KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_TZ=Asia/Ashgabat
KEEP_NIGHTLY=7
OLD_AFTER=50 # hours
FOLDER=ptmk-copy # our folder on the second place is ptmk-copy-<number>
SECOND_KEY="$PTMK_ROOT/second-copy.key"
SECOND_WORK="$PTMK_ROOT/backups/second.part"

TMP=""
RUN_TMP=""
HINT=""
FAILED_AT=""
REASON=""
IN_BACKUP=""
IN_SECOND=""
SECOND_ATTACHED=""
HALF_COPY=""
SECOND_PID=""

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
say() { printf '%s\n' "$*"; }
log() { printf '\n==> %s\n' "$*"; }
warn() { printf 'ВНИМАНИЕ: %s\n' "$*" >&2; }
die() { FAILED_AT=""; REASON="$*"; printf '\nОШИБКА: %s\n' "$*" >&2; exit 1; }

# shellcheck disable=SC2317  # called by the trap
on_exit() {
  local rc=$?
  # "ptmk status" shows why the last nightly copy failed
  if [ "$rc" -ne 0 ] && [ -n "$IN_BACKUP" ]; then
    [ -z "$HALF_COPY" ] || rm -rf --one-file-system "$HALF_COPY"
    echo "${REASON:-неожиданная остановка, строка ${FAILED_AT:-?}}" > "$PTMK_ROOT/backup-error" 2>/dev/null || true
  fi
  if [ -n "$IN_SECOND" ]; then
    # still in the folder on the second place, HALF_COPY is a relative name
    [ -z "$HALF_COPY" ] || rm -rf --one-file-system "$HALF_COPY" 2>/dev/null || true
    [ "$rc" -eq 0 ] || echo "${REASON:-неожиданная остановка, строка ${FAILED_AT:-?}}" > "$PTMK_ROOT/second-error" 2>/dev/null || true
    rm -rf --one-file-system "$SECOND_WORK"
  fi
  [ -z "$SECOND_PID" ] || kill "$SECOND_PID" 2>/dev/null || true
  # the second place is mounted only while a command uses it
  [ -z "$SECOND_ATTACHED" ] || detach_second || true
  [ -z "$RUN_TMP" ] || rm -rf --one-file-system "$RUN_TMP"
  if [ -n "$TMP" ]; then
    umount "$TMP/peek" 2>/dev/null || true
    rm -rf --one-file-system "$TMP"
  fi
  # a command failed that no message covers: never stop without a word
  if [ "$rc" -ne 0 ] && [ -n "$FAILED_AT" ]; then
    printf '\nОШИБКА: неожиданная остановка, строка %s. Сфотографируйте экран и отправьте нам\n' "$FAILED_AT" >&2
  fi
  if [ "$rc" -ne 0 ] && [ -n "$HINT" ]; then printf '\n%s\n' "$HINT" >&2; fi
}
set -E
trap 'FAILED_AT=$LINENO' ERR
trap on_exit EXIT
trap 'exit 130' INT TERM HUP

# a path that does not exist yet: mv would put a second copy of the same second
# into the first one, and a rollback would take the wrong one
new_path() {
  local path="$1" n=2
  while [ -e "$path" ]; do path="$1-$n"; n=$((n + 1)); done
  printf '%s\n' "$path"
}

make_tmp() { [ -n "$TMP" ] || { TMP=$(mktemp -d /var/tmp/ptmk.XXXXXX); mkdir "$TMP/peek"; }; }

# ask <question>: the answer is in REPLY. Closed input stops the installer, it
# never counts as an answer.
ask() {
  REPLY=""
  if ! IFS= read -r -p "$1: " REPLY && [ -z "$REPLY" ]; then
    say ""
    die "ввод закончился, ответа нет. Запустите команду ещё раз"
  fi
  REPLY="${REPLY//$'\r'/}"
  REPLY="${REPLY#"${REPLY%%[![:space:]]*}"}"
  REPLY="${REPLY%"${REPLY##*[![:space:]]}"}"
}

ask_yes() {
  while true; do
    ask "$1 (да или yes / нет или no)"
    case "$REPLY" in
      да|Да|ДА|д|Д|yes|Yes|YES|y|Y) return 0 ;;
      нет|Нет|НЕТ|н|Н|no|No|NO|n|N) return 1 ;;
      *) say "  Ответьте «да» или «нет», можно латинскими буквами: yes, no." ;;
    esac
  done
}

need_root() { [ "$(id -u)" -eq 0 ] || die "запустите с sudo"; }

take_lock() {
  exec 9> "${PTMK_LOCK:-/run/ptmk-install.lock}"
  flock -n 9 && return 0
  say "Идёт копирование настроек, или установщик открыт в другом окне. Жду до 10 минут."
  flock -w "${1:-600}" 9 || die "установщик уже запущен в другом окне"
}

# read one KEY=value; the files are never executed
value() { [ ! -r "$1" ] || sed -n "s/^$2=//p" "$1" | tail -n 1; }
state() { value "$STATE_FILE" "$1"; }

# write stdin to a file so that a power cut leaves the old or the new file
write_file() {
  local file="$1" mode="${2:-600}" new="$1.ptmk-new"
  cat > "$new"
  chmod "$mode" "$new"
  sync "$new"
  mv -f "$new" "$file"
}

save_state() { # save_state KEY=value...; an empty value removes the key
  local kv text
  text=$(cat "$STATE_FILE" 2>/dev/null || true)
  for kv in "$@"; do
    text=$(grep -v "^${kv%%=*}=" <<<"$text" || true)
    [ -z "${kv#*=}" ] || text+=$'\n'"$kv"
  done
  { grep -v '^$' <<<"$text" || true; } | write_file "$STATE_FILE"
}

free_mb() { # free space on the file system that holds, or will hold, the path
  local path="$1"
  while [ ! -e "$path" ]; do path=$(dirname "$path"); done
  # only this column: the name of a network folder may contain spaces
  df -m --output=avail "$path" | awk 'NR==2 { print $1 }'
}

compose() { docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" "$@"; }
container_state() { docker inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || true; }

# ---------------------------------------------------------------------------
# the kit
# ---------------------------------------------------------------------------
# Every file must be listed and correct, and nothing else may be there. Only
# after that is anything from the kit read or used.
verify_kit() {
  log "Проверка набора (несколько минут)"
  [ -f "$KIT_DIR/SHA256SUMS" ] && [ -f "$KIT_DIR/kit.env" ] \
    || die "рядом нет файлов набора. Установка и обновление запускаются с USB-накопителя: sudo bash install.sh"
  # @ and + are in the names of licence texts and source archives
  if grep -qvE '^[0-9a-f]{64}  \./[A-Za-z0-9@+._/-]+$' "$KIT_DIR/SHA256SUMS" || grep -qF '..' "$KIT_DIR/SHA256SUMS"; then
    die "список контрольных сумм испорчен. Скопируйте набор на накопитель заново"
  fi
  local extra
  extra=$(cd "$KIT_DIR" && comm -13 \
    <(cut -c67- SHA256SUMS | LC_ALL=C sort) \
    <(find . ! -type d ! -path ./SHA256SUMS | LC_ALL=C sort) | head -n 5)
  [ -z "$extra" ] || die "в наборе есть лишние файлы, их не должно быть:
$extra
Скопируйте набор на накопитель заново"
  ( cd "$KIT_DIR" && sha256sum -c --quiet --strict SHA256SUMS ) \
    || die "файлы набора повреждены или изменены. Скопируйте набор на накопитель заново"
  say "  файлы целы. Контрольный код набора: $(sha256sum < "$KIT_DIR/SHA256SUMS" | cut -c1-16)"

  IMAGE=$(value "$KIT_DIR/kit.env" IMAGE)
  IMAGE_MB=$(value "$KIT_DIR/kit.env" IMAGE_MB)
  KIT_BUILT_AT=$(value "$KIT_DIR/kit.env" BUILT_AT)
  [[ "$IMAGE" =~ ^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+$ ]] || die "в kit.env неверное имя образа"
  [[ "$IMAGE" != *:latest ]] || die "в наборе не указана точная версия образа"
  [[ "$IMAGE_MB" =~ ^[0-9]+$ ]] || die "в kit.env нет размера образа"
  [[ "$KIT_BUILT_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$ ]] || die "в kit.env нет даты сборки"
  IMAGE_SUM=$(sed -n 's#  \./image\.tar$##p' "$KIT_DIR/SHA256SUMS")
}

# ---------------------------------------------------------------------------
# checks of the computer
# ---------------------------------------------------------------------------
check_computer() {
  log "Проверка компьютера"
  [ "$(uname -m)" = x86_64 ] || die "нужен 64-разрядный процессор Intel или AMD, а здесь $(uname -m)"
  [ -d /run/systemd/system ] || die "нужна обычная установка Linux со службой systemd"

  local name
  # shellcheck disable=SC1091
  TARGET=$(. /etc/os-release; echo "${ID:-}-${VERSION_ID:-}")
  # shellcheck disable=SC1091
  name=$(. /etc/os-release; echo "${PRETTY_NAME:-неизвестная система}")
  case "$TARGET" in
    debian-12|debian-13|ubuntu-24.04) ;;
    *) die "набор работает только на Debian 12, Debian 13 и Ubuntu 24.04, а здесь: $name" ;;
  esac
  [ -d "$KIT_DIR/docker/$TARGET" ] || die "в этом наборе нет пакетов для $name, нужен другой набор"
  say "  система: $name"

  local cpuinfo="${PTMK_CPUINFO:-/proc/cpuinfo}"
  grep -qw avx "$cpuinfo" || die "у процессора нет команд AVX. Система на нём не заработает, нужен другой компьютер"
  grep -qw avx2 "$cpuinfo" || warn "у процессора нет команд AVX2, камер получится немного"

  # Linux shows less than is installed: 8 GB look like 7.5 to 7.8
  local mem_mb
  mem_mb=$(awk '/^MemTotal:/ { print int($2 / 1024) }' "${PTMK_MEMINFO:-/proc/meminfo}")
  if [ "$mem_mb" -lt 7000 ]; then
    die "мало памяти: $mem_mb МБ. Нужно не меньше 8 ГБ, для 8 камер и больше 16 ГБ"
  elif [ "$mem_mb" -lt 14000 ]; then
    warn "памяти меньше 16 ГБ, этого хватит не больше чем на 4-6 камер"
  fi
  MEM_MB=$mem_mb
}

check_space() {
  local free need
  image_ready && need=1024 || need=$(( IMAGE_MB + IMAGE_MB / 10 + 2048 ))
  free=$(free_mb /var/lib/containerd)
  [ "$free" -ge "$need" ] || die "на системном диске свободно $free МБ, а нужно $need МБ"
}

check_ports() {
  [ "$(container_state)" != running ] || return 0
  local spec proto port
  for spec in tcp:8971 tcp:8555 udp:8555; do
    proto="${spec%%:*}" port="${spec##*:}"
    if ss -H -ln 2>/dev/null | awk -v pr="$proto" -v p=":$port\$" '$1 == pr && $5 ~ p { f=1 } END { exit !f }'; then
      die "порт $port/$proto занят другой программой. Нужен компьютер только для этой системы"
    fi
  done
}

local_time() { TZ='<+05>-5' date "$@"; }

set_time_from_answer() {
  local epoch
  while true; do
    ask "Введите дату и время Ашхабада цифрами, например 2027-01-31 14:05"
    epoch=""
    if [[ "$REPLY" =~ ^20[0-9]{2}-[0-9]{2}-[0-9]{2}\ [0-9]{1,2}:[0-9]{2}$ ]]; then
      epoch=$(TZ='<+05>-5' date -d "$REPLY" +%s 2>/dev/null) || epoch=""
    fi
    [ -n "$epoch" ] || { say "  Не понял. Нужен вид ГГГГ-ММ-ДД ЧЧ:ММ."; continue; }
    [ "$epoch" -ge "$(date -d "$KIT_BUILT_AT" +%s)" ] || { say "  Эта дата раньше, чем собран набор."; continue; }
    date -s "@$epoch" >/dev/null || die "не смог установить время"
    hwclock --systohc 2>/dev/null || warn "время не записано в часы компьютера, проверьте его в BIOS"
    return 0
  done
}

check_clock() {
  log "Дата и время"
  if [ "$(timedatectl show -p Timezone --value 2>/dev/null)" != "$SERVER_TZ" ]; then
    timedatectl set-timezone "$SERVER_TZ" 2>/dev/null || warn "не смог установить часовой пояс $SERVER_TZ"
  fi
  if [ "$(date +%s)" -lt "$(date -d "$KIT_BUILT_AT" +%s)" ]; then
    say "  Часы компьютера отстают: $(local_time '+%d.%m.%Y %H:%M')."
    set_time_from_answer
  fi
  say "  От часов зависит время на записях. Сравните с телефоном."
  until ask_yes "Сейчас в Ашхабаде $(local_time '+%d.%m.%Y %H:%M'), верно?"; do set_time_from_answer; done
}

# the server's address in the local network, for the browser and for WebRTC
choose_address() {
  log "Адрес в сети"
  local list count old
  list=$(ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|veth|virbr|tun|tap|wg)/ {
    split($4, a, "/"); print a[1] "\t" $2 "\t" (/ dynamic /? "временный" : "постоянный") }')
  [ -n "$list" ] || die "у компьютера нет адреса в сети. Подключите кабель к роутеру и запустите ещё раз"
  old=$(state ADDRESS)
  count=$(wc -l <<<"$list")
  if [ -n "$old" ] && grep -qxF "$old" <<<"$(cut -f1 <<<"$list")"; then
    list=$(awk -F'\t' -v a="$old" '$1 == a' <<<"$list")
  elif [ "$count" -gt 1 ]; then
    say "У компьютера несколько адресов:"
    awk -F'\t' '{ printf "  %d) %s (%s)\n", NR, $1, $2 }' <<<"$list"
    until ask "Номер адреса, по которому будут открывать систему" && [[ "$REPLY" =~ ^[0-9]$ ]] \
      && [ "$REPLY" -ge 1 ] && [ "$REPLY" -le "$count" ]; do :; done
    list=$(sed -n "${REPLY}p" <<<"$list")
  fi
  ADDRESS=$(cut -f1 <<<"$list")
  say "  адрес: $ADDRESS"
  if [ "$(cut -f3 <<<"$list")" = временный ]; then
    warn "адрес выдал роутер, и он может смениться. Закрепите его в роутере (памятка, «Постоянный адрес»)"
  fi
}

# put the address into config.yml; the file keeps its owner, the services in
# the container do not run as root
apply_address() {
  local file="$CONFIG_DIR/config.yml" new="$CONFIG_DIR/config.yml.ptmk-new"
  if grep -qE "(PTMK_ADDRESS|([0-9]{1,3}\.){3}[0-9]{1,3}):8555" "$file"; then
    cp -p "$file" "$new"
    sed -E "s/(PTMK_ADDRESS|([0-9]{1,3}\.){3}[0-9]{1,3}):8555/$ADDRESS:8555/g" "$file" > "$new"
    sync "$new"
    mv -f "$new" "$file"
  else
    warn "в config.yml нет адреса для WebRTC, разговор через камеру может не работать"
  fi
  save_state "ADDRESS=$ADDRESS"
}

# ---------------------------------------------------------------------------
# archive disk: when in doubt, refuse
# ---------------------------------------------------------------------------
disks_under() { lsblk -nrspo NAME,TYPE "$1" 2>/dev/null | awk -F'[ \t]' '$2 == "disk" { print $1 }'; }

# disks that hold the running system, swap or the kit
find_protected_disks() {
  local path src found
  PROTECTED=""
  for path in / /boot /boot/efi /usr /var /home /opt "$KIT_DIR"; do
    [ -e "$path" ] || continue
    src=$(findmnt -nvo SOURCE --target "$path" | head -n 1) || src=""
    case "$src" in
      /dev/*)
        found=$(disks_under "$src") || found=""
        [ -n "$found" ] || die "не смог определить, на каком диске лежит $path ($src). Диски не трогаю"
        PROTECTED+="$found"$'\n'
        ;;
      *) [ "$path" != / ] || die "не смог определить системный диск ($src). Диски не трогаю" ;;
    esac
  done
  while read -r src; do
    found=$(disks_under "$src") || found=""
    [ -n "$found" ] || die "не смог определить диск области подкачки ($src). Диски не трогаю"
    PROTECTED+="$found"$'\n'
  done < <(awk 'NR > 1 && $1 ~ /^\/dev\// { print $1 }' "${PTMK_SWAPS:-/proc/swaps}")
}

# is a sample of the device all zeros? 0 yes, 1 no, 2 cannot be read
is_blank() {
  local bytes offset
  bytes=$(lsblk -bdnro SIZE "$1")
  for offset in 0 $((bytes / 4)) $((bytes / 2)) $((bytes * 3 / 4)) $((bytes - 1048576)); do
    [ "$offset" -ge 0 ] || offset=0
    dd if="$1" of="$TMP/sample" bs=1M count=1 skip="$offset" iflag=skip_bytes status=none 2>/dev/null || return 2
    [ -s "$TMP/sample" ] || return 2
    [ "$(tr -d '\0' < "$TMP/sample" | wc -c)" -eq 0 ] || return 1
  done
}

# nobody else uses the device: the kernel grants exclusive access
is_free() { perl -e 'use Fcntl; sysopen(my $f, $ARGV[0], O_RDONLY | O_EXCL) or exit 1' "$1"; }

# show what is on a file system, without changing a byte on it
peek() { # peek <device> <type>; result in PEEK, OLD_ARCHIVE, HAS_SECOND
  local opts=ro names
  case "$2" in
    ext3|ext4) opts=ro,noload ;;
    xfs) opts=ro,norecovery ;;
    btrfs) opts=ro,rescue=nologreplay ;;
  esac
  PEEK="$2"
  if ! mount -t "$2" -o "$opts" "$1" "$TMP/peek" 2>/dev/null; then
    PEEK+=", открыть не удалось"
    return 0
  fi
  names=$(find "$TMP/peek" -mindepth 1 -maxdepth 1 ! -name lost+found -printf '%f\n' 2>/dev/null | LC_ALL=C sort | head -n 6 | paste -sd ',' | sed 's/,/, /g')
  PEEK+=", занято $(df -Ph "$TMP/peek" | awk 'NR==2 { print $3 }'), внутри: ${names:-ничего}"
  if [ "$2" = ext4 ] && [ -f "$TMP/peek/.ptmk-archive" ]; then OLD_ARCHIVE=yes; fi
  if compgen -G "$TMP/peek/$FOLDER-*/.ptmk-second" >/dev/null; then HAS_SECOND=yes; fi
  umount "$TMP/peek" || die "не смог отключить $1 после просмотра"
}

disk_id() { lsblk -bdnro SIZE,MODEL,SERIAL,WWN "$1"; }

# inspect_disk <dev>: REFUSE says why the disk must not be used (empty: usable),
# CONTENT what is on it, OLD_ARCHIVE whether it is our own archive
inspect_disk() {
  local dev="$1" node type sigs sig parttype blank types mounts size nodes
  REFUSE="" CONTENT="" OLD_ARCHIVE=no HAS_SECOND=""
  # each answer is collected first: a check that fails must never look like "no"
  if ! types=$(lsblk -nro TYPE "$dev") || ! mounts=$(lsblk -nro MOUNTPOINTS "$dev") \
    || ! size=$(lsblk -bdnro SIZE "$dev") || ! nodes=$(lsblk -nrpo NAME "$dev") || [ -z "$nodes" ]; then
    REFUSE="не читается"; return
  fi
  [ "$(head -n 1 <<<"$types")" = disk ] || { REFUSE="это не целый диск"; return; }
  if grep -qxF "$dev" <<<"$PROTECTED"; then REFUSE="на нём система, область подкачки или этот набор"; return; fi
  if grep -qvxE 'disk|part' <<<"$types"; then REFUSE="входит в RAID, LVM или зашифрован"; return; fi
  if grep -q '[^[:space:]]' <<<"$mounts"; then REFUSE="подключён, им кто-то пользуется"; return; fi
  [ "$(lsblk -dnro RO "$dev")" = 0 ] || { REFUSE="только для чтения"; return; }
  [ "$(lsblk -dnro RM "$dev")" = 0 ] || { REFUSE="съёмный накопитель"; return; }
  [ "$size" -ge 100000000000 ] || { REFUSE="меньше 100 ГБ"; return; }

  while read -r node; do
    is_free "$node" || { REFUSE="занят системой"; return; }
    sigs=$(wipefs --no-act --noheadings --output TYPE "$node" 2>/dev/null) || { REFUSE="не читается"; return; }
    sigs=$(sort -u <<<"$sigs" | grep -vxE 'gpt|dos|PMBR|' || true)
    if [ -z "$sigs" ]; then
      parttype=$(lsblk -dnro PARTTYPE "$node")
      case "$parttype" in
        e3c9e316-0b5c-4db8-817d-f92df00215ae|21686148-6449-6e6f-744e-656564454649|0x5|0xf) continue ;;
      esac
      # a disk with partitions has its table here, the partitions are checked
      [ "$node" != "$dev" ] || [ "$node" = "$nodes" ] || continue
      blank=0; is_blank "$node" || blank=$?
      [ "$blank" -ne 2 ] || { REFUSE="не читается, возможно неисправен"; return; }
      if [ "$blank" -eq 1 ] && [ "$(cat "$PENDING_FORMAT" 2>/dev/null)" != "$(disk_id "$dev")" ]; then
        REFUSE="на нём данные неизвестного вида, возможно зашифрованные"; return
      fi
      continue
    fi
    while read -r sig; do
      case "$sig" in
        ext2|ext3|ext4|xfs|btrfs|ntfs|vfat|exfat) type="$sig" ;;
        *) REFUSE="на нём особые данные ($sig): RAID, LVM, шифрование или другое"; return ;;
      esac
    done <<<"$sigs"
    [ "$(wc -l <<<"$sigs")" -eq 1 ] || { REFUSE="на нём следы нескольких файловых систем"; return; }
    peek "$node" "$type"
    # perhaps the only copy that is left; an old archive is never used for it
    [ -z "$HAS_SECOND" ] || { REFUSE="на нём вторая копия настроек"; return; }
    CONTENT+="      $node: $PEEK"$'\n'
  done <<<"$nodes"
  # our archive is always a whole disk without partitions
  [ "$nodes" = "$dev" ] || OLD_ARCHIVE=no
}

describe_disk() { # one line: name, size, model, serial number, connection
  local model serial tran
  model=$(lsblk -dno MODEL "$1" | sed 's/  *$//')
  serial=$(lsblk -dno SERIAL "$1" | tr -d ' ')
  tran=$(lsblk -dno TRAN "$1" | tr -d ' ')
  printf '%s, %s, %s, серийный номер %s%s' "$1" "$(lsblk -dno SIZE "$1" | tr -d ' ')" \
    "${model:-модель неизвестна}" "${serial:-неизвестен}" "${tran:+, $tran}"
}

choose_archive_disk() {
  log "Диск для записей"
  if mountpoint -q "$PTMK_ARCHIVE"; then
    [ -f "$PTMK_ARCHIVE/.ptmk-archive" ] \
      || die "к $PTMK_ARCHIVE подключён посторонний диск. Отключите его: sudo umount $PTMK_ARCHIVE"
    [ -z "$(state INSTALLED_IMAGE)" ] || return 0
    say "  Уже подключён: $(describe_disk "$(findmnt -nvo SOURCE --mountpoint "$PTMK_ARCHIVE")")"
    if ask_yes "Оставить этот диск?"; then return 0; fi
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    umount "$PTMK_ARCHIVE" || die "диск занят. Перезагрузите компьютер (sudo reboot) и запустите установку ещё раз"
  fi
  if [ -e "$PTMK_ARCHIVE" ] && [ -n "$(ls -A "$PTMK_ARCHIVE")" ]; then
    die "папка $PTMK_ARCHIVE на системном диске не пуста, там могут быть записи. Позвоните в поддержку"
  fi

  make_tmp
  find_protected_disks
  local dev count answer id
  while true; do
    say "Записи хранятся на отдельном диске. Диски этого компьютера:"
    local usable=()
    count=0
    while read -r dev; do
      inspect_disk "$dev"
      if [ -n "$REFUSE" ]; then
        say ""
        say "  --  $(describe_disk "$dev")"
        say "      НЕЛЬЗЯ: $REFUSE"
      else
        count=$((count + 1))
        usable+=("$dev")
        say ""
        say "  $count)  $(describe_disk "$dev")"
        if [ "$OLD_ARCHIVE" = yes ]; then say "      АРХИВ прошлой установки palantirtmk, записи можно сохранить"; fi
        if [ -n "$CONTENT" ]; then printf '%s' "$CONTENT"; else say "      пустой"; fi
      fi
    done < <(lsblk -dnrpo NAME,TYPE | awk '$2 == "disk" { print $1 }')
    say ""
    [ "$count" -gt 0 ] || die "нет подходящего диска. Подключите отдельный диск от 100 ГБ (лучше новый) и запустите ещё раз"

    ask "Номер диска для записей"
    answer="$REPLY"
    if ! [[ "$answer" =~ ^[0-9]{1,2}$ ]] || [ "$((10#$answer))" -lt 1 ] || [ "$((10#$answer))" -gt "$count" ]; then
      say "  Нужен номер от 1 до $count."
      continue
    fi
    dev="${usable[$((10#$answer - 1))]}"
    id=$(disk_id "$dev")
    inspect_disk "$dev"
    [ -z "$REFUSE" ] || { warn "$dev: $REFUSE"; continue; }

    if [ "$OLD_ARCHIVE" = yes ] && ask_yes "Взять диск вместе с записями, ничего не стирая?"; then
      mount_archive_disk "$dev"
      return 0
    fi
    say ""
    say "  ВСЁ на этом диске будет стёрто без возврата:"
    if [ "$OLD_ARCHIVE" = yes ]; then say "  записи, копии настроек и прежний журнал действий."; fi
    say "  $(describe_disk "$dev")"
    if [ -n "$CONTENT" ]; then printf '%s' "$CONTENT"; else say "      пустой"; fi
    ask "Чтобы стереть, введите большими буквами ERASE или СТЕРЕТЬ. Что-то другое: вернуться к списку"
    case "$REPLY" in ERASE|СТЕРЕТЬ) ;; *) say "  Ничего не стёрто."; continue ;; esac

    # the same disk, still unused, right before the write
    inspect_disk "$dev"
    [ "$(disk_id "$dev")" = "$id" ] && [ -z "$REFUSE" ] || die "диск $dev изменился, пока вы отвечали. Ничего не стёрто, запустите ещё раз"
    format_archive_disk "$dev"
    mount_archive_disk "$dev"
    return 0
  done
}

format_archive_disk() {
  local dev="$1" node
  log "Подготовка диска $dev"
  disk_id "$dev" | write_file "$PENDING_FORMAT"
  while read -r node; do
    wipefs -a -q "$node" || die "не смог очистить $node, диск занят или неисправен"
  done < <(lsblk -nrpo NAME "$dev" | tac)
  blockdev --rereadpt "$dev" 2>/dev/null || true
  udevadm settle 2>/dev/null || true
  # one -F: no question about a whole disk, but a disk in use is still refused
  mkfs.ext4 -q -F -L PTMK-ARCHIVE -m 0 "$dev" || die "не смог подготовить $dev, диск занят или неисправен"
  udevadm settle 2>/dev/null || true
}

edit_fstab() { # edit_fstab [new line]: replace our line, keep the rest
  local mode
  mode=$(stat -c %a /etc/fstab 2>/dev/null || echo 644)
  { awk -v m="$PTMK_ARCHIVE" '$2 != m || /^[ \t]*#/' /etc/fstab 2>/dev/null || true
    [ -z "${1:-}" ] || printf '%s\n' "$1"; } | write_file /etc/fstab "$mode"
  systemctl daemon-reload 2>/dev/null || true
}

mount_archive_disk() {
  local dev="$1" uuid
  uuid=$(blkid -p -s UUID -o value "$dev") && [ -n "$uuid" ] || die "не нашёл метку диска $dev"
  mkdir -p "$PTMK_ARCHIVE"
  # nofail: the computer starts without the disk; the guard keeps the system off
  edit_fstab "UUID=$uuid $PTMK_ARCHIVE ext4 nofail,noatime,x-systemd.device-timeout=90 0 2"
  mount "$PTMK_ARCHIVE" || die "не смог подключить $dev"
  [ "$(findmnt -nro MAJ:MIN --mountpoint "$PTMK_ARCHIVE" | tr -d ' ')" = "$(lsblk -dnro MAJ:MIN "$dev" | tr -d ' ')" ] \
    || die "к $PTMK_ARCHIVE подключён не тот диск, который вы выбрали"
  chmod 700 "$PTMK_ARCHIVE"
  mkdir -p "$PTMK_ARCHIVE/recordings"
  echo "$uuid" | write_file "$PTMK_ARCHIVE/.ptmk-archive"
  rm -f "$PENDING_FORMAT"
  say "  диск $dev подключён для записей"
}

# ---------------------------------------------------------------------------
# docker
# ---------------------------------------------------------------------------
installed() { [[ "$(dpkg-query -W -f '${Status}' "$1" 2>/dev/null)" = *'ok installed' ]]; }
docker_works() { docker info >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; }

install_docker() {
  log "Docker"
  if installed docker-ce; then
    systemctl enable --now docker.service >/dev/null 2>&1 || true
    if docker_works; then say "  уже установлен"; return 0; fi
  elif command -v docker >/dev/null 2>&1; then
    die "на компьютере чужой Docker ($(command -v docker)). Нужна чистая система"
  fi

  say "  устанавливаю пакеты из набора, это одна-две минуты"
  make_tmp
  # apt reads only the kit; a path without spaces, readable for apt
  rm -rf "$TMP/apt"
  mkdir -p "$TMP/apt/lists/partial" "$TMP/apt/cache/archives/partial"
  cp -R "$KIT_DIR/docker/$TARGET" "$TMP/apt/repo"
  echo "deb [trusted=yes] file:$TMP/apt/repo ./" > "$TMP/apt/sources.list"
  local opts=(-y -q --no-install-recommends --no-remove
    -o "Dir::Etc::sourcelist=$TMP/apt/sources.list" -o Dir::Etc::sourceparts=/dev/null
    -o "Dir::State::lists=$TMP/apt/lists" -o "Dir::Cache=$TMP/apt/cache"
    -o APT::Sandbox::User=root -o DPkg::Lock::Timeout=600)
  local want=() pkg
  mapfile -t want < "$KIT_DIR/docker/$TARGET/VERSIONS.txt"
  for pkg in apparmor e2fsprogs iproute2 tzdata; do
    installed "$pkg" || want+=("$pkg")
  done
  (
    umask 022
    export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
    dpkg --configure -a
    apt-get "${opts[@]}" update
    apt-get "${opts[@]}" install "${want[@]}"
  ) > "$TMP/apt.log" 2>&1 || { tail -n 20 "$TMP/apt.log" >&2; die "Docker не установился"; }
  systemctl enable --now docker.service >/dev/null 2>&1 || true
  docker_works || die "Docker установлен, но не работает. Подробности: sudo journalctl -u docker"
  say "  установлен $(docker version -f '{{.Server.Version}}')"
}

# The image is ready if it was loaded completely from exactly this file.
image_ready() {
  [ "$(cat "$PTMK_ROOT/images/${IMAGE//[\/:]/_}" 2>/dev/null)" = "$IMAGE_SUM" ] \
    && docker image inspect "$IMAGE" >/dev/null 2>&1
}

load_image() {
  local mark="$PTMK_ROOT/images/${IMAGE//[\/:]/_}"
  if image_ready; then return 0; fi
  if [ -f "$mark" ] && [ "$(cat "$mark")" != "$IMAGE_SUM" ]; then
    die "версия ${IMAGE#*:} уже установлена, но с другим содержимым. Попросите набор с новым номером версии"
  fi
  log "Загрузка программы, это 5-15 минут"
  docker load -q -i "$KIT_DIR/image.tar" || die "программа не загрузилась"
  docker image inspect "$IMAGE" >/dev/null 2>&1 || die "в наборе нет образа $IMAGE"
  mkdir -p "$PTMK_ROOT/images"
  echo "$IMAGE_SUM" | write_file "$mark"
}

# ---------------------------------------------------------------------------
# settings: copies, checks, restore
# ---------------------------------------------------------------------------
# settings_tool <image> <docker options...> -- <arguments>: settings.py of this
# kit, run by the Python of the image
settings_tool() {
  local image="$1" opts=()
  shift
  while [ "$1" != -- ]; do opts+=("$1"); shift; done
  shift
  docker run --rm -i --network none --memory 512m --cpu-shares 128 --entrypoint python3 \
    "${opts[@]}" "$image" - "$@" < "$SCRIPT_DIR/settings.py"
}

# LOG of a settings folder: none, damaged, <last number>:<hash>:<schema> or
# unknown when the check itself could not run (Docker does not answer)
log_of() { # log_of <config folder> <image>
  local out rc=0
  out=$(settings_tool "$2" -v "$1:/check" -- check /check 2>/dev/null) || rc=$?
  out=$(sed -n 's/^LOG=//p' <<<"$out")
  if [ -n "$out" ]; then
    printf '%s\n' "$out"
  elif [ "$rc" -eq 0 ]; then
    printf 'none\n'
  else
    printf 'unknown\n'
  fi
}

# does the action log in this folder continue the other one? (log_of <...>)
log_knows() { # log_knows <config folder> <image> <LOG of the other>
  [ -n "$(settings_tool "$2" -v "$1:/check" -- knows /check "$3" 2>/dev/null || true)" ]
}

log_empty() { case "$1" in none|0:*) return 0 ;; esac; return 1; }

# The action log is kept for ever: settings that go back in time must not take
# it with them. keep_newest_log <other config folder> <config folder that will be
# used> <image> <other|used>: the last word decides between two logs of which
# neither continues the other; the other one is kept beside it, in
# action_log.other-<time>. Nothing is deleted from the first folder.
keep_newest_log() {
  local other="$1" used="$2" image="$3" prefer="$4" a b beside
  a=$(log_of "$other" "$image")
  b=$(log_of "$used" "$image")
  # inside the installer the check is verified working before this point, so
  # "unknown" (Docker hiccup) reads as "damaged": never change a log on a guess
  [ "$a" != unknown ] || a=damaged
  [ "$b" != unknown ] || b=damaged
  # a damaged file is a log too; the program puts it aside and says so
  if log_empty "$a"; then return 0; fi
  if ! log_empty "$b"; then
    if [ "$b" != damaged ] && [ "$a" != damaged ] && log_knows "$other" "$image" "$b"; then
      :
    elif [ "$a" != damaged ] && [ "$b" != damaged ] && log_knows "$used" "$image" "$a"; then
      return 0
    else
      if [ "$a" = damaged ] && [ "$b" != damaged ]; then
        # the present log is damaged, the other one is good: the good one stays
        # live, the damaged one is kept beside it, never over it
        warn "нынешний журнал действий повреждён, целый журнал оставлен. Повреждённый сохранён рядом, сообщите в поддержку"
        beside=$(new_path "$used/action_log.damaged-$(date +%Y%m%d-%H%M%S)")
        cp -a "$other/action_log" "$beside" || die "журнал действий не скопировался"
        return 0
      fi
      warn "есть два журнала действий, и ни один не продолжает другой. Оба сохранены, сообщите в поддержку"
      beside=$(new_path "$used/action_log.other-$(date +%Y%m%d-%H%M%S)")
      if [ "$b" = damaged ] && [ "$a" != damaged ]; then
        # the other log is damaged, the present one is good: never the damaged one over it
        mv -T "$used/action_log" "$beside" || die "журнал действий не скопировался"
      elif [ "$prefer" = used ]; then
        cp -a "$other/action_log" "$beside" || die "журнал действий не скопировался"
        return 0
      else
        mv -T "$used/action_log" "$beside" || die "журнал действий не скопировался"
      fi
    fi
  fi
  rm -rf "$used/action_log"
  cp -a "$other/action_log" "$used/action_log"
  diff -r "$other/action_log" "$used/action_log" >/dev/null || die "журнал действий не скопировался"
  sync
}

# unpack_settings <folder with config.tgz> <new folder> <image>: unpack and
# prove that the copy is complete and the database is sound
unpack_settings() {
  local from="$1" to="$2" image="$3"
  rm -rf "$to"
  mkdir -p "$to"
  ( cd "$from" && sha256sum -c --quiet --strict config.sha256 ) 2>/dev/null || return 1
  tar -xzpf "$from/config.tgz" -C "$to" || return 1
  [ -s "$to/config/config.yml" ] || return 1
  COPY_LOG=$(settings_tool "$image" -v "$to/config:/check" -- check /check 2>/dev/null) || return 1
  COPY_LOG=$(sed -n 's/^LOG=//p' <<<"$COPY_LOG")
}

# finish_copy <folder.part>: it holds config.tgz; add the rest and check it
finish_copy() {
  local part="$1" image
  image=$(value "$ENV_FILE" PTMK_IMAGE)
  ( cd "$part" && sha256sum config.tgz > config.sha256 ) || return 1
  cp "$COMPOSE_FILE" "$ENV_FILE" "$part/" || return 1
  unpack_settings "$part" "$part/check" "$image" || return 1
  rm -rf "$part/check"
  if [ "$COPY_LOG" = damaged ]; then
    # the copy stays, but nobody must wonder whether the log in it is whole
    printf '%s\n' "the action log in this copy is damaged; it was copied as it is" \
      > "$part/action-log.damaged.txt" || return 1
  fi
  printf 'IMAGE=%s\nKIT_BUILT_AT=%s\nCREATED=%s\nLOG=%s\n' \
    "$image" "$(state RUNNING_BUILT_AT)" "$(date +%s)" "$COPY_LOG" > "$part/info.env" || return 1
  find "$part" -type f -exec chmod 600 {} + || return 1
  # only this file system: a dead network folder must not hold up the copy
  sync -f "$part"
}

stop_system() {
  systemctl stop ptmk.service 2>/dev/null || true
  if [ "$(container_state)" = running ]; then docker stop -t 60 "$CONTAINER" >/dev/null; fi
  [ "$(container_state)" != running ] || die "система не остановилась"
}

# copy_settings <name>: a checked copy in backups/<name>, BACKUP is its path.
# The system must be stopped, a running database cannot be copied safely.
copy_settings() {
  local part="$PTMK_ROOT/backups/$1.part" size
  BACKUP=$(new_path "$PTMK_ROOT/backups/$1")
  size=$(du -sm "$CONFIG_DIR" | cut -f1)
  [ "$(free_mb "$PTMK_ROOT")" -ge $((size * 3 + 200)) ] || { warn "мало места для копии настроек"; return 1; }
  rm -rf "$part"
  mkdir -p "$part"
  # the reserve is random data that the program makes again
  tar -czpf "$part/config.tgz" --exclude=config/action_log/reserve.bin --exclude=config/.settings-copies.json -C "$PTMK_ROOT" config || return 1
  finish_copy "$part" || { warn "копия настроек не прошла проверку, база данных может быть повреждена"; return 1; }
  mv -T "$part" "$BACKUP"
}

# ---------------------------------------------------------------------------
# copies on the archive disk, for the day when the system disk dies
# ---------------------------------------------------------------------------
archive_ready() { mountpoint -q "$PTMK_ARCHIVE" && [ -f "$PTMK_ARCHIVE/.ptmk-archive" ]; }

# names of the copies, oldest first; the names begin with the time
copies() { # copies <folder> [pattern]
  [ -d "$1" ] || return 0
  find "$1" -mindepth 1 -maxdepth 1 -type d ! -name '*.part' -name "${2:-*}" -printf '%f\n' | LC_ALL=C sort
}

intact() { ( cd "$1" && sha256sum -c --quiet --strict config.sha256 ) >/dev/null 2>&1; }

newest_good() { # newest_good <folder>: name of the newest copy that is still whole
  local name
  while read -r name; do
    if intact "$1/$name"; then printf '%s\n' "$name"; return 0; fi
  done < <(copies "$1" | tac)
}

# The archive disk is meant to be nearly full of recordings. Two GB stay free,
# the program deletes old recordings before it needs them.
archive_has_room() { [ "$(free_mb "$PTMK_ARCHIVE")" -ge $(($1 + 2048)) ]; }

# copy the checked copy in $BACKUP to the archive disk
copy_to_archive() {
  local part target
  archive_ready || return 1
  archive_has_room "$(du -sm "$BACKUP" | cut -f1)" || return 1
  mkdir -p "$SETTINGS_ON_ARCHIVE"
  target=$(new_path "$SETTINGS_ON_ARCHIVE/$(basename "$BACKUP")")
  part="$target.part"
  rm -rf "$part"
  cp -R "$BACKUP" "$part" && sync -f "$part" && cmp -s "$BACKUP/config.tgz" "$part/config.tgz" || return 1
  mv -T "$part" "$target"
}

# Drop old nightly copies, but never the only copy of entries of the action log:
# a copy whose log is not continued by the present one is renamed and stays.
# The newest copy that is whole stays too, even if newer ones are damaged.
# drop_nightly <folder> <how many to keep>
drop_nightly() {
  local folder="$1" name log good
  [ "$(copies "$folder" '*-nightly*' | wc -l)" -gt "$2" ] || return 0
  good=$(newest_good "$folder")
  while read -r name; do
    [ "$name" != "$good" ] || continue
    log=$(value "$folder/$name/info.env" LOG)
    if [ "$log" = none ] || { [ -n "$log" ] && [ "$log" != damaged ] \
      && log_knows "$CONFIG_DIR" "$(value "$ENV_FILE" PTMK_IMAGE)" "$log"; }; then
      rm -rf --one-file-system "${folder:?}/$name"
    else
      mv -T "$folder/$name" "$(new_path "$folder/${name%-nightly*}-kept")"
    fi
  done < <(copies "$folder" '*-nightly*' | head -n "-$2")
}

# build_copy <new folder.part>: a checked copy while the system is recording
build_copy() {
  local part="$1" image
  image=$(value "$ENV_FILE" PTMK_IMAGE)
  mkdir -p "$part/snapshot" || die "диск не принимает файлы"
  docker rm -f ptmk-copy >/dev/null 2>&1 || true
  settings_tool "$image" --name ptmk-copy -v "$CONFIG_DIR:/from" -v "$part/snapshot:/to" -- snapshot /from /to/config >/dev/null \
    || die "копия не получилась, база данных может быть повреждена"
  tar -czpf "$part/config.tgz" -C "$part/snapshot" config || die "копия не записалась"
  rm -rf "$part/snapshot"
  finish_copy "$part" || die "копия не прошла проверку"
}

nightly_copy() {
  local size part keep name
  IN_BACKUP=yes
  archive_ready || die "диск записей не подключён"
  mkdir -p "$SETTINGS_ON_ARCHIVE"
  find "$SETTINGS_ON_ARCHIVE" -mindepth 1 -maxdepth 1 -name '*.part' -exec rm -rf --one-file-system {} +
  # needed for a moment: the copy, its archive and the unpacked check
  size=$(( $(du -sm "$CONFIG_DIR" 2>/dev/null | cut -f1) * 3 ))
  keep=$((KEEP_NIGHTLY - 1))
  while ! archive_has_room "$size"; do
    [ "$keep" -ge 1 ] || die "на диске записей мало места для копии, нужно $((size + 2048)) МБ"
    drop_nightly "$SETTINGS_ON_ARCHIVE" "$keep"
    keep=$((keep - 1))
  done
  name=$(new_path "$SETTINGS_ON_ARCHIVE/$(date +%Y%m%d-%H%M%S)-nightly")
  part="$name.part"
  HALF_COPY="$part"
  build_copy "$part"
  mv -T "$part" "$name" || die "копия не записалась"
  sync -f "$SETTINGS_ON_ARCHIVE"
  drop_nightly "$SETTINGS_ON_ARCHIVE" "$KEEP_NIGHTLY"
  rm -f "$PTMK_ROOT/backup-error"
  say "  Копия настроек, пользователей и журнала действий: $name"
}

cmd_backup() { # cmd_backup [archive: yes|no]
  need_root
  take_lock 7200
  [ -f "$CONFIG_DIR/config.yml" ] && [ -f "$ENV_FILE" ] || die "система не установлена"
  run_copies "${1:-yes}"
  [ -z "$COPIES_FAILED" ] || die "копия не получилась: $COPIES_FAILED. Причина выше, на запись видео это не влияет"
}

# run by ptmk-backup.timer: only the places without a finished copy since the
# last 03:30. After a failure the service tries again every 15 minutes, so a
# stick that was put back gets its copy the same day.
cmd_nightly() {
  local due created last archive=yes second=no
  need_root
  due=$(date -d "today 03:30" +%s)
  [ "$due" -le "$(date +%s)" ] || due=$(date -d "yesterday 03:30" +%s)
  if archive_ready; then
    last=$(copies "$SETTINGS_ON_ARCHIVE" '*-nightly*' | tail -n 1)
    [ -z "$last" ] || created=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" CREATED)
    [ "${created:-0}" -lt "$due" ] || archive=no
  fi
  if [ -n "$(state SECOND_ID)" ]; then
    created=$(value "$PTMK_ROOT/second-last" CREATED)
    [ "${created:-0}" -ge "$due" ] || second=yes
  fi
  if [ "$archive$second" = nono ]; then say "  Копия за эту ночь уже есть."; return 0; fi
  cmd_backup "$archive"
}

show_last_copy() { # for "ptmk status"; 1: there is something to do
  local last created text log
  last=$(copies "$SETTINGS_ON_ARCHIVE" | grep -v -e '-kept' | tail -n 1 || true)
  if [ -z "$last" ]; then
    say "  копия настроек: НЕТ. Сделайте: sudo ptmk backup"
    return 1
  fi
  created=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" CREATED)
  text=$(age_text "$created")
  log=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" LOG)
  if [ "$log" = damaged ]; then
    say "  журнал действий: ПОВРЕЖДЁН. Позвоните в поддержку"
    return 1
  elif ! is_fresh "$created"; then
    say "  копия настроек: СТАРАЯ, $text. $(cat "$PTMK_ROOT/backup-error" 2>/dev/null || true)"
    say "                 Сделайте новую: sudo ptmk backup"
    return 1
  fi
  say "  копия настроек: $text, проверена, на диске записей"
}

# ---------------------------------------------------------------------------
# the second copy: a USB stick, another disk or a mounted network folder, for
# the day when the archive disk dies too
# ---------------------------------------------------------------------------
# The place is known by the UUID of its file system (or the address of the
# network folder) and by our folder on it, ptmk-copy-<number>, with a marker
# that holds the same number. Only "ptmk second-copy" and the installation make
# this folder; the nightly job refuses a place without it. A stick is mounted
# only while it is written or read.
#
# The step works inside the folder (cd) and with relative names: if the stick is
# pulled out, writing fails instead of landing in the empty mount folder.
run_tmp() { # a folder in memory for a passphrase
  [ -n "$RUN_TMP" ] || RUN_TMP=$(mktemp -d /run/ptmk.XXXXXX)
}

detach_second() {
  cd /
  while findmnt -nro TARGET --mountpoint "$PTMK_SECOND" >/dev/null 2>&1; do
    timeout -k 10 300 umount "$PTMK_SECOND" 2>/dev/null || return 1
  done
  SECOND_ATTACHED=""
}

fs_type() { # the file system of a device; empty: none or several
  local sigs
  sigs=$(wipefs --no-act --noheadings --output TYPE "$1" 2>/dev/null) || return 0
  sigs=$(sort -u <<<"$sigs" | grep -vxE 'gpt|dos|PMBR|' || true)
  [ "$(wc -l <<<"$sigs")" -ne 1 ] || printf '%s\n' "$sigs"
}

attach_second() { # attach_second <device> <ro|rw>
  local type flags="$2,nosuid,nodev,noexec,noatime"
  detach_second || return 1
  mkdir -p "$PTMK_SECOND"
  type=$(fs_type "$1")
  case "$type:$2" in
    vfat:*|exfat:*) flags+=",umask=077" ;;
    ext3:ro|ext4:ro) flags+=",noload" ;;
    xfs:ro) flags+=",norecovery" ;;
    btrfs:ro) flags+=",rescue=nologreplay" ;;
    ext2:*|ext3:*|ext4:*|xfs:*|btrfs:*) ;;
    *) return 1 ;;
  esac
  SECOND_ATTACHED=yes
  timeout -k 10 120 mount -t "$type" -o "$flags" "$1" "$PTMK_SECOND" 2>/dev/null || return 1
  [ "$(findmnt -nvo SOURCE --mountpoint "$PTMK_SECOND" | tail -n 1)" = "$1" ]
}

# network folders that are mounted now: <address><tab><folder>, as a person writes
# them. findmnt -r writes a space or a letter that is not English as \x20, so its
# columns are safe to split, and only here are they turned back.
network_folders() {
  local type net folder
  while IFS=' ' read -r type net folder; do
    case "$type" in cifs|smb3|nfs|nfs4|fuse.sshfs) printf '%b\t%b\n' "$net" "$folder" ;; esac
  done < <(findmnt -nro FSTYPE,SOURCE,TARGET 2>/dev/null || true)
}
network_ready() { grep -qxF "$2"$'\t'"$1" <<<"$(network_folders)"; } # <folder> <address>

# find_places <write|read>: PLACES holds disk|<device>|<uuid> or net|<folder>|<address>,
# PLACE_TEXT the line for the person. UNUSABLE says why the others are not offered.
find_places() {
  local node kind type parents taken archive uuid text label net
  PLACES=() PLACE_TEXT=() UNUSABLE=""
  find_protected_disks
  archive=$(findmnt -nvo SOURCE --mountpoint "$PTMK_ARCHIVE" | head -n 1) || archive=""
  taken="$PROTECTED"
  [ -z "$archive" ] || taken+=$'\n'$(disks_under "$archive")
  while IFS=' ' read -r node kind; do
    case "$kind" in disk|part) ;; *) continue ;; esac
    parents=$(disks_under "$node") || continue
    # the same disk as the system or the recordings would be no second place
    if [ -z "$parents" ] || grep -qxFf <(grep . <<<"$taken") <<<"$parents"; then continue; fi
    # a disk with partitions is offered by its partitions
    [ "$(lsblk -nrpo NAME "$node" | wc -l)" -eq 1 ] || continue
    text=$(describe_disk "$(head -n 1 <<<"$parents")")
    [ "$node" = "$parents" ] || text+=", раздел $node"
    type=$(fs_type "$node")
    case "$type" in
      vfat|exfat|ext2|ext3|ext4|xfs|btrfs) ;;
      *) UNUSABLE+="  --  $text"$'\n'"      НЕ ПОДХОДИТ: ${type:-не отформатирован}. Отформатируйте в Windows в exFAT"$'\n'; continue ;;
    esac
    if [ "$1" = write ] && [ "$(lsblk -dnro RO "$node")" != 0 ]; then
      UNUSABLE+="  --  $text"$'\n'"      НЕ ПОДХОДИТ: защищён от записи"$'\n'; continue
    fi
    uuid=$(blkid -p -s UUID -o value "$node" 2>/dev/null) || uuid=""
    [ -n "$uuid" ] || continue
    label=$(blkid -p -s LABEL -o value "$node" 2>/dev/null) || label=""
    PLACES+=("disk|$node|$uuid")
    PLACE_TEXT+=("$text, $type${label:+, метка $label}")
  done < <(lsblk -nrpo NAME,TYPE | sort -u)
  while IFS=$'\t' read -r net kind; do
    [ -n "$net" ] || continue
    PLACES+=("net|$kind|$net")
    PLACE_TEXT+=("сетевая папка $net")
  done < <(network_folders)
}

random_phrase() { # 20 signs, about 99 bits, none that look alike
  head -c 4096 /dev/urandom | LC_ALL=C tr -dc 'a-hjkmnp-z2-9' | cut -c1-20 | sed 's/....\B/&-/g'
}

ask_new_phrase() { # result in SECOND_PHRASE
  local phrase
  say ""
  say "  ************************************************************"
  say "  БЕЗ ФРАЗЫ ВТОРУЮ КОПИЮ НЕ ОТКРОЕТ НИКТО: ни вы, ни офис."
  say "  Обойти или восстановить фразу нельзя. Запишите её на бумаге"
  say "  и храните отдельно от накопителя и от этого компьютера."
  say "  ************************************************************"
  while true; do
    say ""
    ask "Нажмите Enter, и фраза будет придумана. Или введите свою: от 12 знаков, латинские буквы и цифры"
    phrase="$REPLY"
    if [ -z "$phrase" ]; then
      phrase=$(random_phrase)
      say ""
      say "    фраза:  $phrase"
      say ""
      say "  Запишите её сейчас, вместе с чёрточками. Больше она не покажется."
    elif ! LC_ALL=C grep -qE '^[ -~]{12,200}$' <<<"$phrase"; then
      say "  Не подходит. Нужно от 12 знаков: латинские буквы, цифры, пробелы, обычные знаки."
      continue
    fi
    while true; do
      ask "Введите фразу ещё раз, с бумаги (пустая строка: придумать другую)"
      [ -n "$REPLY" ] || break
      if [ "$REPLY" = "$phrase" ]; then SECOND_PHRASE="$phrase"; return 0; fi
      say "  Не совпадает, проверьте запись на бумаге."
    done
  done
}

# asked with the other questions, done by set_second when the program is loaded.
# SECOND_CHOICE is empty for "none"
ask_second() {
  local i count
  SECOND_CHOICE="" SECOND_PHRASE=""
  log "Вторая копия настроек"
  say "  Копия настроек, пользователей и журнала действий лежит на диске записей."
  say "  Если он сломается, пропадут и записи, и копия. Поэтому вторую копию"
  say "  держите на другом месте: USB-накопитель, второй диск или сетевая папка."
  say "  На нём ничего не стирается, появится только папка $FOLDER-<номер>."
  make_tmp
  find_places write
  count=${#PLACES[@]}
  if [ -n "$UNUSABLE" ]; then say ""; printf '%s' "$UNUSABLE"; fi
  if [ "$count" -eq 0 ]; then
    say ""
    say "  Подходящего места сейчас нет. Вставьте накопитель позже и выполните:"
    say "  sudo ptmk second-copy"
    return 0
  fi
  say ""
  for ((i = 0; i < count; i++)); do say "  $((i + 1)))  ${PLACE_TEXT[$i]}"; done
  say "  0)  без второй копии"
  say ""
  while true; do
    ask "Номер места для второй копии"
    if [[ "$REPLY" =~ ^[0-9]{1,2}$ ]] && [ "$((10#$REPLY))" -le "$count" ]; then break; fi
    say "  Нужен номер от 0 до $count."
  done
  [ "$((10#$REPLY))" -gt 0 ] || return 0
  SECOND_CHOICE="${PLACES[$((10#$REPLY - 1))]}"
  # without the device names, they change
  SECOND_TEXT=$(sed 's#^/dev/[^,]*, ##; s#, раздел /dev/[^,]*##' <<<"${PLACE_TEXT[$((10#$REPLY - 1))]}")
  say ""
  say "  В копии пароли камер и пользователей. Кто найдёт накопитель, прочтёт их."
  say "  Копию можно закрыть фразой, тогда находка бесполезна. Советуем закрыть."
  if ask_yes "Закрыть вторую копию фразой?"; then ask_new_phrase; fi
}

set_second() { # do what ask_second has found out; the old place stays until the new one works
  local kind where what id closed=""
  IFS='|' read -r kind where what <<<"$SECOND_CHOICE"
  if [ "$kind" = disk ]; then
    attach_second "$where" rw || die "накопитель не подключается: $SECOND_TEXT"
    [ "$(blkid -p -s UUID -o value "$where")" = "$what" ] || die "накопитель сменился, пока вы отвечали. Повторите: sudo ptmk second-copy"
    cd "$PTMK_SECOND"
  else
    network_ready "$where" "$what" || die "сетевая папка отключилась"
    cd "$where"
  fi
  # go on in our own folder; a folder of another computer is left alone
  for id in "$(state SECOND_ID)" "$(state OLD_SECOND_ID)" ""; do
    [ -n "$id" ] && [ "$(value "./$FOLDER-$id/.ptmk-second" ID)" = "$id" ] || continue
    break
  done
  if [ -z "$id" ]; then
    id=$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
    mkdir "./$FOLDER-$id" 2>/dev/null || die "место не принимает файлы: защищено от записи, переполнено или неисправно"
  fi
  printf 'ID=%s\nNAME=%s\nADDRESS=%s\n' "$id" "$(uname -n)" "$(state ADDRESS)" > "./$FOLDER-$id/.ptmk-second" \
    && sync -f "./$FOLDER-$id" && [ "$(value "./$FOLDER-$id/.ptmk-second" ID)" = "$id" ] \
    || die "место не принимает файлы: защищено от записи, переполнено или неисправно"
  if [ -n "$SECOND_PHRASE" ]; then
    run_tmp
    printf '%s\n' "$SECOND_PHRASE" > "$RUN_TMP/phrase"
    # only a key made from the passphrase stays on this computer
    settings_tool "$(value "$ENV_FILE" PTMK_IMAGE)" -v "$RUN_TMP:/key" -- key /key/phrase > "$RUN_TMP/new" \
      && [ -s "$RUN_TMP/new" ] || die "не смог подготовить ключ из фразы"
    write_file "$SECOND_KEY" < "$RUN_TMP/new"
    closed=yes
  fi
  save_state "SECOND_KIND=$kind" "SECOND_WHERE=$([ "$kind" = disk ] || echo "$where")" "SECOND_WHAT=$what" \
    "SECOND_ID=$id" "SECOND_CLOSED=$closed" "SECOND_TEXT=$SECOND_TEXT" "SECOND_SINCE=$(date +%s)" "OLD_SECOND_ID="
  [ -n "$closed" ] || rm -f "$SECOND_KEY"
  rm -f "$PTMK_ROOT/second-last" "$PTMK_ROOT/second-error"
  detach_second || true
}

# open_second <ro|rw>: go into our folder on the second place, SECOND_WHY says why not
open_second() {
  local id what where dev
  id=$(state SECOND_ID) what=$(state SECOND_WHAT)
  if [ "$(state SECOND_KIND)" = disk ]; then
    SECOND_WHY="накопитель не вставлен"
    while read -r dev; do
      SECOND_WHY="накопитель вставлен, но не открывается, возможно неисправен"
      attach_second "$dev" "$1" || continue
      SECOND_WHY="на накопителе нет папки $FOLDER-$id. Если его форматировали: sudo ptmk second-copy"
      if [ "$(value "$PTMK_SECOND/$FOLDER-$id/.ptmk-second" ID)" = "$id" ] && cd "$PTMK_SECOND/$FOLDER-$id"; then break; fi
    done < <(blkid -c /dev/null -t "UUID=$what" -o device 2>/dev/null || true)
  else
    where=$(state SECOND_WHERE)
    SECOND_WHY="сетевая папка не подключена"
    network_ready "$where" "$what" || timeout -k 10 90 mount "$where" >/dev/null 2>&1 || true
    network_ready "$where" "$what" || return 1
    SECOND_WHY="в сетевой папке нет папки $FOLDER-$id. Настройте заново: sudo ptmk second-copy"
    cd "$where/$FOLDER-$id" 2>/dev/null || return 1
  fi
  # the marker is read from the folder we are in: it is the place, and not an empty folder
  [ "$(value ./.ptmk-second ID)" = "$id" ]
}

folder_mb() { du -sm "$1" | cut -f1; }

# "second-run <checked copy>", a process of its own: it may hang on a broken
# stick or a dead network and is then stopped without harm to anything else
cmd_second_run() {
  need_root
  local source="${1:-}" name part need keep spare image sum closed
  IN_SECOND=yes
  exec 8> "${PTMK_LOCK:-/run/ptmk-install.lock}.second"
  flock -n 8 || die "прошлая копия ещё не отпустила накопитель. Выньте его и перезагрузите компьютер"
  image=$(value "$ENV_FILE" PTMK_IMAGE)
  closed=$(state SECOND_CLOSED)
  [ -z "$closed" ] || [ -s "$SECOND_KEY" ] || die "нет ключа второй копии, без шифрования не пишу. Задайте фразу заново: sudo ptmk second-copy"
  rm -rf "$SECOND_WORK"
  open_second rw || die "$SECOND_WHY"
  { : > ./write.part; } 2>/dev/null || die "место не принимает файлы: защищено от записи, переполнено или неисправно"
  find . -mindepth 1 -maxdepth 1 -name '*.part' -exec rm -rf --one-file-system {} +

  if [ -z "$source" ] || ! intact "$source"; then
    # nothing good on the archive disk: straight from this computer
    [ "$(free_mb "$PTMK_ROOT")" -ge $(( $(folder_mb "$CONFIG_DIR") * 3 + 1024 )) ] || die "мало места на системном диске"
    build_copy "$SECOND_WORK/copy"
    source="$SECOND_WORK/copy"
  fi
  if [ -n "$closed" ]; then
    [ "$(free_mb "$PTMK_ROOT")" -ge $(( $(folder_mb "$source") + 1024 )) ] || die "мало места на системном диске"
    mkdir -p "$SECOND_WORK/closed"
    find "$source" -maxdepth 1 -type f ! -name 'config.tgz' ! -name config.sha256 -exec cp {} "$SECOND_WORK/closed/" \;
    settings_tool "$image" -v "$SECOND_KEY:/key" -v "$source:/from" -v "$SECOND_WORK/closed:/to" \
      -- encrypt /key /from/config.tgz /to/config.tgz.enc || die "копия не зашифровалась"
    # what cannot be opened again is no copy
    sum=$(settings_tool "$image" -v "$SECOND_KEY:/key" -v "$SECOND_WORK/closed:/to" \
      -- decrypt /key /to/config.tgz.enc | sha256sum | cut -c1-64) || die "зашифрованная копия не открывается"
    [ "$sum" = "$(cut -c1-64 "$source/config.sha256")" ] || die "зашифрованная копия не открывается"
    ( cd "$SECOND_WORK/closed" && sha256sum config.tgz.enc > config.sha256 )
    source="$SECOND_WORK/closed"
  fi

  # old copies make room, but only if that helps, and never the last good one
  need=$(( $(folder_mb "$source") + 16 ))
  if [ "$(free_mb .)" -lt "$need" ]; then
    spare=$(copies . '*-nightly*' | head -n -1 | { while read -r name; do du -sk "./$name"; done; } | awk '{ s += $1 } END { print int(s / 1024) }')
    [ $(( $(free_mb .) + spare )) -ge "$need" ] || die "мало места, нужно $need МБ. Освободите место или возьмите накопитель больше"
    keep=$((KEEP_NIGHTLY - 1))
    while [ "$(free_mb .)" -lt "$need" ]; do
      [ "$keep" -ge 1 ] || die "мало места, нужно $need МБ. Освободите место или возьмите накопитель больше"
      drop_nightly . "$keep"
      keep=$((keep - 1))
    done
  fi

  name=$(new_path "./$(date +%Y%m%d-%H%M%S)-nightly")
  part="$name.part"
  HALF_COPY="$part"
  mkdir "$part" 2>/dev/null && cp -R "$source/." "$part/" 2>/dev/null && sync -f "$part" \
    || die "место не приняло копию: переполнено, вынуто или неисправно"
  # read it back from the stick, not from the memory of the computer
  find "$part" -type f -exec dd "if={}" iflag=nocache count=0 status=none \; 2>/dev/null || true
  diff -r "$source" "$part" >/dev/null 2>&1 || die "записанное не читается обратно, накопитель неисправен. Замените его"
  mv -T "$part" "$name" && sync -f . || die "место не приняло копию: переполнено, вынуто или неисправно"
  HALF_COPY=""
  drop_nightly . "$KEEP_NIGHTLY"
  printf 'NAME=%s\nCREATED=%s\nLOG=%s\n' "${name#./}" "$(value "$source/info.env" CREATED)" "$(value "$source/info.env" LOG)" \
    | write_file "$PTMK_ROOT/second-last"
  rm -f "$PTMK_ROOT/second-error"
  detach_second || warn "накопитель занят. Не вынимайте его, пока компьютер включён"
  say "  Вторая копия: $(state SECOND_TEXT), папка $FOLDER-$(state SECOND_ID)/${name#./}"
}

# "second-look [check]": what is really on the place now; also stopped if it hangs
cmd_second_look() {
  local name=""
  exec 8> "${PTMK_LOCK:-/run/ptmk-install.lock}.second"
  flock -n 8 || { echo "WHY=накопитель сейчас занят копированием"; return 0; }
  open_second ro || { echo "WHY=$SECOND_WHY"; detach_second || true; return 0; }
  if [ "${1:-}" = check ]; then name=$(newest_good .); else name=$(copies . | tail -n 1); fi
  [ -z "$name" ] || printf 'NAME=%s\nCREATED=%s\nLOG=%s\n' "$name" "$(value "./$name/info.env" CREATED)" "$(value "./$name/info.env" LOG)"
  echo "NEWEST=$(copies . | tail -n 1)"
  detach_second || true
}

second_process() { # second_process <seconds> <command> [argument]
  local limit="$1" rc=0
  shift
  # the lock of the installer is not handed on: a hanging process would keep it
  timeout -k 30 "$limit" bash "$SCRIPT_DIR/install.sh" "$@" 9>&- &
  SECOND_PID=$!
  wait "$SECOND_PID" || rc=$?
  SECOND_PID=""
  return "$rc"
}

# attempt <function...>: run it with its own clean-up; ATTEMPT is the exit code.
# Never call it in a condition: bash would then ignore errors inside.
attempt() {
  set +e
  (
    set -e
    TMP="" RUN_TMP="" HINT="" SECOND_ATTACHED=""
    trap on_exit EXIT
    trap 'exit 130' INT TERM HUP
    "$@"
  )
  ATTEMPT=$?
  set -e
  FAILED_AT=""
}

# run_copies <archive: yes|no>: each place on its own, COPIES_FAILED says which failed
run_copies() {
  local fresh="" rc=0
  COPIES_FAILED=""
  if [ "$1" = yes ]; then attempt nightly_copy; [ "$ATTEMPT" -eq 0 ] || COPIES_FAILED="первая"; fi
  if [ -n "$(state SECOND_ID)" ]; then
    if [ -z "$COPIES_FAILED" ]; then fresh="$SETTINGS_ON_ARCHIVE/$(copies "$SETTINGS_ON_ARCHIVE" '*-nightly*' | tail -n 1)"; fi
    second_process "${PTMK_SECOND_LIMIT:-3600}" second-run "$fresh" || rc=$?
    case "$rc" in
      0) ;;
      124|137)
        echo "место не отвечает, копирование остановлено. Перезагрузите компьютер, если не поможет, замените накопитель" > "$PTMK_ROOT/second-error"
        warn "вторая копия: $(cat "$PTMK_ROOT/second-error")" ;;
    esac
    [ "$rc" -eq 0 ] || COPIES_FAILED+="${COPIES_FAILED:+ и }вторая"
  fi
  write_copy_state
}

# For the program: when the last good copy was made at each place (if there is
# none: since when the place is waiting for one). It shows a notice from this.
write_copy_state() {
  local last archive="" since second=null
  [ -d "$CONFIG_DIR" ] || return 0
  last=$(copies "$SETTINGS_ON_ARCHIVE" | grep -v -e '-kept' | tail -n 1 || true)
  if [ -n "$last" ]; then archive=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" CREATED); fi
  # the disk is away or has no copy: what was known before stays true. It is kept
  # outside the settings folder, a rollback puts an older one in its place. Without
  # any copy so far the time counts from the installation, never from now.
  [[ "$archive" =~ ^[0-9]+$ ]] || archive=$(state ARCHIVE_LAST)
  if [ -z "$archive" ]; then
    since=$(state INSTALLED_AT)
    archive=$(date -d "${since:-now}" +%s)
  fi
  save_state "ARCHIVE_LAST=$archive"
  if [ -n "$(state SECOND_ID)" ]; then
    second=$(value "$PTMK_ROOT/second-last" CREATED)
    [ -n "$second" ] || second=$(state SECOND_SINCE)
  fi
  printf '{"archive": %s, "second": %s}\n' "$archive" "$second" | write_file "$CONFIG_DIR/.settings-copies.json" 644
}

age_text() { # age_text <CREATED>
  local hours=$(( ($(date +%s) - ${1:-0}) / 3600 ))
  if [ "$hours" -lt 1 ]; then echo "меньше часа назад"
  elif [ "$hours" -lt 48 ]; then echo "$hours ч назад"
  else echo "$((hours / 24)) дн. назад"; fi
}
is_fresh() { [ $(( $(date +%s) - ${1:-0} )) -lt $((OLD_AFTER * 3600)) ]; }

# "ptmk status": the second place in one or two lines; 1: something is to do
show_second() {
  local why created
  if [ -z "$(state SECOND_ID)" ]; then
    say "  вторая копия:  не настроена. Настроить: sudo ptmk second-copy"
    return 0
  fi
  created=$(value "$PTMK_ROOT/second-last" CREATED)
  why=$(cat "$PTMK_ROOT/second-error" 2>/dev/null || true)
  if [ -z "$created" ]; then
    say "  вторая копия:  НЕТ. ${why:-ещё не сделана}. Повторить: sudo ptmk backup"
    return 1
  elif ! is_fresh "$created"; then
    say "  вторая копия:  СТАРАЯ, $(age_text "$created"). ${why:-}"
    say "                 Сделайте новую: sudo ptmk backup"
    return 1
  fi
  say "  вторая копия:  $(age_text "$created"), проверена, $(state SECOND_TEXT)"
  [ -z "$why" ] || say "                 последняя попытка не удалась: $why"
}

# "ptmk copies": look at both places and read the copies.
# Exit code: 0 good and fresh everywhere, 2 not at one of the two places,
# 3 at no place; 1 is kept for "the command itself failed"
cmd_copies() {
  need_root
  [ -f "$ENV_FILE" ] || die "система не установлена"
  local places=1 good=0 name="" newest="" created="" log="" look why=""
  log "Последняя хорошая копия настроек, пользователей и журнала действий"

  say "  1. Диск записей"
  if archive_ready; then
    name=$(newest_good "$SETTINGS_ON_ARCHIVE")
    newest=$(copies "$SETTINGS_ON_ARCHIVE" | tail -n 1)
    if [ -n "$name" ]; then
      created=$(value "$SETTINGS_ON_ARCHIVE/$name/info.env" CREATED)
      log=$(value "$SETTINGS_ON_ARCHIVE/$name/info.env" LOG)
    fi
  else
    why="диск не подключён"
  fi
  show_place && good=$((good + 1))

  say "  2. Второе место: $(state SECOND_TEXT)$([ -n "$(state SECOND_ID)" ] || echo "не настроено. Настроить: sudo ptmk second-copy")"
  if [ -n "$(state SECOND_ID)" ]; then
    places=2 name="" newest="" created="" log="" why=""
    look=$(second_process 900 second-look check 2>/dev/null) || look="WHY=место не отвечает"
    why=$(sed -n 's/^WHY=//p' <<<"$look")
    name=$(sed -n 's/^NAME=//p' <<<"$look")
    newest=$(sed -n 's/^NEWEST=//p' <<<"$look")
    created=$(sed -n 's/^CREATED=//p' <<<"$look")
    log=$(sed -n 's/^LOG=//p' <<<"$look")
    # a stick that lies in a safe: what this computer remembers
    if [ -n "$why" ]; then
      created=$(value "$PTMK_ROOT/second-last" CREATED)
      name=$(value "$PTMK_ROOT/second-last" NAME)
    fi
    show_place && good=$((good + 1))
    if [ -n "$(state SECOND_CLOSED)" ]; then say "     закрыта фразой"; else say "     НЕ закрыта фразой: её прочтёт любой, кто найдёт накопитель"; fi
  fi
  [ "$good" -lt "$places" ] || return 0
  say ""
  say "  Сделать новую копию сейчас: sudo ptmk backup"
  [ "$good" -eq 0 ] || exit 2
  exit 3
}

show_place() { # the variables of cmd_copies; 1: no good and fresh copy here
  if [ -n "$why" ]; then say "     сейчас проверить нельзя: $why"; fi
  if [ -z "$name" ]; then
    [ -n "$why" ] || say "     хорошей копии НЕТ"
    return 1
  fi
  say "     $(local_time -d "@${created:-0}" '+%d.%m.%Y %H:%M'), $(age_text "$created")$([ -n "$why" ] && echo ", по памяти этого компьютера" || echo ", прочитана и цела")"
  [ -z "$newest" ] || [ "$newest" = "$name" ] || say "     более новая копия повреждена: $newest"
  [ "$log" != damaged ] || say "     журнал действий в этой копии ПОВРЕЖДЁН. Позвоните в поддержку"
  is_fresh "$created" || { say "     копия СТАРАЯ"; return 1; }
  # a disk for recordings that is gone cannot give the copy back
  [ -z "$why" ] || [ "$places" -eq 2 ]
}

cmd_second_copy() {
  need_root
  take_lock
  [ -f "$CONFIG_DIR/config.yml" ] && [ -f "$ENV_FILE" ] || die "система не установлена"
  if [ -n "$(state SECOND_ID)" ]; then say "Сейчас вторая копия делается сюда: $(state SECOND_TEXT)"; fi
  ask_second
  if [ -z "$SECOND_CHOICE" ]; then
    if [ -z "$(state SECOND_ID)" ]; then return 0; fi
    ask_yes "Больше не делать вторую копию?" || { say "  Ничего не изменено."; return 0; }
    say "  Вторая копия выключена. На старом месте осталась папка $FOLDER-$(state SECOND_ID),"
    say "  в ней пароли камер и пользователей. Удалите её, если она не нужна."
    save_state SECOND_KIND= SECOND_WHERE= SECOND_WHAT= SECOND_ID= SECOND_CLOSED= SECOND_TEXT= SECOND_SINCE=
    rm -f "$SECOND_KEY" "$PTMK_ROOT/second-last" "$PTMK_ROOT/second-error"
    write_copy_state
    return 0
  fi
  if [ -n "$(state SECOND_ID)" ]; then
    say "  Прежние копии остаются как были: старые без фразы читаются без неё,"
    say "  закрытые открываются только своей прежней фразой."
  fi
  set_second
  log "Копирую"
  run_copies yes
  [ -z "$COPIES_FAILED" ] || die "место выбрано, но копия не получилась ($COPIES_FAILED). Причина выше. Повторить: sudo ptmk backup"
  log "Готово. Посмотреть копии: sudo ptmk copies"
}

# the copies on sticks and in network folders, when a computer is set up again:
# OLD holds <CREATED>|<place>|<folder>/<name>|<text>
find_second_copies() {
  local i kind where what base folder name
  OLD=()
  make_tmp
  find_places read
  for ((i = 0; i < ${#PLACES[@]}; i++)); do
    IFS='|' read -r kind where what <<<"${PLACES[$i]}"
    if [ "$kind" = disk ]; then
      attach_second "$where" ro || continue
      base="$PTMK_SECOND"
    else
      base="$where"
    fi
    while read -r folder; do
      [ -f "$base/$folder/.ptmk-second" ] || continue
      name=$(newest_good "$base/$folder")
      [ -n "$name" ] || { warn "в папке $folder нет ни одной целой копии"; continue; }
      OLD+=("$(value "$base/$folder/$name/info.env" CREATED)|${PLACES[$i]}|$folder/$name|компьютер $(value "$base/$folder/.ptmk-second" NAME), адрес $(value "$base/$folder/.ptmk-second" ADDRESS), ${PLACE_TEXT[$i]}")
    done < <(find "$base" -mindepth 1 -maxdepth 1 -type d -name "$FOLDER-*" -printf '%f\n' 2>/dev/null | LC_ALL=C sort)
    detach_second || die "не смог отключить $where после просмотра"
  done
}

# take_second_copy <entry of OLD>: bring it to this computer, so that the stick is
# not needed any more. RESTORE is the folder.
take_second_copy() {
  local created kind where what path text to="$PTMK_ROOT/from-second" base
  IFS='|' read -r created kind where what path text <<<"$1"
  if [ "$kind" = disk ]; then
    attach_second "$where" ro || die "накопитель не открывается: $text"
    base="$PTMK_SECOND"
  else
    base="$where"
  fi
  rm -rf "$to"
  mkdir -p "$to"
  cp -R "$base/$path/." "$to/" || die "копия не прочиталась: $text"
  detach_second || true
  intact "$to" || die "копия не прочиталась: $text"
  RESTORE="$to"
  save_state "OLD_SECOND_ID=$(sed "s#^$FOLDER-##; s#/.*##" <<<"$path")"
}

open_closed_copy() { # RESTORE is closed with a passphrase: open it on this computer
  local rc
  [ -f "$RESTORE/config.tgz.enc" ] || return 0
  run_tmp
  while true; do
    rc=0
    printf '%s\n' "$RESTORE_PHRASE" > "$RUN_TMP/phrase"
    settings_tool "$IMAGE" -v "$RUN_TMP:/key" -v "$RESTORE:/copy" \
      -- open /key/phrase /copy/config.tgz.enc /copy/config.tgz 2>/dev/null || rc=$?
    [ "$rc" -ne 0 ] || break
    [ "$rc" -eq 3 ] || die "копия не открылась. Сфотографируйте экран и позвоните в поддержку"
    say "  Фраза не подошла. Проверьте каждый знак, большие и маленькие буквы, чёрточки."
    ask "Фраза второй копии"
    RESTORE_PHRASE="$REPLY"
  done
  rm -f "$RUN_TMP/phrase" "$RESTORE/config.tgz.enc"
  ( cd "$RESTORE" && sha256sum config.tgz > config.sha256 )
}

# asked with the other questions, done after the program is loaded
ask_old_settings() {
  RESTORE=""
  # no settings yet, so no earlier attempt has shown or restored a password
  [ -e "$CONFIG_DIR/config.yml" ] || save_state "PASSWORD_SHOWN="
  [ ! -e "$CONFIG_DIR/config.yml" ] || return 0
  local name last="" built log from created=0 entry newer=() i second=""
  # the newest copy that is complete
  while read -r name; do
    if intact "$SETTINGS_ON_ARCHIVE/$name"; then
      last="$SETTINGS_ON_ARCHIVE/$name"
      created=$(value "$last/info.env" CREATED)
      break
    fi
    warn "копия $name повреждена, беру более старую"
  done < <(copies "$SETTINGS_ON_ARCHIVE" | tac)
  # a stick or network folder counts if the archive disk has nothing as new
  find_second_copies
  for entry in "${OLD[@]}"; do
    if [ "${entry%%|*}" -gt "${created:-0}" ]; then newer+=("$entry"); fi
  done
  [ -n "$last" ] || [ "${#newer[@]}" -gt 0 ] || return 0
  log "Настройки прошлой установки"
  if [ -z "$last" ] && [ "${#newer[@]}" -eq 1 ]; then
    second="${newer[0]}"
  elif [ "${#newer[@]}" -gt 0 ]; then
    say "  Есть несколько копий. Возьмите копию этого компьютера, обычно самую новую:"
    for ((i = 0; i < ${#newer[@]}; i++)); do
      say "  $((i + 1)))  $(local_time -d "@${newer[$i]%%|*}" '+%d.%m.%Y %H:%M'), ${newer[$i]##*|}"
    done
    [ -z "$last" ] || say "  0)  $(local_time -d "@$created" '+%d.%m.%Y %H:%M'), на диске архива"
    while true; do
      ask "Номер копии"
      if [[ "$REPLY" =~ ^[0-9]{1,2}$ ]] && [ "$((10#$REPLY))" -le "${#newer[@]}" ] \
        && { [ "$((10#$REPLY))" -gt 0 ] || [ -n "$last" ]; }; then break; fi
    done
    [ "$((10#$REPLY))" -eq 0 ] || second="${newer[$((10#$REPLY - 1))]}"
  fi
  from="На диске архива"
  if [ -n "$second" ]; then
    take_second_copy "$second"
    last="$RESTORE"
    RESTORE=""
    from="На втором месте (${second##*|})"
  fi
  built=$(value "$last/info.env" KIT_BUILT_AT)
  if [[ "$built" > "$KIT_BUILT_AT" ]]; then
    die "в копии настройки более новой версии ($(value "$last/info.env" IMAGE)). Попросите набор этой версии или новее"
  fi
  log=$(value "$last/info.env" LOG)
  say "  $from есть копия от $(local_time -d "@$(value "$last/info.env" CREATED)" '+%d.%m.%Y %H:%M')."
  say "  В ней камеры, пользователи с паролями, список записей и журнал действий."
  if [ "$log" = none ]; then
    say "  Журнала действий в этой копии нет, он начнётся заново."
  elif [ "$log" = damaged ]; then
    say "  Журнал действий в этой копии повреждён. Он вернётся как есть; при первом"
    say "  запуске программа положит его рядом и начнёт новый, с отметкой о разрыве."
  else
    say "  Журнал действий вернётся вместе с ними, по день и час копии. Того, что"
    say "  было записано в него позже, в копии нет, и программа отметит это в журнале."
  fi
  say "  Если ответить «нет», старые записи не будут видны в программе, а журнал"
  say "  начнётся заново, с отметкой о потере. Прежний останется в копии на диске архива."
  if [ -n "$second" ]; then
    say "  Записей видео в копии нет: они были только на старом диске."
  fi
  if ! ask_yes "Вернуть настройки?"; then
    rm -rf "$PTMK_ROOT/from-second"
    save_state "OLD_SECOND_ID="
    return 0
  fi
  RESTORE="$last"
  if [ -f "$last/config.tgz.enc" ]; then
    say "  Копия закрыта фразой. Введите её точно как на бумаге, вместе с чёрточками."
    ask "Фраза второй копии"
    RESTORE_PHRASE="$REPLY"
  fi
}

restore_old_settings() {
  [ -n "$RESTORE" ] || return 0
  local aside=""
  open_closed_copy
  unpack_settings "$RESTORE" "$PTMK_ROOT/config.restore" "$IMAGE" || die "копия настроек повреждена: $RESTORE"
  rmdir "$CONFIG_DIR" 2>/dev/null || true
  if [ -e "$CONFIG_DIR" ]; then
    # leftovers without config.yml; a log in them may be newer than the copy
    keep_newest_log "$CONFIG_DIR" "$PTMK_ROOT/config.restore/config" "$IMAGE" used
    mkdir -p "$PTMK_ROOT/backups"
    aside=$(new_path "$PTMK_ROOT/backups/unfinished-$(date +%Y%m%d-%H%M%S)")
    mv -T "$CONFIG_DIR" "$aside"
  fi
  save_state "PASSWORD_SHOWN=restored"
  mv -T "$PTMK_ROOT/config.restore/config" "$CONFIG_DIR"
  rm -rf "$PTMK_ROOT/config.restore" "$PTMK_ROOT/from-second"
}

# ---------------------------------------------------------------------------
# files on the server
# ---------------------------------------------------------------------------
ask_cameras() {
  log "Число камер"
  while true; do
    ask "Сколько камер будет, от 1 до 64"
    if [[ "$REPLY" =~ ^[0-9]{1,2}$ ]] && [ "$((10#$REPLY))" -ge 1 ] && [ "$((10#$REPLY))" -le 64 ]; then break; fi
    say "  Нужно число от 1 до 64."
  done
  CAMERAS=$((10#$REPLY))
}

write_env() { # memory for the cameras; the cache takes at most a quarter
  local cache=$(( (CAMERAS / 4 + 1) * 1024 ))
  [ "$cache" -le $((MEM_MB / 4)) ] || cache=$((MEM_MB / 4))
  printf 'PTMK_IMAGE=%s\nPTMK_SHM_SIZE=%sm\nPTMK_CACHE_SIZE=%sm\n' \
    "$IMAGE" "$(( CAMERAS < 4 ? 512 : CAMERAS * 128 ))" "$cache" | write_file "$ENV_FILE"
}

install_files() {
  mkdir -p "$PTMK_ROOT/compose" "$PTMK_ROOT/scripts" "$PTMK_ROOT/backups"
  write_file "$COMPOSE_FILE" < "$KIT_DIR/compose/docker-compose.yml"
  write_file "$PTMK_ROOT/scripts/install.sh" 700 < "$KIT_DIR/scripts/install.sh"
  write_file "$PTMK_ROOT/scripts/guard-and-start.sh" 700 < "$KIT_DIR/scripts/guard-and-start.sh"
  write_file "$PTMK_ROOT/scripts/settings.py" 600 < "$KIT_DIR/scripts/settings.py"
  write_file "$PTMK_ROOT/scripts/check.sh" 700 < "$KIT_DIR/scripts/check.sh"
  write_file "$PTMK_ROOT/scripts/site_check.py" 600 < "$KIT_DIR/scripts/site_check.py"
  write_file /usr/local/bin/ptmk 755 < "$KIT_DIR/scripts/ptmk"
  local unit
  unit=$(systemd-escape --path --suffix=mount "$PTMK_ARCHIVE")
  # "stop" and not "down": the container and its log survive a restart.
  # Restart: a slow or missing disk is tried again every minute.
  write_file /etc/systemd/system/ptmk.service 644 <<EOF
[Unit]
Description=palantirtmk video system
Wants=network-online.target
Requires=docker.service
After=docker.service network-online.target $unit
StartLimitIntervalSec=0

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$PTMK_ROOT/scripts/guard-and-start.sh
ExecStop=/usr/bin/docker stop -t 60 $CONTAINER
Restart=on-failure
RestartSec=60
TimeoutStartSec=300
TimeoutStopSec=90

[Install]
WantedBy=multi-user.target
EOF
  # OnBootSec: a night without power is made up for after the next start. The
  # service looks for a finished copy itself; systemd's own memory (Persistent)
  # would also count one that a power cut has interrupted.
  # Restart: the archive disk or Docker may not be ready at that moment.
  write_file /etc/systemd/system/ptmk-backup.service 644 <<EOF
[Unit]
Description=palantirtmk copy of the settings
After=docker.service ptmk.service $unit

[Service]
Type=oneshot
ExecStart=/usr/bin/env bash $PTMK_ROOT/scripts/install.sh nightly
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=3h
Restart=on-failure
RestartSec=15min
EOF
  write_file /etc/systemd/system/ptmk-backup.timer 644 <<EOF
[Unit]
Description=palantirtmk copy of the settings every night

[Timer]
OnCalendar=*-*-* 03:30:00
OnBootSec=5min

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable ptmk.service >/dev/null 2>&1 || die "не смог включить автозапуск"
  systemctl enable --now ptmk-backup.timer >/dev/null 2>&1 || die "не смог включить ночную копию"
}

# ---------------------------------------------------------------------------
# start
# ---------------------------------------------------------------------------
start_system() {
  log "Запуск системы"
  systemctl reset-failed ptmk.service 2>/dev/null || true
  systemctl start ptmk.service 2>/dev/null || true
  # the service may have been running already: this applies new settings
  "$PTMK_ROOT/scripts/guard-and-start.sh" 2> >(grep -vE '^ *(Container|Network) ' >&2) || die "система не запустилась"
}

first_password() {
  { docker logs "$CONTAINER" 2>&1 || true; } | sed -n 's/^.*\*\*\* *Password: \([^ ]*\) *\*\*\*.*$/\1/p' | tail -n 1
}

show_first_password() {
  [ -z "$(state PASSWORD_SHOWN)" ] || return 0
  local pw
  pw=$(first_password)
  [ -n "$pw" ] || return 0
  say ""
  say "  ************************************************************"
  say "  Первый вход. Запишите сейчас, больше пароль не покажу:"
  say "    пользователь: admin"
  say "    пароль:       $pw"
  say "  Смените пароль сразу после входа. До смены он остаётся"
  say "  в журнале Docker на этом компьютере."
  say "  ************************************************************"
  say ""
  save_state "PASSWORD_SHOWN=yes"
}

wait_healthy() {
  say "  жду, пока система заработает, обычно 1-5 минут"
  local end=$((SECONDS + HEALTH_TIMEOUT)) health
  while [ "$SECONDS" -lt "$end" ]; do
    show_first_password
    health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONTAINER" 2>/dev/null || true)
    if [ "$health" = healthy ]; then show_first_password; return 0; fi
    sleep 3
  done
  die "система не заработала за $((HEALTH_TIMEOUT / 60)) минут"
}

show_address() {
  say ""
  say "  Адрес системы: https://$(state ADDRESS):8971"
  say ""
  say "  При первом входе браузер предупредит, что не знает сертификат. Причина:"
  say "  сертификат создал сам этот компьютер. Соглашайтесь, только если вы в сети"
  say "  клиента и адрес в строке браузера точно такой, как выше. Если"
  say "  предупреждение появилось позже или на другом адресе, пароль не вводите"
  say "  и позвоните в поддержку."
}

# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
cmd_install() {
  local unfinished
  need_root
  take_lock
  verify_kit
  mkdir -p "$PTMK_ROOT"
  chmod 700 "$PTMK_ROOT"
  if [ -n "$(state INSTALLED_IMAGE)" ]; then
    update_system
    return 0
  fi

  HINT="Установка не закончена. Когда причина устранена, запустите ту же команду ещё раз: она продолжит, записи и настройки не сотрёт."
  check_computer
  check_space
  check_ports
  check_clock
  choose_address
  choose_archive_disk
  ask_old_settings
  ask_cameras
  ask_second
  say ""
  say "Вопросов больше нет. Дальше 10-20 минут установщик работает сам."
  install_docker
  load_image
  restore_old_settings
  mkdir -p "$PTMK_ROOT/compose" "$CONFIG_DIR"
  [ -e "$CONFIG_DIR/config.yml" ] || write_file "$CONFIG_DIR/config.yml" < "$KIT_DIR/config/config.yml"

  # An earlier attempt may have created the user but lost the log with the
  # password. Nothing was in use yet: put the settings aside and start fresh.
  if [ -e "$CONFIG_DIR/frigate.db" ] && [ -z "$(state PASSWORD_SHOWN)" ] \
    && [ -z "$(first_password)" ]; then
    stop_system
    mkdir -p "$PTMK_ROOT/backups"
    unfinished=$(new_path "$PTMK_ROOT/backups/unfinished-$(date +%Y%m%d-%H%M%S)")
    mv -T "$CONFIG_DIR" "$unfinished"
    mkdir -p "$CONFIG_DIR"
    keep_newest_log "$unfinished" "$CONFIG_DIR" "$IMAGE" other
    write_file "$CONFIG_DIR/config.yml" < "$KIT_DIR/config/config.yml"
  fi

  apply_address
  write_env
  save_state "KIT_BUILT_AT=$KIT_BUILT_AT" "RUNNING_BUILT_AT=$KIT_BUILT_AT"
  install_files
  start_system
  wait_healthy
  save_state "INSTALLED_IMAGE=$IMAGE" "INSTALLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  remove_stray_images
  HINT=""
  if [ -n "$SECOND_CHOICE" ]; then
    attempt set_second
    [ "$ATTEMPT" -eq 0 ] || warn "второе место для копии не настроено. Повторите: sudo ptmk second-copy"
  fi
  run_copies yes
  [ -z "$COPIES_FAILED" ] || warn "копия настроек не получилась: $COPIES_FAILED. Повторите позже: sudo ptmk backup"
  log "Готово"
  case "$(state PASSWORD_SHOWN)" in
    restored) say "  Входите с прежними именами и паролями." ;;
    "") warn "первый пароль не найден. Позвоните в поддержку, не подключая камеры" ;;
  esac
  show_address
  say ""
  say "  После отключения света система включится сама, если это настроено в BIOS."
  say "  Проверить её состояние: sudo ptmk status"
  if [ -z "$(state SECOND_ID)" ]; then
    say ""
    warn "второй копии настроек нет. Если сломается диск записей, пропадут и записи, и настройки. Настроить: sudo ptmk second-copy"
  fi
}

update_system() {
  local current previous
  current=$(state INSTALLED_IMAGE)
  if [ "$current" = "$IMAGE" ] && [ -n "$(state UPDATE_TO)" ]; then
    die "обновление до $(state UPDATE_TO) не закончено. Вернуть прошлую версию: sudo ptmk rollback"
  fi
  if [[ "$(state KIT_BUILT_AT)" > "$KIT_BUILT_AT" ]]; then
    die "этот набор старше установленной версии. Вернуть прошлую версию: sudo ptmk rollback"
  fi
  if [ "$current" = "$IMAGE" ]; then
    say "  Эта версия уже установлена: ${IMAGE#*:}."
    start_system
    wait_healthy
    show_address
    return 0
  fi

  log "Обновление ${current#*:} -> ${IMAGE#*:}"
  check_computer
  archive_ready || die "диск записей не подключён, или к $PTMK_ARCHIVE подключён посторонний диск. Сначала верните свой диск: sudo ptmk status"
  [ "$(date +%s)" -ge "$(date -d "$KIT_BUILT_AT" +%s)" ] || warn "часы компьютера отстают, проверьте дату"
  install_docker
  check_space
  load_image

  log "Копия настроек. Запись остановлена на несколько минут"
  previous=$(state PREVIOUS_IMAGE)
  if [ -z "$(state UPDATE_TO)" ]; then
    HINT="Обновление не начато, работает прошлая версия."
    stop_system
    if ! copy_settings "$(date +%Y%m%d-%H%M%S)-before-update"; then
      start_system
      die "без проверенной копии настроек обновлять нельзя"
    fi
    save_state "PREVIOUS_IMAGE=$current" "PREVIOUS_BACKUP=$BACKUP" \
      "PREVIOUS_KIT_BUILT_AT=$(state KIT_BUILT_AT)" "UPDATE_TO=$IMAGE"
    copy_to_archive || warn "копия есть только на системном диске, на диск записей она не поместилась"
    [ "$previous" = "$current" ] || save_state "OLD_IMAGE=$previous"
  else
    # a second try: the copy from before the first try is the only one that
    # the previous version can surely read, keep it
    say "  Продолжаю незаконченное обновление, копия настроек уже есть."
    stop_system
  fi

  HINT="Обновление не удалось. Записи и настройки целы. Вернуть прошлую версию: sudo ptmk rollback"
  save_state "RUNNING_BUILT_AT=$KIT_BUILT_AT"
  sed "s|^PTMK_IMAGE=.*|PTMK_IMAGE=$IMAGE|" "$ENV_FILE" | write_file "$ENV_FILE"
  install_files
  start_system
  wait_healthy
  save_state "INSTALLED_IMAGE=$IMAGE" "INSTALLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "KIT_BUILT_AT=$KIT_BUILT_AT" "UPDATE_TO="
  HINT=""
  drop_image "$(state OLD_IMAGE)"
  save_state "OLD_IMAGE="
  remove_stray_images
  log "Обновление готово"
  say "  Записи и настройки на месте. Если что-то не так: sudo ptmk rollback"
  show_address
}

# free the space of a version that neither runs nor is needed for a rollback.
# Only an image the installer brought itself is dropped: its name must be
# palantirtmk and its checksum marker must be ours
drop_image() {
  [ -n "$1" ] && [ "$1" != "$(state INSTALLED_IMAGE)" ] && [ "$1" != "$(state PREVIOUS_IMAGE)" ] || return 0
  case "$1" in palantirtmk:*|*/palantirtmk:*) ;; *) return 0 ;; esac
  [ -f "$PTMK_ROOT/images/${1//[\/:]/_}" ] || return 0
  # the marker goes only with the image: Docker refuses a removal while a
  # container uses the image, and the marker must stay then
  docker rmi "$1" >/dev/null 2>&1 && rm -f "$PTMK_ROOT/images/${1//[\/:]/_}"
  return 0
}

# drop the image of an abandoned try (a broken update that was rolled back or
# given up): it is reloaded from the kit when it is needed again. Never the
# running image, never the one a rollback would return to, never an image of
# another program on this computer
remove_stray_images() {
  local keep image mark
  [ -f "$ENV_FILE" ] || return 0
  keep=$(printf '%s\n' "$(state INSTALLED_IMAGE)" "$(state PREVIOUS_IMAGE)" "$(value "$ENV_FILE" PTMK_IMAGE)")
  while read -r image; do
    [ -n "$image" ] || continue
    grep -qxF "$image" <<<"$keep" && continue
    case "$image" in palantirtmk:*|*/palantirtmk:*) ;; *) continue ;; esac
    mark="$PTMK_ROOT/images/${image//[\/:]/_}"
    [ -f "$mark" ] || continue
    # the marker goes only with the image: Docker refuses a removal while a
    # container uses the image, and the marker must stay then
    docker rmi "$image" >/dev/null 2>&1 && rm -f "$mark"
  done < <(docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -v '^<none>:' || true)
  return 0
}

cmd_rollback() {
  need_root
  take_lock
  local image backup restore="$PTMK_ROOT/config.restore" now log_now log_then
  image=$(state PREVIOUS_IMAGE)
  backup=$(state PREVIOUS_BACKUP)
  [ -n "$image" ] && [ -n "$backup" ] || die "прошлой версии нет, возвращаться не к чему"
  docker image inspect "$image" >/dev/null 2>&1 || die "программы прошлой версии нет: $image"

  log "Проверка копии настроек $(basename "$backup")"
  [ "$(free_mb "$PTMK_ROOT")" -ge $(( $(du -sm "$backup" | cut -f1) * 5 + 200 )) ] || die "мало места на системном диске"
  unpack_settings "$backup" "$restore" "$image" || die "копия настроек повреждена, ничего не изменено. Позвоните в поддержку"

  # a power cut during an earlier try, after the settings were put aside
  now=$(state ROLLBACK_ASIDE)
  if [ ! -e "$CONFIG_DIR" ] && [ -n "$now" ] && [ -d "$now/config" ]; then mv -T "$now/config" "$CONFIG_DIR"; fi
  log_then="$COPY_LOG"
  log_now=$(log_of "$CONFIG_DIR" "$image")
  [ "$log_now" != unknown ] || log_now=damaged

  say "Вернётся версия ${image#*:} и её настройки, пользователи и камеры на момент обновления."
  say "Записи, сделанные после обновления, останутся на диске, но в программе видны не будут."
  say "Нынешние настройки не удаляю, они останутся в $PTMK_ROOT/backups."
  say "Журнал действий назад не вернётся: он останется нынешний, из него ничего не пропадёт."
  if log_empty "$log_now"; then
    :
  elif [ "$log_then" = none ]; then
    warn "прошлая версия не ведёт журнал действий. Он сохранится и продолжится после обновления"
  elif [ "$log_now" != damaged ] && [ "$log_then" != damaged ] && [ "${log_now##*:}" -gt "${log_then##*:}" ]; then
    warn "прошлая версия не умеет писать в нынешний журнал действий. Камеры будут записываться,
но до обновления нельзя будет сохранять и удалять видео и менять настройки"
  fi
  ask_yes "Вернуть прошлую версию?" || die "отменено, ничего не изменено"

  HINT="Возврат не закончен. Запустите ещё раз: sudo ptmk rollback"
  stop_system
  # with the system stopped: the last entries are in the -wal file
  [ ! -e "$CONFIG_DIR" ] || keep_newest_log "$CONFIG_DIR" "$restore/config" "$image" other
  now=$(new_path "$PTMK_ROOT/backups/$(date +%Y%m%d-%H%M%S)-before-rollback")
  mkdir -p "$now"
  cp "$ENV_FILE" "$COMPOSE_FILE" "$now/" 2>/dev/null || true
  save_state "ROLLBACK_ASIDE=$now"
  [ ! -e "$CONFIG_DIR" ] || mv -T "$CONFIG_DIR" "$now/config"
  mv -T "$restore/config" "$CONFIG_DIR"
  rm -rf "$restore"
  write_file "$ENV_FILE" < "$backup/.env"
  write_file "$COMPOSE_FILE" < "$backup/docker-compose.yml"
  sync
  apply_current_address
  start_system
  wait_healthy
  save_state "INSTALLED_IMAGE=$image" "INSTALLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "KIT_BUILT_AT=$(state PREVIOUS_KIT_BUILT_AT)" "UPDATE_TO=" "OLD_IMAGE=" "ROLLBACK_ASIDE=" \
    "RUNNING_BUILT_AT=$(state PREVIOUS_KIT_BUILT_AT)" \
    "PREVIOUS_IMAGE=" "PREVIOUS_BACKUP=" "PREVIOUS_KIT_BUILT_AT="
  write_copy_state
  remove_stray_images
  HINT=""
  log "Прошлая версия работает: ${image#*:}"
  show_address
}

apply_current_address() {
  ADDRESS=$(state ADDRESS)
  [ -z "$ADDRESS" ] || apply_address
}

cmd_address() {
  need_root
  take_lock
  [ -f "$CONFIG_DIR/config.yml" ] || die "система не установлена"
  choose_address
  apply_address
  docker restart -t 60 "$CONTAINER" >/dev/null || die "система не перезапустилась"
  wait_healthy
  show_address
}

cmd_status() {
  need_root
  [ -d "$PTMK_ROOT" ] || die "система не установлена"
  local health ok=yes live_log
  log "Состояние"
  if mountpoint -q "$PTMK_ARCHIVE" && [ -f "$PTMK_ARCHIVE/.ptmk-archive" ]; then
    say "  диск записей:  подключён, свободно $(df -Ph "$PTMK_ARCHIVE" | awk 'NR==2 { print $4 }')"
  else
    ok=no
    say "  диск записей:  НЕ ПОДКЛЮЧЁН, запись не идёт. Проверьте кабели диска и питание"
  fi
  health=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONTAINER" 2>/dev/null || true)
  case "$health" in
    "running healthy") say "  программа:     работает" ;;
    "running starting") ok=no; say "  программа:     запускается, подождите 5 минут" ;;
    *) ok=no; say "  программа:     НЕ РАБОТАЕТ (${health:-не запущена})" ;;
  esac
  say "  версия:        $(value "$ENV_FILE" PTMK_IMAGE)"
  [ -z "$(state UPDATE_TO)" ] || say "  обновление до $(state UPDATE_TO) не закончено"
  say "  время:         $(local_time '+%d.%m.%Y %H:%M')"
  if archive_ready; then show_last_copy || ok=no; else say "  копия настроек: неизвестно, диск записей не подключён"; fi
  show_second || ok=no
  if [ -f "$ENV_FILE" ] && [ -d "$CONFIG_DIR" ]; then
    live_log=$(log_of "$CONFIG_DIR" "$(value "$ENV_FILE" PTMK_IMAGE)")
    case "$live_log" in
      damaged)
        ok=no
        say "  журнал действий: ПОВРЕЖДЁН на этом компьютере. Камеры записывают, но сохранение и удаление видео и изменение настроек недоступны. Позвоните в поддержку" ;;
      unknown)
        say "  журнал действий: проверить не удалось (Docker не отвечает), состояние неизвестно" ;;
    esac
  fi
  if grep -qxF "$(state ADDRESS)" <<<"$(ip -4 -o addr show scope global | awk '{ split($4, a, "/"); print a[1] }')"; then
    say "  адрес:         https://$(state ADDRESS):8971"
  else
    ok=no
    say "  адрес:         сменился, был $(state ADDRESS). Выполните: sudo ptmk address"
  fi
  [ "$ok" = yes ] || exit 1
}

cmd_uninstall() {
  need_root
  take_lock
  [ -d "$PTMK_ROOT" ] || [ -e /etc/systemd/system/ptmk.service ] || die "система не установлена"
  say "Программа будет удалена с этого компьютера."
  say "Записи, настройки, пользователи, камеры и журнал действий останутся на диске архива:"
  say "при новой установке их можно вернуть."
  ask "Чтобы продолжить, введите большими буквами DELETE или УДАЛИТЬ"
  case "$REPLY" in DELETE|УДАЛИТЬ) ;; *) die "отменено, ничего не удалено" ;; esac

  local archive=no kept="" erased=no name images second
  second=$(state SECOND_ID)
  name="$(date +%Y%m%d-%H%M%S)-uninstall"
  images=$(printf '%s\n' "$(state INSTALLED_IMAGE)" "$(state PREVIOUS_IMAGE)" "$(value "$ENV_FILE" PTMK_IMAGE)" | sort -u)
  stop_system
  if mountpoint -q "$PTMK_ARCHIVE" && [ -f "$PTMK_ARCHIVE/.ptmk-archive" ]; then archive=yes; fi

  if [ -f "$CONFIG_DIR/config.yml" ]; then
    kept="$PTMK_ROOT"
    if [ "$archive" = yes ] && copy_settings "$name"; then
      if copy_to_archive; then kept=""; fi
    fi
  fi

  if [ "$archive" = yes ]; then
    ask "Стереть и записи видео? Чтобы стереть, введите ERASE-ARCHIVE или СТЕРЕТЬ-АРХИВ. Чтобы оставить, введите нет"
    case "$REPLY" in
      ERASE-ARCHIVE|СТЕРЕТЬ-АРХИВ)
        if find "$PTMK_ARCHIVE/recordings" -xdev -mindepth 1 -delete; then erased=yes; else warn "стёрты не все записи"; fi ;;
    esac
  fi

  systemctl disable ptmk.service >/dev/null 2>&1 || true
  systemctl disable --now ptmk-backup.timer >/dev/null 2>&1 || true
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  docker network rm palantirtmk_default >/dev/null 2>&1 || true
  local image
  for image in $images; do
    case "$image" in palantirtmk:*|*/palantirtmk:*) docker rmi "$image" >/dev/null 2>&1 || true ;; esac
  done
  remove_stray_images
  rm -f /etc/systemd/system/ptmk{,-backup}.service /etc/systemd/system/ptmk-backup.timer /usr/local/bin/ptmk
  edit_fstab
  if [ "$archive" = yes ]; then
    if umount "$PTMK_ARCHIVE"; then rmdir "$PTMK_ARCHIVE" || true; else warn "диск архива занят, он отключится после перезагрузки"; fi
  fi

  log "Программа удалена, Docker оставлен"
  if [ -n "$kept" ]; then
    # no checked copy on the archive disk: this is the only one
    mv -T "$PTMK_ROOT" "$PTMK_ROOT-$name"
    say "  Настройки, пользователи и журнал действий не скопированы на диск архива и остались в $PTMK_ROOT-$name"
    say "  Чтобы офис их получил: скопируйте эту папку на USB-накопитель и передайте накопитель в офис."
  else
    rm -rf --one-file-system "$PTMK_ROOT"
    [ "$archive" = no ] || say "  Настройки, пользователи и журнал действий сохранены на диске архива, в папке ptmk-settings."
  fi
  if [ "$erased" = yes ]; then
    say "  Записи видео стёрты."
  elif [ "$archive" = yes ]; then
    say "  Записи видео остались на диске архива."
  else
    say "  Диск архива не был подключён, его не трогал."
  fi
  if [ -n "$second" ]; then
    say "  Вторая копия осталась на своём месте, в папке $FOLDER-$second. В ней пароли камер и пользователей."
  fi
}

cmd_support_info() {
  need_root
  local out dir
  make_tmp
  dir="$TMP/report"
  mkdir -p "$dir"
  out="ptmk-support-$(date +%Y%m%d-%H%M%S).tar.gz"
  say "Собираю сведения для поддержки без паролей и настроек камер..."
  # passwords and logins in camera addresses never leave the computer
  hide() { sed -E 's/Password: .*/Password: <скрыт>/; s#://[^/@ ]*@#://<скрыт>@#g'; }
  {
    date -Is; uname -a; cat /etc/os-release; free -h; timeout -k 5 30 df -h
    lsblk -o NAME,SIZE,TYPE,FSTYPE,MODEL,SERIAL,MOUNTPOINTS
    findmnt --mountpoint "$PTMK_ARCHIVE" || echo "archive not mounted"
    cat "$STATE_FILE" "$ENV_FILE"; ls -la "$PTMK_ROOT/backups" "$SETTINGS_ON_ARCHIVE"
    cat "$PTMK_ROOT/backup-error" "$PTMK_ROOT/second-error" "$PTMK_ROOT/second-last"; systemctl list-timers ptmk-backup.timer --no-pager
    systemctl status ptmk.service docker.service --no-pager
    docker version; docker ps -a; docker images
  } 2>&1 | hide > "$dir/system.txt" || true
  { docker logs --tail 5000 "$CONTAINER" 2>&1 || true; } | hide > "$dir/container.txt"
  { journalctl -u ptmk.service -u ptmk-backup.service -u docker.service --no-pager -n 2000 2>&1 || true; } | hide > "$dir/journal.txt"
  tar -czf "$out" -C "$dir" system.txt container.txt journal.txt
  [ -z "${SUDO_UID:-}" ] || chown "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$out"
  say "Готово: $(pwd)/$out"
}

main() {
  case "${1:-install}" in
    install|update) cmd_install ;;
    status) cmd_status ;;
    address) cmd_address ;;
    rollback) cmd_rollback ;;
    backup) cmd_backup ;;
    nightly) cmd_nightly ;;
    copies) cmd_copies ;;
    second-copy) cmd_second_copy ;;
    second-run) cmd_second_run "${2:-}" ;;
    second-look) cmd_second_look "${2:-}" ;;
    uninstall) cmd_uninstall ;;
    support-info) cmd_support_info ;;
    *) sed -n '2,14p' "${BASH_SOURCE[0]}"; exit 1 ;;
  esac
}

# the tests load the functions without running a command
if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
