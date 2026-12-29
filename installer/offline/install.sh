#!/usr/bin/env bash
# palantirtmk offline installer for a fresh Debian or Ubuntu server.
#
# Runs with sudo from the USB kit directory, no internet needed:
#   sudo ./install.sh            install, or update if already installed
#   sudo ./install.sh update     update from a newer kit
#   sudo ./install.sh rollback   go back to the version before the last update
#   sudo ./install.sh uninstall  remove the system, keep the recordings
#   sudo ./install.sh support-info
#                                collect a support report without passwords
#
# User-facing messages are in Russian because the installer person speaks
# Russian. Paths can be overridden with PTMK_ROOT and PTMK_ARCHIVE for tests.

set -euo pipefail
IFS=$'\n\t'

PTMK_ROOT="${PTMK_ROOT:-/opt/palantirtmk}"
PTMK_ARCHIVE="${PTMK_ARCHIVE:-/mnt/ptmk-archive}"
CONTAINER="palantirtmk"
COMPOSE_FILE="$PTMK_ROOT/compose/docker-compose.yml"
STATE_FILE="$PTMK_ROOT/state.env"

# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
say() { printf '%s\n' "$*"; }
warn() { printf 'ВНИМАНИЕ: %s\n' "$*" >&2; }
die() { printf 'ОШИБКА: %s\n' "$*" >&2; exit 1; }
ask() {
  # ask "prompt" "default"; leaves the answer in the global ASK_REPLY
  local prompt="$1" default="${2:-}"
  ASK_REPLY=""
  if [ -n "$default" ]; then
    read -r -p "$prompt [$default]: " ASK_REPLY || true
    ASK_REPLY="${ASK_REPLY:-$default}"
  else
    read -r -p "$prompt: " ASK_REPLY || true
  fi
}
ASK_REPLY=""

# the kit root is the parent of this script's directory: scripts/install.sh
# and kit.env, config/, compose/ all live in the kit root
KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

log() { say "==> $*"; }

# ---------------------------------------------------------------------------
# kit integrity
# ---------------------------------------------------------------------------
require_kit() {
  [ -f "$KIT_DIR/kit.env" ] || die "файл kit.env не найден в корне набора. Запускайте установку и обновление из каталога набора на USB-накопителе"
  # shellcheck disable=SC1091
  . "$KIT_DIR/kit.env"
  [ -n "${IMAGE:-}" ] || die "в kit.env не задан образ IMAGE"
  case "$IMAGE" in
    *:latest) die "набор содержит тег latest вместо точной версии, соберите набор заново" ;;
  esac
}

verify_checksums() {
  log "Проверка целостности набора (SHA256)"
  ( cd "$KIT_DIR" && sha256sum -c SHA256SUMS --quiet ) \
    || die "контрольные суммы не совпали. Набор повреждён или не дописан на USB-накопитель. Скопируйте его заново"
}

