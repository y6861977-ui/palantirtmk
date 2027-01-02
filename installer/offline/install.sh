#!/usr/bin/env bash
# palantirtmk installer for a fresh Debian 12, Debian 13 or Ubuntu 24.04.
#
# From the USB kit:   sudo bash install.sh        install, or update
# On the server:      sudo ptmk status            is everything working?
#                     sudo ptmk address           the server got a new address
#                     sudo ptmk check             measure it for the acceptance certificate
#                     sudo ptmk backup            copy the settings to the archive disk now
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

TMP=""
HINT=""
FAILED_AT=""
REASON=""
IN_BACKUP=""
HALF_COPY=""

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
  df -Pm "$path" | awk 'NR==2 { print $4 }'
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
  if grep -qvE '^[0-9a-f]{64}  \./[A-Za-z0-9._/-]+$' "$KIT_DIR/SHA256SUMS" || grep -qF '..' "$KIT_DIR/SHA256SUMS"; then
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
peek() { # peek <device> <type>; result in PEEK, OLD_ARCHIVE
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
  umount "$TMP/peek" || die "не смог отключить $1 после просмотра"
}

disk_id() { lsblk -bdnro SIZE,MODEL,SERIAL,WWN "$1"; }

# inspect_disk <dev>: REFUSE says why the disk must not be used (empty: usable),
# CONTENT what is on it, OLD_ARCHIVE whether it is our own archive
inspect_disk() {
  local dev="$1" node type sigs sig parttype blank types mounts size nodes
  REFUSE="" CONTENT="" OLD_ARCHIVE=no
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
  sync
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
  tar -czpf "$part/config.tgz" --exclude=config/action_log/reserve.bin -C "$PTMK_ROOT" config || return 1
  finish_copy "$part" || { warn "копия настроек не прошла проверку, база данных может быть повреждена"; return 1; }
  mv -T "$part" "$BACKUP"
}

# ---------------------------------------------------------------------------
# copies on the archive disk, for the day when the system disk dies
# ---------------------------------------------------------------------------
archive_ready() { mountpoint -q "$PTMK_ARCHIVE" && [ -f "$PTMK_ARCHIVE/.ptmk-archive" ]; }

# names of the copies, oldest first; the names begin with the time
copies() { # copies [pattern]
  [ -d "$SETTINGS_ON_ARCHIVE" ] || return 0
  find "$SETTINGS_ON_ARCHIVE" -mindepth 1 -maxdepth 1 -type d ! -name '*.part' -name "${1:-*}" -printf '%f\n' | LC_ALL=C sort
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
  cp -R "$BACKUP" "$part" && sync && cmp -s "$BACKUP/config.tgz" "$part/config.tgz" || return 1
  mv -T "$part" "$target"
}

# Drop old nightly copies, but never the only copy of entries of the action log:
# a copy whose log is not continued by the present one is renamed and stays.
# drop_nightly <how many to keep>
drop_nightly() {
  local name log
  while read -r name; do
    log=$(value "$SETTINGS_ON_ARCHIVE/$name/info.env" LOG)
    if [ "$log" = none ] || { [ -n "$log" ] && [ "$log" != damaged ] \
      && log_knows "$CONFIG_DIR" "$(value "$ENV_FILE" PTMK_IMAGE)" "$log"; }; then
      rm -rf --one-file-system "${SETTINGS_ON_ARCHIVE:?}/$name"
    else
      mv -T "$SETTINGS_ON_ARCHIVE/$name" "$(new_path "$SETTINGS_ON_ARCHIVE/${name%-nightly*}-kept")"
    fi
  done < <(copies '*-nightly*' | head -n "-$1")
}

# a copy while the system is recording
nightly_copy() {
  local size part keep image name
  archive_ready || die "диск записей не подключён"
  mkdir -p "$SETTINGS_ON_ARCHIVE"
  find "$SETTINGS_ON_ARCHIVE" -mindepth 1 -maxdepth 1 -name '*.part' -exec rm -rf --one-file-system {} +
  # needed for a moment: the copy, its archive and the unpacked check
  size=$(( $(du -sm "$CONFIG_DIR" 2>/dev/null | cut -f1) * 3 ))
  keep=$((KEEP_NIGHTLY - 1))
  while ! archive_has_room "$size"; do
    [ "$keep" -ge 1 ] || die "на диске записей мало места для копии, нужно $((size + 2048)) МБ"
    drop_nightly "$keep"
    keep=$((keep - 1))
  done
  image=$(value "$ENV_FILE" PTMK_IMAGE)
  name=$(new_path "$SETTINGS_ON_ARCHIVE/$(date +%Y%m%d-%H%M%S)-nightly")
  part="$name.part"
  HALF_COPY="$part"
  mkdir -p "$part/snapshot" || die "диск записей не принимает файлы"
  docker rm -f ptmk-copy >/dev/null 2>&1 || true
  settings_tool "$image" --name ptmk-copy -v "$CONFIG_DIR:/from" -v "$part/snapshot:/to" -- snapshot /from /to/config >/dev/null \
    || die "копия не получилась, база данных может быть повреждена"
  tar -czpf "$part/config.tgz" -C "$part/snapshot" config || die "копия не записалась"
  rm -rf "$part/snapshot"
  finish_copy "$part" || die "копия не прошла проверку"
  mv -T "$part" "$name" || die "копия не записалась"
  sync
  drop_nightly "$KEEP_NIGHTLY"
  rm -f "$PTMK_ROOT/backup-error"
  say "  Копия настроек, пользователей и журнала действий: $name"
}

