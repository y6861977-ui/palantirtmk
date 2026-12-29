#!/usr/bin/env bash
# Runs the installer test suite inside a throw-away Debian or Ubuntu container
# with no network. The suite stubs docker, lsblk, findmnt, mount, systemctl
# and ss so the full install flow runs against a virtual machine.
#
# Environment expected from run-tests.sh:
#   WORK      writable dir (kits, state, outputs)
#   KIT1 KIT2 fake kit dirs (v1 and v2)
#   FAKES     dir with the stub bin/
#   ONLY      optional: run only the named test

set -u

export PATH="$FAKES/bin:$PATH"
export PTMK_ROOT="$WORK/root"
export PTMK_ARCHIVE="$WORK/archive"
export FAKE_STATE="$WORK/state"

PASS=0
FAIL=0

ok()   { PASS=$((PASS+1)); printf 'PASS %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf 'FAIL %s: %s\n' "$1" "$2"; }
check(){ # check <test> <description> <condition...>
  local t="$1" d="$2"; shift 2
  if "$@" >/dev/null 2>&1; then ok "$t ($d)"; else bad "$t" "$d"; fi
}

reset_state() {
  rm -rf "$FAKE_STATE" "$PTMK_ROOT" "$PTMK_ARCHIVE"
  mkdir -p "$FAKE_STATE/images"
  : > "$FAKE_STATE/compose.log"
  touch "$FAKE_STATE/first-run"
  cat > "$FAKE_STATE/disks" <<EOF
sda 480G system
$1
EOF
  echo "palantirtmk:0.1.0" > "$FAKE_STATE/kit-image"
  # virtual block devices so the installer's [ -b ] check sees the disks
  local i=100 name
  while read -r name _size _st; do
    case "$name" in \#*) continue ;; esac
    rm -f "/dev/$name"
    mknod "/dev/$name" b 253 "$i" 2>/dev/null || true
    i=$((i+1))
  done < "$FAKE_STATE/disks"
  # clean up what previous tests wrote into the fake system
  grep -v " $PTMK_ARCHIVE " /etc/fstab > /etc/fstab.new 2>/dev/null || true
  cat /etc/fstab.new > /etc/fstab 2>/dev/null || true
  rm -f /etc/fstab.new /etc/systemd/system/ptmk.service /usr/local/bin/ptmk
}

run_install() { # run_install <kit-dir> [args...]
  local kit="$1"; shift
  env PTMK_ROOT="$PTMK_ROOT" PTMK_ARCHIVE="$PTMK_ARCHIVE" FAKE_STATE="$FAKE_STATE" \
    bash "$kit/scripts/install.sh" "$@"
}

# ---------------------------------------------------------------------------
t_happy_install() {
  reset_state "sdb 4000G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n8\n' | run_install "$KIT1" > "$WORK/out-happy.log" 2>&1
  local t=t_happy_install
  [ -f "$WORK/out-happy.log" ] || { bad "$t" "no output"; return; }
  check "$t" "exit ok" grep -q "Готово" "$WORK/out-happy.log"
  check "$t" "password shown once" sh -c "grep 'пароль:' '$WORK/out-happy.log' | grep -q deadbeefcafe0123"
  check "$t" "address shown" grep -q "https://" "$WORK/out-happy.log"
  check "$t" "state records image" grep -q "^INSTALLED_IMAGE=palantirtmk:0.1.0" "$PTMK_ROOT/state.env"
  check "$t" "shm sized for 8 cams" grep -q "^PTMK_SHM_SIZE=1024m" "$PTMK_ROOT/compose/.env"
  check "$t" "cache sized" grep -q "^PTMK_CACHE_SIZE=3g" "$PTMK_ROOT/compose/.env"
  check "$t" "archive mounted in fstab" grep -q " $PTMK_ARCHIVE ext4 nofail" /etc/fstab
  check "$t" "marker written" test -f "$PTMK_ARCHIVE/.ptmk-archive"
  check "$t" "container started" test -f "$FAKE_STATE/container"
  check "$t" "password not stored on disk" sh -c "! grep -rq deadbeefcafe0123 '$PTMK_ROOT' '$PTMK_ARCHIVE'"
  check "$t" "guard script installed" test -x "$PTMK_ROOT/scripts/guard-and-start.sh"
}

t_wrong_checksum() {
  reset_state "sdb 4000G blank"
  cp -R "$KIT1" "$WORK/kit-broken"
  echo "corrupted" >> "$WORK/kit-broken/config/config.yml"
  printf '/dev/sdb\nСТЕРЕТЬ\n8\n' | run_install "$WORK/kit-broken" > "$WORK/out-badsum.log" 2>&1
  local rc=$?
  local t=t_wrong_checksum
  if [ "$rc" -ne 0 ]; then ok "$t (exit nonzero)"; else bad "$t" "exit was 0"; fi
  check "$t" "clear message" grep -q "контрольные суммы" "$WORK/out-badsum.log"
  check "$t" "nothing installed" test ! -e "$PTMK_ROOT/compose/docker-compose.yml"
}

t_small_disk() {
  reset_state "sdb 50G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n8\n' | run_install "$KIT1" > "$WORK/out-small.log" 2>&1
  local t=t_small_disk
  check "$t" "refused" grep -q "слишком маленький" "$WORK/out-small.log"
  check "$t" "no marker" test ! -f "$PTMK_ARCHIVE/.ptmk-archive"
}

t_missing_disk() {
  reset_state "# no second disk"
  printf '/dev/sdc\n/dev/sda\n' | run_install "$KIT1" > "$WORK/out-nodisk.log" 2>&1
  local t=t_missing_disk
  check "$t" "unknown disk refused" grep -q "такого диска нет" "$WORK/out-nodisk.log"
  check "$t" "system disk refused" grep -q "системный диск" "$WORK/out-nodisk.log"
  check "$t" "no install" test ! -e "$PTMK_ROOT/compose/docker-compose.yml"
}

t_busy_port() {
  reset_state "sdb 4000G blank"
  echo 8971 > "$FAKE_STATE/ports"
  printf '/dev/sdb\nСТЕРЕТЬ\n8\n' | run_install "$KIT1" > "$WORK/out-port.log" 2>&1
  local t=t_busy_port
  check "$t" "busy port refused" grep -q "уже занят" "$WORK/out-port.log"
}

t_second_run_update() {
  reset_state "sdb 4000G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n4\n' | run_install "$KIT1" > /dev/null 2>&1
  echo "palantirtmk:0.2.0" > "$FAKE_STATE/kit-image"
  echo "customer setting" >> "$PTMK_ROOT/config/config.yml"
  echo "precious recording" > "$PTMK_ARCHIVE/recordings/sentinel"
  touch "$PTMK_ROOT/config/frigate.db"   # the real container creates this on first start

  run_install "$KIT2" < /dev/null > "$WORK/out-update.log" 2>&1
  local t=t_second_run_update
  check "$t" "exit ok" grep -q "Обновление готово" "$WORK/out-update.log"
  check "$t" "new image recorded" grep -q "^INSTALLED_IMAGE=palantirtmk:0.2.0" "$PTMK_ROOT/state.env"
  check "$t" "previous image recorded" grep -q "^PREVIOUS_IMAGE=palantirtmk:0.1.0" "$PTMK_ROOT/state.env"
  check "$t" "backup image kept" test -f "$FAKE_STATE/images/palantirtmk#0.1.0"
  check "$t" "config kept" grep -q "customer setting" "$PTMK_ROOT/config/config.yml"
  check "$t" "recordings kept" grep -q "precious recording" "$PTMK_ARCHIVE/recordings/sentinel"
  check "$t" "config backup made" sh -c "ls '$PTMK_ROOT'/backups/*/config.tgz >/dev/null 2>&1"

  run_install "$PTMK_ROOT" rollback <<<'ДА' > "$WORK/out-rollback.log" 2>&1
  check "$t rollback" "rollback restores image" grep -q "^INSTALLED_IMAGE=palantirtmk:0.1.0" "$PTMK_ROOT/state.env"

  run_install "$PTMK_ROOT" uninstall <<'EOF' > "$WORK/out-uninstall.log" 2>&1
УДАЛИТЬ
нет
EOF
  check "$t uninstall" "system removed" test ! -e "$PTMK_ROOT/state.env"
  check "$t uninstall" "recordings kept" grep -q "precious recording" "$PTMK_ARCHIVE/recordings/sentinel"
}

t_interrupted_run() {
  reset_state "sdb 4000G blank"
  # stop answering right after the disk choice: EOF must abort, not continue
  printf '/dev/sdb\n' | run_install "$KIT1" > "$WORK/out-interrupt1.log" 2>&1
  local t=t_interrupted_run
  check "$t" "interrupted run fails" sh -c "! grep -q 'Готово' '$WORK/out-interrupt1.log'"
  # disk is still blank (the interrupt came before formatting); finish the job
  printf '/dev/sdb\nСТЕРЕТЬ\n16\n' | run_install "$KIT1" > "$WORK/out-interrupt2.log" 2>&1
  check "$t" "resume succeeds" grep -q "Готово" "$WORK/out-interrupt2.log"
  check "$t" "16 cams sizing" grep -q "^PTMK_SHM_SIZE=2048m" "$PTMK_ROOT/compose/.env"
}

t_guard_blocks_missing_disk() {
  reset_state "sdb 4000G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n4\n' | run_install "$KIT1" > /dev/null 2>&1
  : > "$FAKE_STATE/mounts"   # simulate the archive disk gone after boot
  rm -f "$FAKE_STATE/container"
  local t=t_guard_blocks_missing_disk
  if "$PTMK_ROOT/scripts/guard-and-start.sh" > "$WORK/out-guard.log" 2>&1; then
    bad "$t" "guard started without the disk"
  else
    ok "$t (container not started)"
  fi
  check "$t" "no fallback" test ! -f "$FAKE_STATE/container"
}

t_support_info() {
  reset_state "sdb 4000G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n4\n' | run_install "$KIT1" > /dev/null 2>&1
  (
    cd "$WORK" || exit 1
    run_install "$PTMK_ROOT" support-info > "$WORK/out-support.log" 2>&1
  )
  local t=t_support_info
  f=$(find "$WORK" -maxdepth 1 -name 'ptmk-support-*.tar.gz' | head -n1)
  [ -n "$f" ] || { bad "$t" "report not created"; return; }
  check "$t" "has system info" sh -c "tar -tzf '$f' | grep -qx system.txt"
  tar -xzf "$f" -C "$WORK"
  check "$t" "password redacted" sh -c "! grep -q deadbeefcafe0123 '$WORK/system.txt' '$WORK/container-logs.txt'"
  check "$t" "redaction marker" grep -q "Password: <скрыт>" "$WORK/container-logs.txt"
  check "$t" "camera config not collected" sh -c "! tar -tzf '$f' | grep -q config.yml"
}

t_noavx() {
  reset_state "sdb 4000G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n8\n' | run_install "$KIT1" > "$WORK/out-noavx.log" 2>&1
  local t=t_noavx
  check "$t" "avx required" grep -q "без набора команд AVX" "$WORK/out-noavx.log"
}

# Drill: update to a broken image that will not start, then roll back and
# prove that .env, the running image, the settings and the recordings are
# the old ones again.
t_rollback_broken_image() {
  reset_state "sdb 4000G blank"
  printf '/dev/sdb\nСТЕРЕТЬ\n4\n' | run_install "$KIT1" > /dev/null 2>&1
  echo "customer setting" >> "$PTMK_ROOT/config/config.yml"
  echo "precious recording" > "$PTMK_ARCHIVE/recordings/sentinel"
  touch "$PTMK_ROOT/config/frigate.db"
  echo "palantirtmk:0.2.0" > "$FAKE_STATE/kit-image"

  # the new image is broken: the system does not come up after the update
  touch "$FAKE_STATE/compose-up-fail"
  run_install "$KIT2" < /dev/null > "$WORK/out-broken-update.log" 2>&1
  local t=t_rollback_broken_image
  check "$t" "update with broken image fails" sh -c "! grep -q 'Обновление готово' '$WORK/out-broken-update.log'"
  check "$t" "backup of old image kept" test -f "$FAKE_STATE/images/palantirtmk#0.1.0"

  # operator rolls back
  rm -f "$FAKE_STATE/compose-up-fail"
  run_install "$PTMK_ROOT" rollback <<<'ДА' > "$WORK/out-rollback2.log" 2>&1
  check "$t" "rollback succeeds" grep -q "Откат готово" "$WORK/out-rollback2.log"
  check "$t" ".env points at old image" grep -q "^PTMK_IMAGE=palantirtmk:0.1.0" "$PTMK_ROOT/compose/.env"
  check "$t" "state records old image" grep -q "^INSTALLED_IMAGE=palantirtmk:0.1.0" "$PTMK_ROOT/state.env"
  check "$t" "running image is the old one" grep -qx "palantirtmk:0.1.0" "$FAKE_STATE/container-image"
  check "$t" "settings restored" grep -q "customer setting" "$PTMK_ROOT/config/config.yml"
  check "$t" "recordings intact" grep -q "precious recording" "$PTMK_ARCHIVE/recordings/sentinel"
  check "$t" "container running again" test -f "$FAKE_STATE/container"
}

# ---------------------------------------------------------------------------
TESTS="t_happy_install t_wrong_checksum t_small_disk t_missing_disk t_busy_port t_second_run_update t_interrupted_run t_guard_blocks_missing_disk t_support_info t_rollback_broken_image"
[ -n "${ONLY:-}" ] && TESTS="$ONLY"

for tst in $TESTS; do
  "$tst"
done

printf 'suite: %d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