# ---------------------------------------------------------------------------
# preflight checks
# ---------------------------------------------------------------------------
preflight() {
  log "Проверка компьютера"

  [ "$(id -u)" -eq 0 ] || die "запустите установщик через sudo от имени root"

  [ "$(uname -m)" = "x86_64" ] \
    || die "нужен 64-разрядный процессор x86_64, а здесь: $(uname -m)"

  if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    case "${ID:-}" in
      debian|ubuntu) say "  система: ${PRETTY_NAME:-$ID}" ;;
      *) die "нужна свежая Debian или Ubuntu, а здесь: ${PRETTY_NAME:-$ID}" ;;
    esac
  else
    warn "файл /etc/os-release не найден, продолжаю осторожно"
  fi

  if ! grep -qw avx /proc/cpuinfo; then
    die "процессор без набора команд AVX. Система не заработает, нужен другой компьютер"
  fi
  grep -qw avx2 /proc/cpuinfo \
    || warn "процессор без AVX2, число камер будет небольшим"

  local mem_kb
  mem_kb=$(awk '/^MemTotal:/{print $2}' /proc/meminfo)
  if [ "$mem_kb" -lt 8388608 ]; then
    die "памяти меньше 8 ГБ ($(( mem_kb / 1024 / 1024 )) ГБ). Нужно минимум 8 ГБ, для 8 камер и больше: 16 ГБ"
  elif [ "$mem_kb" -lt 16777216 ]; then
    warn "памяти $(( mem_kb / 1024 / 1024 )) ГБ; для 8 камер и больше рекомендуется 16 ГБ"
  fi

  local need_kb free_kb img_kb
  img_kb=$(du -k "$KIT_DIR/image.tar" | awk '{print $1}')
  need_kb=$(( img_kb + img_kb / 2 ))
  mkdir -p "$PTMK_ROOT"
  free_kb=$(df -k --output=avail "$PTMK_ROOT" | tail -n1 | tr -dc '0-9')
  if ! [ "${free_kb:-0}" -ge "$need_kb" ] 2>/dev/null; then
    die "на системном диске мало места: нужно не меньше $(( need_kb / 1024 / 1024 )) ГБ свободно, чтобы загрузить образ"
  fi

  check_ports
}

check_ports() {
  command -v ss >/dev/null 2>&1 || { warn "команды ss нет, занятость портов не проверяю"; return 0; }
  local spec proto port
  for spec in tcp:8971 tcp:8555 udp:8555; do
    proto="${spec%%:*}"
    port=":${spec##*:}"
    if ss -H -ln | awk -v p="$port" -v pr="$proto" '$1 == pr && index($5, p) { found=1 } END { exit !found }'; then
      die "порт ${spec##*:}/${proto} уже занят другой программой. Остановите её или перенастройте"
    fi
  done
  say "  порты 8971 и 8555 (tcp и udp) свободны"
}

# ---------------------------------------------------------------------------
# docker
# ---------------------------------------------------------------------------
docker_cmd() { docker "$@"; }

install_docker_if_needed() {
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    say "  Docker уже установлен, пропускаю установку пакетов"
  else
    log "Установка Docker Engine из пакетов набора"
    local tgz
    tgz=$(find "$KIT_DIR/docker" -maxdepth 1 -name 'docker-*.tgz' | head -n1)
    [ -n "$tgz" ] || die "в наборе нет пакетов Docker (docker/docker-*.tgz)"
    tar -xzf "$tgz" -C /usr/local/ --strip-components=1
    chmod +x /usr/local/bin/docker* /usr/local/bin/containerd* /usr/local/bin/runc 2>/dev/null || true
    install_compose_plugin
    write_docker_service
    if command -v systemctl >/dev/null 2>&1; then
      systemctl daemon-reload || warn "systemctl daemon-reload не сработал"
      systemctl enable --now docker.service || warn "не смог включить службу docker, проверьте вручную"
    else
      warn "systemctl не найден: создайте службу docker вручную или запустите dockerd"
    fi
  fi
  docker info >/dev/null 2>&1 || die "Docker не работает. Смотрите журнал: journalctl -u docker"
}

install_compose_plugin() {
  mkdir -p /usr/local/lib/docker/cli-plugins
  cp "$KIT_DIR/docker/docker-compose-linux-x86_64" \
     /usr/local/lib/docker/cli-plugins/docker-compose
  chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
}