cmd_backup() {
  need_root
  take_lock 7200
  [ -f "$CONFIG_DIR/config.yml" ] && [ -f "$ENV_FILE" ] || die "система не установлена"
  IN_BACKUP=yes
  nightly_copy
}

# run by ptmk-backup.timer: only if there is no finished copy since the last 03:30
cmd_nightly() {
  local due created last
  need_root
  due=$(date -d "today 03:30" +%s)
  [ "$due" -le "$(date +%s)" ] || due=$(date -d "yesterday 03:30" +%s)
  if archive_ready; then
    last=$(copies '*-nightly*' | tail -n 1)
    [ -z "$last" ] || created=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" CREATED)
    if [ "${created:-0}" -ge "$due" ]; then say "  Копия за эту ночь уже есть."; return 0; fi
  fi
  cmd_backup
}

show_last_copy() { # for "ptmk status"; 1: there is something to do
  local last created hours text log
  last=$(copies | grep -v -e '-kept' | tail -n 1 || true)
  if [ -z "$last" ]; then
    say "  копия настроек: НЕТ. Сделайте: sudo ptmk backup"
    return 1
  fi
  created=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" CREATED)
  hours=$(( ($(date +%s) - ${created:-0}) / 3600 ))
  text="$hours ч назад"
  [ "$hours" -ge 1 ] || text="меньше часа назад"
  [ "$hours" -lt 48 ] || text="$((hours / 24)) дн. назад"
  log=$(value "$SETTINGS_ON_ARCHIVE/$last/info.env" LOG)
  if [ "$log" = damaged ]; then
    say "  журнал действий: ПОВРЕЖДЁН. Позвоните в поддержку"
    return 1
  elif [ "$hours" -ge 50 ]; then
    say "  копия настроек: СТАРАЯ, $text. $(cat "$PTMK_ROOT/backup-error" 2>/dev/null || true)"
    say "                 Сделайте новую: sudo ptmk backup"
    return 1
  fi
  say "  копия настроек: $text, проверена, на диске записей"
}

# asked with the other questions, done after the program is loaded
ask_old_settings() {
  RESTORE=""
  # no settings yet, so no earlier attempt has shown or restored a password
  [ -e "$CONFIG_DIR/config.yml" ] || save_state "PASSWORD_SHOWN="
  [ ! -e "$CONFIG_DIR/config.yml" ] && [ -d "$SETTINGS_ON_ARCHIVE" ] || return 0
  local name last="" built log
  # the newest copy that is complete
  while read -r name; do
    if ( cd "$SETTINGS_ON_ARCHIVE/$name" && sha256sum -c --quiet --strict config.sha256 ) >/dev/null 2>&1; then
      last="$SETTINGS_ON_ARCHIVE/$name"
      break
    fi
    warn "копия $name повреждена, беру более старую"
  done < <(copies | tac)
  [ -n "$last" ] || return 0
  log "Настройки прошлой установки"
  built=$(value "$last/info.env" KIT_BUILT_AT)
  if [[ "$built" > "$KIT_BUILT_AT" ]]; then
    die "на диске настройки более новой версии ($(value "$last/info.env" IMAGE)). Попросите набор этой версии или новее"
  fi
  log=$(value "$last/info.env" LOG)
  say "  На диске архива есть копия от $(TZ='<+05>-5' date -d "@$(value "$last/info.env" CREATED)" '+%d.%m.%Y %H:%M')."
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
  if ask_yes "Вернуть настройки?"; then RESTORE="$last"; fi
}

restore_old_settings() {
  [ -n "$RESTORE" ] || return 0
  local aside=""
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
  rm -rf "$PTMK_ROOT/config.restore"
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
Description=palantirtmk copy of the settings on the archive disk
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
  ( nightly_copy ) || warn "первая копия настроек не получилась. Повторите позже: sudo ptmk backup"
  log "Готово"
  case "$(state PASSWORD_SHOWN)" in
    restored) say "  Входите с прежними именами и паролями." ;;
    "") warn "первый пароль не найден. Позвоните в поддержку, не подключая камеры" ;;
  esac
  show_address
  say ""
  say "  После отключения света система включится сама, если это настроено в BIOS."
  say "  Проверить её состояние: sudo ptmk status"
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

  local archive=no kept="" erased=no name images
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
    date -Is; uname -a; cat /etc/os-release; free -h; df -h
    lsblk -o NAME,SIZE,TYPE,FSTYPE,MODEL,SERIAL,MOUNTPOINTS
    findmnt --mountpoint "$PTMK_ARCHIVE" || echo "archive not mounted"
    cat "$STATE_FILE" "$ENV_FILE"; ls -la "$PTMK_ROOT/backups" "$SETTINGS_ON_ARCHIVE"
    cat "$PTMK_ROOT/backup-error"; systemctl list-timers ptmk-backup.timer --no-pager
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
    uninstall) cmd_uninstall ;;
    support-info) cmd_support_info ;;
    *) sed -n '2,12p' "${BASH_SOURCE[0]}"; exit 1 ;;
  esac
}

# the tests load the functions without running a command
if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