write_docker_service() {
  cat > /etc/systemd/system/docker.service <<'EOF'
[Unit]
Description=Docker Application Container Engine
Documentation=https://docs.docker.com
After=network-online.target docker.socket firewalld.service containerd.service time-set.target
Wants=network-online.target containerd.service
Requires=docker.socket

[Service]
Type=notify
ExecStart=/usr/local/bin/dockerd -H fd:// --containerd=/run/containerd/containerd.sock
ExecReload=/bin/kill -s HUP $MAINPID
TimeoutStartSec=0
RestartSec=2
Restart=always
StartLimitBurst=3
LimitNPROC=infinity
LimitCORE=infinity
TasksMax=infinity
Delegate=yes
KillMode=process
OOMScoreAdjust=-500

[Socket]
ListenStream=/var/run/docker.sock
SocketMode=0660

[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/docker.socket <<'EOF'
[Unit]
Description=Docker Socket for the API

[Socket]
ListenStream=/var/run/docker.sock
SocketMode=0660

[Install]
WantedBy=sockets.target
EOF
}

load_image() {
  log "Загрузка образа $IMAGE"
  if docker image inspect "$IMAGE" >/dev/null 2>&1; then
    say "  образ $IMAGE уже загружен"
  else
    docker load -i "$KIT_DIR/image.tar"
  fi
}

# ---------------------------------------------------------------------------
# archive disk
# ---------------------------------------------------------------------------
system_disk() {
  local root_src
  root_src=$(findmnt -n -o SOURCE / 2>/dev/null | sed 's/\[.*//') || return 0
  lsblk -n -o PKNAME "$root_src" 2>/dev/null | head -n1
}

list_disks() {
  lsblk -d -p -o NAME,MODEL,SIZE,TYPE | awk 'NR==1 || $NF=="disk"'
}

choose_archive_disk() {
  log "Выбор диска для записей (архива видео)"
  say "Видео пишется на отдельный диск. Вот диски компьютера:"
  list_disks | sed 's/^/  /'
  local sys
  sys="$(system_disk)"
  if [ -n "$sys" ]; then
    say "  диск $sys — системный, его выбирать нельзя"
  fi

  local dev fstype
  while true; do
    ask "Введите имя диска для записей (например /dev/sdb), без него установка невозможна"
    dev="$ASK_REPLY"
    case "$dev" in
      /dev/*) ;;
      *) die "укажите диск целиком, например /dev/sdb" ;;
    esac
    [ -b "$dev" ] || { warn "такого диска нет: $dev"; continue; }
    [ "$(lsblk -n -o TYPE "$dev" | head -n1)" = "disk" ] || { warn "$dev — не целый диск, а его часть"; continue; }
    if [ -n "$sys" ] && [ "$(lsblk -n -o NAME "/dev/$sys" 2>/dev/null | head -n1)" = "$(lsblk -n -o NAME "$dev" | head -n1)" ]; then
      die "это системный диск. Видео на него нельзя: при поломке пропадёт и система, и архив"
    fi
    local min_bytes size_bytes
    min_bytes=$(( ${PTMK_MIN_DISK_GB:-100} * 1024 * 1024 * 1024 ))
    size_bytes=$(lsblk -b -n -o SIZE "$dev" | head -n1 | tr -dc '0-9')
    if [ "${size_bytes:-0}" -lt "$min_bytes" ]; then
      die "диск $dev слишком маленький ($(lsblk -n -o SIZE "$dev" | head -n1)). Для записей нужно минимум ${PTMK_MIN_DISK_GB:-100} ГБ, берите диск по таблице из документации"
    fi

    if [ -n "$(lsblk -n -o TYPE "$dev" | tail -n +2)" ]; then
      say "На диске есть разделы:"
      lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT "$dev" | sed 's/^/  /'
      ask "Чтобы стереть диск $dev целиком и отдать его под записи, введите СТЕРЕТЬ. Пустой ввод — выбрать другой диск"
      if [ "$ASK_REPLY" = "СТЕРЕТЬ" ]; then
        format_archive_disk "$dev"
      else
        continue
      fi
    else
      fstype=$(lsblk -n -o FSTYPE "$dev" | head -n1)
      if [ -z "$fstype" ]; then
        say "Диск $dev пустой."
        ask "Чтобы отформатировать его в ext4 под записи, введите СТЕРЕТЬ"
        [ "$ASK_REPLY" = "СТЕРЕТЬ" ] || die "без диска записей установка не продолжается"
        format_archive_disk "$dev"
      elif [ "$fstype" = "ext4" ]; then
        say "На диске $dev уже файловая система ext4, данные на нём сохранятся."
        ask "Использовать его под записи? введите ДА" "ДА"
        [ "$ASK_REPLY" = "ДА" ] || continue
      else
        warn "на диске файловая система $fstype, а не ext4"
        ask "Чтобы стереть диск и отформатировать в ext4, введите СТЕРЕТЬ. Пустой ввод — выбрать другой диск"
        if [ "$ASK_REPLY" = "СТЕРЕТЬ" ]; then
          format_archive_disk "$dev"
        else
          continue
        fi
      fi
    fi
    break
  done

  ARCHIVE_DEV="$dev"
  mount_archive_disk
}

format_archive_disk() {
  local dev="$1"
  command -v mkfs.ext4 >/dev/null 2>&1 || die "нет команды mkfs.ext4 (пакет e2fsprogs)"
  say "Стираю диск $dev и создаю файловую систему ext4 с меткой PTMK-ARCHIVE"
  umount "$dev" 2>/dev/null || true
  wipefs -a "$dev" >/dev/null 2>&1 || true
  mkfs.ext4 -q -F -L PTMK-ARCHIVE -m 0 "$dev"
}

mount_archive_disk() {
  local dev="$ARCHIVE_DEV" uuid
  uuid=$(blkid -s UUID -o value "$dev")
  [ -n "$uuid" ] || die "не нашёл UUID диска $dev"

  mkdir -p "$PTMK_ARCHIVE"
  # replace our previous fstab line, keep everything else untouched
  if [ -f /etc/fstab ]; then
    grep -v " $PTMK_ARCHIVE " /etc/fstab > /etc/fstab.ptmk-new || true
    cat /etc/fstab.ptmk-new > /etc/fstab
    rm -f /etc/fstab.ptmk-new
  fi
  echo "UUID=$uuid $PTMK_ARCHIVE ext4 nofail,noatime,x-systemd.device-timeout=5 0 2" >> /etc/fstab

  if ! grep -q "$PTMK_ARCHIVE" < <(findmnt -rn --target "$PTMK_ARCHIVE"); then
    mount "$PTMK_ARCHIVE" || die "не смог примонтировать $dev к $PTMK_ARCHIVE"
  fi
  touch "$PTMK_ARCHIVE/.ptmk-archive"
  mkdir -p "$PTMK_ARCHIVE/recordings"
  say "  диск записей: $dev смонтирован в $PTMK_ARCHIVE"
}

# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
camera_profile() {
  log "Размер памяти и кэша под число камер"
  ask "Сколько камер будет (примерно): 4, 8 или 16?" "8"
  local n="${ASK_REPLY:-8}"
  case "$n" in
    ''|*[!0-9]*) die "введите число камер, например 8" ;;
  esac
  PTMK_SHM_SIZE="$(( n * 128 ))m"
  PTMK_CACHE_SIZE="$(( n / 4 + 1 ))g"
  say "  камер: $n, общая память образов: $PTMK_SHM_SIZE, кэш: $PTMK_CACHE_SIZE"
}

write_compose_env() {
  mkdir -p "$PTMK_ROOT/compose" "$PTMK_ROOT/config" "$PTMK_ROOT/backups" "$PTMK_ROOT/scripts"
  cat > "$PTMK_ROOT/compose/.env" <<EOF
PTMK_IMAGE=$IMAGE
PTMK_SHM_SIZE=${PTMK_SHM_SIZE:-512m}
PTMK_CACHE_SIZE=${PTMK_CACHE_SIZE:-2g}
EOF
}

install_config() {
  if [ -f "$PTMK_ROOT/config/config.yml" ]; then
    say "  файл настроек config.yml уже есть, оставляю как есть"
  else
    cp "$KIT_DIR/config/config.yml" "$PTMK_ROOT/config/config.yml"
  fi
  # the installer scripts themselves, so ptmk works on the server
  cp "$KIT_DIR/scripts/install.sh" "$PTMK_ROOT/scripts/install.sh"
  cp "$KIT_DIR/scripts/ptmk" "$PTMK_ROOT/scripts/ptmk"
  chmod +x "$PTMK_ROOT/scripts/install.sh" "$PTMK_ROOT/scripts/ptmk"
  ln -sf "$PTMK_ROOT/scripts/ptmk" /usr/local/bin/ptmk
  write_guard_script
}

write_guard_script() {
  cat > "$PTMK_ROOT/scripts/guard-and-start.sh" <<'EOF'
#!/usr/bin/env bash
# Start palantirtmk only when the archive disk is really mounted.
# Without this check a missing disk would send recordings to the
# system disk through the empty mount point.
set -euo pipefail
ARCHIVE="${PTMK_ARCHIVE}"
ROOT="${PTMK_ROOT}"

if ! findmnt -rn --target "$ARCHIVE" | grep -q " $ARCHIVE "; then
  echo "ptmk: диск записей не смонтирован в $ARCHIVE, система не запускается" >&2
  logger -t ptmk "archive disk not mounted at $ARCHIVE, not starting" 2>/dev/null || true
  exit 1
fi
if [ ! -f "$ARCHIVE/.ptmk-archive" ]; then
  echo "ptmk: на диске в $ARCHIVE нет метки .ptmk-archive, система не запускается" >&2
  logger -t ptmk "marker .ptmk-archive missing on $ARCHIVE, not starting" 2>/dev/null || true
  exit 1
fi

docker compose -f "$ROOT/compose/docker-compose.yml" --env-file "$ROOT/compose/.env" up -d
EOF
  chmod +x "$PTMK_ROOT/scripts/guard-and-start.sh"
  # substitute the real paths (they only differ in tests)
  sed -i "s|ARCHIVE=\"\${PTMK_ARCHIVE}\"|ARCHIVE=\"$PTMK_ARCHIVE\"|; s|ROOT=\"\${PTMK_ROOT}\"|ROOT=\"$PTMK_ROOT\"|" \
    "$PTMK_ROOT/scripts/guard-and-start.sh"
}

install_service() {
  cat > /etc/systemd/system/ptmk.service <<EOF
[Unit]
Description=palantirtmk video system
Requires=docker.service
After=docker.service
ConditionPathExists=$COMPOSE_FILE

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$PTMK_ROOT/scripts/guard-and-start.sh
ExecStop=docker compose -f $COMPOSE_FILE --env-file $PTMK_ROOT/compose/.env down
TimeoutStartSec=900

[Install]
WantedBy=multi-user.target
EOF
  command -v systemctl >/dev/null 2>&1 || return 0
  systemctl daemon-reload || true
  systemctl enable ptmk.service || warn "не смог включить службу ptmk, проверьте вручную"
}

# ---------------------------------------------------------------------------
# start, wait, first password
# ---------------------------------------------------------------------------
compose() {
  docker compose -f "$COMPOSE_FILE" --env-file "$PTMK_ROOT/compose/.env" "$@"
}

start_system() {
  log "Запуск системы"
  if command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1; then
    systemctl restart ptmk.service || systemctl start ptmk.service
  else
    "$PTMK_ROOT/scripts/guard-and-start.sh"
  fi
}

wait_healthy() {
  say "  жду, пока система заработает (первый запуск занимает несколько минут)..."
  local deadline=$(( $(date +%s) + 1200 )) status
  while [ "$(date +%s)" -lt "$deadline" ]; do
    status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CONTAINER" 2>/dev/null || true)
    [ "$status" = healthy ] && return 0
    sleep 10
  done
  die "система не стала здоровой за 20 минут. Журнал: docker logs $CONTAINER; systemctl status ptmk"
}

show_first_password() {
  local first_run="$1"
  [ "$first_run" = yes ] || return 0
  local pw
  pw=$(docker logs "$CONTAINER" 2>&1 | grep -F 'Password:' | tail -n1 | sed 's/^.*Password: //; s/ \+\*\*\*.*$//; s/[[:space:]]*$//' || true)
  if [ -n "$pw" ]; then
    say ""
    say "  Первый пароль администратора (показываю один раз, запишите его):"
    say "    пользователь: admin"
    say "    пароль:       $pw"
    say ""
    say "  Пароль в файл не записывается. Смените его при первом входе."
  else
    warn "не нашёл первый пароль в журнале контейнера; смотрите: docker logs $CONTAINER"
  fi
}

show_address() {
  local ip
  ip=$(hostname -I 2>/dev/null | awk '{print $1}')
  [ -n "$ip" ] || ip="<адрес этого компьютера>"
  say ""
  say "  Адрес системы:  https://$ip:8971"
  say "  Браузер предупредит о сертификате: это нормально, продолжайте вход."
  say ""
}

# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
cmd_install() {
  require_kit
  verify_checksums
  preflight
  install_docker_if_needed
  load_image

  local first_run=yes
  if [ -f "$PTMK_ROOT/config/frigate.db" ]; then
    first_run=no
  fi

  if [ "$first_run" = yes ]; then
    choose_archive_disk
    camera_profile
    write_compose_env
    cp "$KIT_DIR/compose/docker-compose.yml" "$COMPOSE_FILE"
    install_config
    install_service
  else
    say "Система уже установлена: выполняю обновление из этого набора"
    cmd_update
    return 0
  fi

  start_system
  wait_healthy
  save_state "INSTALLED_IMAGE=$IMAGE" "INSTALLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  show_first_password "$first_run"
  show_address
  say "Готово. Если выключится свет, компьютер и система включатся сами."
}

# ---------------------------------------------------------------------------
# update
# ---------------------------------------------------------------------------
cmd_update() {
  require_kit
  verify_checksums
  [ -f "$COMPOSE_FILE" ] || die "система не установлена, запустите установщик сначала"
  install_docker_if_needed
  install_compose_plugin

  # shellcheck disable=SC1090
  . "$STATE_FILE" 2>/dev/null || true
  local current="${INSTALLED_IMAGE:-}"

  load_image
  if [ -n "$current" ] && [ "$current" != "$IMAGE" ] && docker image inspect "$current" >/dev/null 2>&1; then
    local ts backup_tag
    ts=$(date +%Y%m%d-%H%M%S)
    mkdir -p "$PTMK_ROOT/backups/$ts"
    log "Резервная копия настроек перед обновлением: backups/$ts"
    tar -czf "$PTMK_ROOT/backups/$ts/config.tgz" -C "$PTMK_ROOT" config
    backup_tag="palantirtmk-backup:${current#*:}"
    docker tag "$current" "$backup_tag" || true
    save_state "PREVIOUS_IMAGE=$current" "PREVIOUS_BACKUP_TAG=$backup_tag" "PREVIOUS_CONFIG_BACKUP=$PTMK_ROOT/backups/$ts/config.tgz"
  elif [ -z "$current" ]; then
    # nothing recorded yet; record the running image if there is one
    current=$(docker inspect -f '{{.Config.Image}}' "$CONTAINER" 2>/dev/null || true)
    if [ -n "$current" ] && [ "$current" != "$IMAGE" ]; then
      docker tag "$current" "palantirtmk-backup:${current#*:}" || true
      save_state "PREVIOUS_IMAGE=$current" "PREVIOUS_BACKUP_TAG=palantirtmk-backup:${current#*:}" "PREVIOUS_CONFIG_BACKUP="
    fi
  fi

  camera_profile_keep
  write_compose_env
  cp "$KIT_DIR/compose/docker-compose.yml" "$COMPOSE_FILE"
  install_config

  start_system
  wait_healthy
  save_state "INSTALLED_IMAGE=$IMAGE" "INSTALLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  show_address
  say "Обновление готово. Записи и настройки на месте. Откат, если понадобится: sudo ptmk rollback"
}

# keep the old shm/cache values on update; only ask on fresh installs
camera_profile_keep() {
  if [ -f "$PTMK_ROOT/compose/.env" ]; then
    # shellcheck disable=SC1090,SC1091
    . "$PTMK_ROOT/compose/.env"
  else
    camera_profile
  fi
}

save_state() {
  mkdir -p "$PTMK_ROOT"
  local tmp="$STATE_FILE.tmp"
  : > "$tmp"
  if [ -f "$STATE_FILE" ]; then
    cat "$STATE_FILE" >> "$tmp"
  fi
  local kv key
  for kv in "$@"; do
    key="${kv%%=*}"
    grep -v "^$key=" "$tmp" > "$tmp.2" || true
    mv "$tmp.2" "$tmp"
    echo "$kv" >> "$tmp"
  done
  mv "$tmp" "$STATE_FILE"
}

# ---------------------------------------------------------------------------
# rollback
# ---------------------------------------------------------------------------
cmd_rollback() {
  [ -f "$STATE_FILE" ] || die "система не установлена"
  # shellcheck disable=SC1090
  . "$STATE_FILE"
  [ -n "${PREVIOUS_BACKUP_TAG:-}" ] || die "откат невозможен: прошлой версии не найдено"
  docker image inspect "$PREVIOUS_BACKUP_TAG" >/dev/null 2>&1 \
    || die "образ прошлой версии не найден: $PREVIOUS_BACKUP_TAG"

  log "Откат к $PREVIOUS_IMAGE"
  compose down || true
  if [ -n "${PREVIOUS_CONFIG_BACKUP:-}" ] && [ -f "$PREVIOUS_CONFIG_BACKUP" ]; then
    ask "Вернуть также настройки, какими они были до обновления? ДА — вернуть, нет — оставить текущие" "ДА"
    if [ "$ASK_REPLY" = "ДА" ]; then
      rm -rf "$PTMK_ROOT/config"
      tar -xzf "$PREVIOUS_CONFIG_BACKUP" -C "$PTMK_ROOT"
    fi
  fi
  docker tag "$PREVIOUS_BACKUP_TAG" "$PREVIOUS_IMAGE"
  save_state "INSTALLED_IMAGE=$PREVIOUS_IMAGE"
  sed -i "s|^PTMK_IMAGE=.*|PTMK_IMAGE=$PREVIOUS_IMAGE|" "$PTMK_ROOT/compose/.env"
  start_system
  wait_healthy
  show_address
  say "Откат готово: теперь работает $PREVIOUS_IMAGE. Записи не тронуты."
}

# ---------------------------------------------------------------------------
# uninstall
# ---------------------------------------------------------------------------
cmd_uninstall() {
  [ -f "$COMPOSE_FILE" ] || die "система не установлена"
  # shellcheck disable=SC1090
  . "$STATE_FILE" 2>/dev/null || true
  say "Это удалит систему palantirtmk с компьютера. Записи видео по умолчанию сохраняются."
  ask "Чтобы продолжить, введите УДАЛИТЬ"
  [ "$ASK_REPLY" = "УДАЛИТЬ" ] || die "отменено"

  compose down 2>/dev/null || docker rm -f "$CONTAINER" 2>/dev/null || true
  if command -v systemctl >/dev/null 2>&1; then
    systemctl disable --now ptmk.service 2>/dev/null || true
  fi
  rm -f /etc/systemd/system/ptmk.service
  command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload || true

  if [ -f /etc/fstab ]; then
    grep -v " $PTMK_ARCHIVE " /etc/fstab > /etc/fstab.ptmk-new || true
    cat /etc/fstab.ptmk-new > /etc/fstab
    rm -f /etc/fstab.ptmk-new
  fi
  umount "$PTMK_ARCHIVE" 2>/dev/null || true
  rmdir "$PTMK_ARCHIVE" 2>/dev/null || true
  rm -f /usr/local/bin/ptmk

  if findmnt -rn --target "$PTMK_ARCHIVE" >/dev/null 2>&1; then
    say "Диск записей всё ещё смонтирован в $PTMK_ARCHIVE (проверьте вручную), его данные я не трогал"
  fi

  if [ -d "$PTMK_ARCHIVE" ] || [ -d "${PTMK_ARCHIVE%/}" ]; then
    ask "Стереть записи видео с диска архива? Чтобы стереть, введите СТЕРЕТЬ-АРХИВ" "нет"
    if [ "$ASK_REPLY" = "СТЕРЕТЬ-АРХИВ" ]; then
      rm -rf "${PTMK_ARCHIVE:?}/recordings"
      say "Записи стёрты"
    else
      say "Записи оставлены на диске архива (папка recordings)"
    fi
  fi

  docker rmi "${INSTALLED_IMAGE:-}" "palantirtmk-backup" 2>/dev/null || true
  rm -rf "$PTMK_ROOT"
  say "Система удалена. Docker оставлен. Записи видео сохранены на диске архива."
}

# ---------------------------------------------------------------------------
# support-info
# ---------------------------------------------------------------------------
cmd_support_info() {
  local out
  out="ptmk-support-$(date +%Y%m%d-%H%M%S)"
  local dir; dir=$(mktemp -d)
  say "Собираю сведения для поддержки (без паролей)..."
  {
    echo "== palantirtmk support information =="
    date -Is
    echo
    echo "== system =="
    uname -a
    # shellcheck disable=SC1091
    [ -r /etc/os-release ] && { . /etc/os-release; echo "${PRETTY_NAME:-}"; }
    echo
    echo "== memory =="
    free -h
    echo
    echo "== disks =="
    lsblk 2>/dev/null || true
    df -h
    echo
    echo "== mount of archive =="
    findmnt "$PTMK_ARCHIVE" 2>/dev/null || echo "$PTMK_ARCHIVE not mounted"
    echo
    echo "== palantirtmk state =="
    [ -f "$STATE_FILE" ] && cat "$STATE_FILE" || echo "not installed"
    [ -f "$PTMK_ROOT/compose/.env" ] && cat "$PTMK_ROOT/compose/.env"
    echo
    echo "== docker =="
    docker version 2>/dev/null || true
    docker ps -a 2>/dev/null || true
    docker images 2>/dev/null || true
    echo
    echo "== container health =="
    docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONTAINER" 2>/dev/null || true
  } > "$dir/system.txt" 2>/dev/null || true

  # container logs with any generated password redacted; camera stream
  # credentials are not collected at all (config.yml is excluded)
  docker logs --tail 2000 "$CONTAINER" 2>&1 | sed 's/Password: .*/Password: <скрыт>/' \
    > "$dir/container-logs.txt" 2>/dev/null || true
  journalctl -u ptmk.service -u docker.service --no-pager -n 1000 2>/dev/null \
    > "$dir/journal.txt" || true

  tar -czf "$out.tar.gz" -C "$dir" system.txt container-logs.txt journal.txt
  rm -rf "$dir"
  say "Готово: $out.tar.gz"
  say "Отправьте этот файл поддержке. Пароли и настройки камер в нём отсутствуют."
}

# ---------------------------------------------------------------------------
main() {
  local cmd="${1:-install}"
  case "$cmd" in
    install|update|rollback|uninstall|support-info) "cmd_$(echo "$cmd" | tr '-' '_')" ;;
    -h|--help|help) sed -n '2,15p' "$0" ;;
    *) die "неизвестная команда: $cmd (см. install.sh --help)" ;;
  esac
}

main "$@"
