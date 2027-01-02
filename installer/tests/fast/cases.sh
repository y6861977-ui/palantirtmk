#!/bin/bash
# Runs inside the container of run-fast.sh.
set -u
R=/opt/palantirtmk A=/mnt/ptmk-archive K=/media/kit
export PTMK_ROOT=$R PTMK_ARCHIVE=$A PTMK_HEALTH_TIMEOUT=1 PTMK_SWAPS=/fake/swaps PTMK_CPUINFO=/fake/cpu PTMK_MEMINFO=/fake/mem PTMK_RTC=/fake/rtc
FAILED=0
chmod 755 /t/fast/bin/*; export PATH=/t/fast/bin:$PATH
mkdir -p /run/systemd/system

ok() { printf 'PASS %s\n' "$1"; }
bad() { printf 'FAIL %s\n' "$1"; FAILED=1; [ ! -s /tmp/log ] || tail -n 12 /tmp/log | sed 's/^/     | /'; }
check() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
refuse() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then bad "$d"; else ok "$d"; fi; }
says() { check "$1" grep -qF -- "$2" /tmp/log; }
silent() { refuse "$1" grep -qF -- "$2" /tmp/log; }

make_kit() { # make_kit <folder> <version> <built at>
  mkdir -p "$1"/{docker/debian-12,docker/debian-13,docker/ubuntu-24.04,compose,config,scripts}
  cp /src/offline/kit-install.sh "$1/install.sh"
  cp /src/offline/{install.sh,guard-and-start.sh,settings.py,check.sh,site_check.py,ptmk} "$1/scripts/"
  cp /src/compose/docker-compose.yml "$1/compose/"; cp /src/compose/config/config.yml "$1/config/"
  echo "docker-ce=1" | tee "$1"/docker/{debian-12,debian-13,ubuntu-24.04}/VERSIONS.txt >/dev/null
  printf 'IMAGE=palantirtmk:%s\nIMAGE_MB=10\nBUILT_AT=%s\n' "$2" "$3" > "$1/kit.env"
  echo "IMAGE=palantirtmk:$2" > "$1/image.tar"
  # names as in the real licences folder
  mkdir -p "$1/licenses/npm/@radix-ui+react-slot@1.2.3" "$1/licenses/debian"
  echo mit | tee "$1/licenses/npm/@radix-ui+react-slot@1.2.3/LICENSE" > "$1/licenses/debian/libstdc++6.txt"
  sums "$1"
}
sql() { python3 -c "import sqlite3, sys; print(' '.join(str(r[0]) for r in sqlite3.connect('file:' + sys.argv[1] + '?mode=ro', uri=True).execute(sys.argv[2])))" "$@"; }
users() { sql $R/config/frigate.db "select count(*) from user"; }
opened() { sql $R/config/frigate.db "select version from opened"; }
actions() { sql "${1:-$R/config}/action_log/action_log.db" "select action from action_log order by seq"; }
# an entry like the program writes it; the process dies, so it stays in the -wal
act() { PYTHONPATH=/app python3 -c "
import os, sys
from storage import ActionLog, NewActionLogEntry
ActionLog.open('$R/config/action_log/action_log.db').append(NewActionLogEntry(ts_ms=1, actor_kind='user', via='web', action=sys.argv[1], phase='single', result='ok'))
os._exit(0)" "$1"; }
intact() { PYTHONPATH=/app python3 -c "
from storage import ActionLog
result = ActionLog.open('$R/config/action_log/action_log.db').verify(); print(result); raise SystemExit(not result.valid)"; }
# the mark on the recordings disk (checkpoint.py) names the last entry; does the
# program find a loss when it compares the log with it?
mark() { PYTHONPATH=/app python3 -c "
from storage import ActionLog
print(*ActionLog.open('$R/config/action_log/action_log.db').head())"; }
loss() { PYTHONPATH=/app python3 -c "
import sys
from storage import ActionLog
log = ActionLog.open('$R/config/action_log/action_log.db')
found = ActionLog._find_loss(log._conn, log.head()[0], (int(sys.argv[1]), sys.argv[2]))
print(found['reason'] if found else 'none')" $1; }
no_password() { refuse "$1" grep -qE 'пароль: +[0-9a-f]{32}' /tmp/log; }
break_database() { dd if=/dev/urandom of=$R/config/frigate.db bs=4096 seek=1 count=1 conv=notrunc status=none; }
SETTINGS=$A/ptmk-settings
names() { find $SETTINGS -mindepth 1 -maxdepth 1 -name "*-$1*" -printf "%f\n" | sort; }
new_system_disk() { # the computer gets a new system disk, the archive disk stays
  umount $A; rm -rf /tmp/keep; mkdir /tmp/keep; cp -a /fake/content /fake/uuid /tmp/keep/
  fresh; cp -a /tmp/keep/. /fake/; printf 'SIG ext4\0' | dd of=/dev/sdc conv=notrunc status=none
}

sums() { ( cd "$1" && rm -f SHA256SUMS && find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum > /tmp/sums && mv /tmp/sums SHA256SUMS ); }

os() { printf 'ID=%s\nVERSION_ID="%s"\nPRETTY_NAME="%s %s"\n' "$1" "$2" "$1" "$2" > /etc/os-release; }
disk() { # disk <name> <signature> [bytes] [rest]
  local size="${3:-2000398934016}"
  echo "$1||disk|$size|TOSHIBA HDWT 720|SN-$1|0x$1|${4:-0}|${5:-0}|${6:-sata}||8:$((++minor))" >> /fake/disks
  truncate -s "$size" "/dev/$1"; [ -z "$2" ] || printf 'SIG %s\0' "$2" | dd of="/dev/$1" conv=notrunc status=none
}
child() { # child <name> <parent> <type> <signature> [part type]
  echo "$1|$2|$3|500000000000||||0|0||${5:-}|8:$((++minor))" >> /fake/disks
  mkdir -p "$(dirname "/dev/$1")"; truncate -s 500000000000 "/dev/$1"; [ -z "$4" ] || printf 'SIG %s\0' "$4" | dd of="/dev/$1" conv=notrunc status=none
}
fresh() { # a new computer: system on sda, stick sdb, one empty disk sdc
  rm -rf /fake "$R" "$R"-* "$A" /usr/bin/docker /usr/local/bin/ptmk /etc/systemd/system/ptmk.service /dev/sd* /dev/nvme* /dev/mapper/*
  mkdir -p /fake/content /fake/docker /media; : > /fake/mounts; : > /fake/writes; minor=0
  disk sda gpt 480000000000; child sda1 sda part vfat; child sda2 sda part ext4
  disk sdb dos 64000000000 0 1 usb; child sdb1 sdb part exfat
  disk sdc ""
  printf '/dev/sda2 /\n/dev/sda1 /boot/efi\n/dev/sdb1 /media\n' > /fake/mounts
  echo 'Filename Type Size Used Priority' > /fake/swaps
  echo 'UUID=x / ext4 defaults 0 1' > /etc/fstab
  echo 'flags : sse4_2 avx avx2' > /fake/cpu; echo 'MemTotal: 16267000 kB' > /fake/mem
  echo x86_64 > /fake/arch; echo Asia/Ashgabat > /fake/zone; os debian 12
  echo '2: enp1s0    inet 192.168.1.20/24 brd 192.168.1.255 scope global enp1s0\       valid_lft forever' > /fake/ip
}
run() { printf %b "$1" | bash "${2:-$K}/install.sh" "${@:3}" > /tmp/log 2>&1; }
ptmk() { printf %b "$1" | bash /usr/local/bin/ptmk "${@:2}" > /tmp/log 2>&1; }
untouched() { [ ! -s /fake/writes ] && [ ! -e /usr/bin/docker ] && [ ! -e "$R/compose" ]; }
no() { # no <description> <message> [answers]: refused with the message, nothing changed
  run "${3:-}"; local rc=$?
  if [ $rc -ne 0 ] && grep -qF -- "$2" /tmp/log && ! grep -q "неожиданная остановка" /tmp/log && untouched; then ok "$1"; else bad "$1"; fi
}

make_kit $K 1 2026-01-01T00:00:00Z
make_kit /media/kit2 2 2026-02-01T00:00:00Z
make_kit /media/kit3 3 2026-03-01T00:00:00Z

echo "--- kit"
fresh; echo x > $K/extra.deb; no "extra file" "лишние файлы"; rm $K/extra.deb
ln -s /etc/passwd $K/link; no "extra link" "лишние файлы"; rm $K/link
cp -R $K /tmp/good; echo 'touch /tmp/pwned' >> $K/kit.env; no "changed file" "повреждены или изменены"
rm $K/kit.env; no "missing file" "рядом нет файлов набора"
rm -rf $K; cp -R /tmp/good $K; rm $K/docker/debian-13/VERSIONS.txt; no "lost package" "повреждены или изменены"
rm -rf $K; cp -R /tmp/good $K; touch "$K/a\$b"; sums $K; no "strange file name" "список контрольных сумм испорчен"
rm -rf $K; cp -R /tmp/good $K; echo "IMAGE=\$(touch /tmp/pwned)" > $K/kit.env; sums $K; no "strange image name" "неверное имя образа"
refuse "nothing from kit.env is executed" test -e /tmp/pwned
rm -rf $K; cp -R /tmp/good $K

echo "--- computer"
for s in "debian 11" "ubuntu 22.04" "ubuntu 26.04" "fedora 41"; do fresh; os "${s% *}" "${s#* }"; no "$s" "работает только на Debian 12, Debian 13 и Ubuntu 24.04"; done
fresh; echo aarch64 > /fake/arch; no "ARM" "64-разрядный процессор"
fresh; echo 'flags : sse4_2' > /fake/cpu; no "no AVX" "нет команд AVX"
fresh; echo 'MemTotal: 4010000 kB' > /fake/mem; no "4 GB of memory" "мало памяти"
fresh; echo 'MemTotal: 7900000 kB' > /fake/mem; run "да\n"; says "8 GB of memory is allowed with a warning" "памяти меньше 16 ГБ"; silent "and not refused" "мало памяти"
fresh; echo 'tcp LISTEN 0 128 0.0.0.0:8971 0.0.0.0:*' > /fake/ports; no "port in use" "порт 8971/tcp занят"
fresh; echo 'udp UNCONN 0 0 *:8555 *:*' > /fake/ports; no "UDP port in use" "порт 8555/udp занят"
fresh; echo 'tcp LISTEN 0 128 0.0.0.0:18971 0.0.0.0:*' > /fake/ports; run "да\n"; silent "another port does not matter" "занят"
fresh; printf '#!/bin/sh\n' > /usr/bin/docker; chmod 755 /usr/bin/docker; mv /t/fast/bin/dpkg-query /tmp/; printf '#!/bin/sh\nexit 1\n' > /t/fast/bin/dpkg-query; chmod 755 /t/fast/bin/dpkg-query
run "да\n1\nERASE\n4\n"; says "foreign Docker" "чужой Docker"; mv /tmp/dpkg-query /t/fast/bin/

echo "--- clock and address"
fresh; echo -$((400 * 86400)) > /fake/offset; no "clock is behind, closed input" "Часы компьютера отстают"
fresh; echo -$((400 * 86400)) > /fake/offset
run "31.01.2027\n2020-01-01 10:00\n2027-01-31 14:05\n"; says "wrong form of the date" "Не понял"; says "date before the kit" "раньше, чем собран набор"
check "clock is set in the time of Ashgabat" test "$(TZ=UTC date +%Y-%m-%dT%H)" = 2027-01-31T09
fresh; echo Etc/UTC > /fake/zone; run "да\n"; check "time zone is set" grep -q Asia/Ashgabat /fake/zone
fresh; : > /fake/ip; no "no address" "нет адреса в сети" "да\n"
fresh; echo '3: docker0    inet 172.17.0.1/16 scope global docker0\ ' > /fake/ip; no "address of Docker does not count" "нет адреса в сети" "да\n"
fresh; echo '2: enp1s0    inet 192.168.1.20/24 scope global dynamic enp1s0\ ' > /fake/ip; run "да\n"; says "address from the router" "Закрепите его в роутере"

echo "--- disks"
list() { run "да\n"; }
fresh; list; says "system disk" "НЕЛЬЗЯ: на нём система"; says "size, model and serial number are shown" "/dev/sdc, 2000G, TOSHIBA HDWT 720, серийный номер SN-sdc, sata"
fresh; sed -i '/^sdc/d' /fake/disks; no "no disk left" "нет подходящего диска" "да\n"
fresh; child sdc1 sdc part ext4; echo "/dev/sdc1 /srv" >> /fake/mounts; no "partition is mounted" "НЕЛЬЗЯ: подключён" "да\n"
fresh; child sdc1 sdc part LVM2_member; child mapper/vg-data sdc1 lvm ext4; no "LVM in use" "НЕЛЬЗЯ: входит в RAID, LVM" "да\n"
for sig in LVM2_member linux_raid_member crypto_LUKS zfs_member bcache ddf_raid_member; do
  fresh; sed -i '/^sdc/d' /fake/disks; disk sdc $sig; no "$sig" "НЕЛЬЗЯ: на нём особые данные ($sig)" "да\n"; done
fresh; child md0 sdc raid1 ext4; no "RAID in use" "НЕЛЬЗЯ: входит в RAID, LVM" "да\n"
fresh; child sdc1 sdc part ntfs; child sdc2 sdc part crypto_LUKS; no "one encrypted partition" "НЕЛЬЗЯ: на нём особые данные (crypto_LUKS)" "да\n"
fresh; echo secret | dd of=/dev/sdc bs=1 seek=$((2000398934016 / 2)) conv=notrunc status=none; no "unknown data in the middle" "НЕЛЬЗЯ: на нём данные неизвестного вида" "да\n"
fresh; sed -i '/^sdc/d' /fake/disks; disk sdc "" 80000000000; no "small disk" "НЕЛЬЗЯ: меньше 100 ГБ" "да\n"
fresh; sed -i '/^sdc/d' /fake/disks; disk sdc "" 2000398934016 1; no "read-only disk" "НЕЛЬЗЯ: только для чтения" "да\n"
fresh; sed -i '/^sdc/d' /fake/disks; disk sdc "" 2000398934016 0 1; no "removable disk" "НЕЛЬЗЯ: съёмный" "да\n"
fresh; sed -i '/^sdc/d' /fake/disks; disk sdc "ext4 xfs"; no "two file systems" "НЕЛЬЗЯ: на нём следы нескольких" "да\n"
fresh; child sdc2 sdc part swap; echo '/dev/sdc2 partition 1 0 -2' >> /fake/swaps; no "swap disk" "НЕЛЬЗЯ: на нём система, область подкачки" "да\n"
fresh; child sda3 sda part LVM2_member; child mapper/ubuntu--vg-root sda3 lvm ext4; sed -i 's#^/dev/sda2 /$#/dev/mapper/ubuntu--vg-root /#' /fake/mounts
list; says "system in LVM (Ubuntu Server)" "НЕЛЬЗЯ: на нём система"; says "and the data disk is offered" "1)  /dev/sdc"
fresh; sed -i 's#^/dev/sda2 /$#overlay /#' /fake/mounts; no "system disk not known" "не смог определить системный диск" "да\n"
fresh; sed -i '/^sdc/d' /fake/disks; disk sdc xfs; mkdir -p /fake/content/sdc; echo x > /fake/content/sdc/accounts.xlsx
no "contents are shown, wrong word" "внутри: accounts.xlsx" "да\n1\nerase\n"
no "wrong numbers" "Нужен номер от 1 до 1" "да\n0\n2\nabc\n\n"
no "closed input is no confirmation" "ввод закончился" "да\n1\n"

echo "--- installation"
fresh; run "да\n1\nСТЕРЕТЬ\n0\n65\nдесять\n\n08\n"; check "installation" test $? -eq 0
check "only the chosen disk is written to" test "$(sort -u /fake/writes)" = "$(printf 'mkfs /dev/sdc\nwipefs /dev/sdc')"
says "limits for the number of cameras" "Нужно число от 1 до 64"
check "first password" grep -qE 'пароль: +[0-9a-f]{32}$' /tmp/log
check "08 cameras are eight" grep -q PTMK_SHM_SIZE=1024m $R/compose/.env
check "address for WebRTC" grep -q 192.168.1.20:8555 $R/config/config.yml
check "settings are closed" test "$(stat -c %a $R $R/compose/.env | paste -sd,)" = 700,600
check "Docker comes only from the kit" grep -q 'Dir::Etc::sourceparts=/dev/null' /fake/apt
run ""; says "same kit again" "уже установлена"; no_password "password is shown once"
ptmk "" status; check "status is good" test $? -eq 0
echo '2: enp1s0    inet 192.168.1.77/24 scope global enp1s0\ ' > /fake/ip
ptmk "" status; says "status sees a new address" "сменился, был 192.168.1.20"
ptmk "" address; check "ptmk address" grep -q 192.168.1.77:8555 $R/config/config.yml

echo "--- update and way back"
run "" /media/kit2; check "update" grep -q '^INSTALLED_IMAGE=palantirtmk:2$' $R/state.env
run "" $K; says "older kit" "старше установленной"
touch $R/config/broken-3; run "" /media/kit3; says "broken update tells the way back" "sudo ptmk rollback"
good=$(sed -n 's/^PREVIOUS_BACKUP=//p' $R/state.env)
run "" /media/kit3; check "second try keeps the good copy" test "$good" = "$(sed -n 's/^PREVIOUS_BACKUP=//p' $R/state.env)"
run "" /media/kit2; says "kit of the running version after a broken update" "не закончено"
cp -R "$good" /tmp/copy; echo x >> "$good/config.tgz"; ptmk "да\n" rollback; says "damaged copy" "ничего не изменено"; check "settings stay" test -s $R/config/config.yml
rm -rf "$good"; cp -R /tmp/copy "$good"; ptmk "" rollback; says "closed input is no consent" "ввод закончился"; check "still version 3" grep -q palantirtmk:3 $R/compose/.env
act after-update
ptmk "да\n" rollback; check "rollback" grep -q palantirtmk:2 $R/compose/.env
check "database is from before the update" grep -qvE "3|^$" <<<"$(opened)"
check "newer database is kept aside" bash -c "ls $R/backups/*-before-rollback/config/frigate.db"
ptmk "да\n" rollback; says "no second rollback" "возвращаться не к чему"
check "the stray image of the broken update was removed" test ! -e /fake/docker/images/palantirtmk_3
check "and its mark" test ! -e $R/images/palantirtmk_3
check "the running image stayed" test -e /fake/docker/images/palantirtmk_2
break_database; rm $R/config/broken-3; run "" /media/kit3; says "broken database: no update" "без проверенной копии настроек"
check "and version 2 runs on" test "$(cat /fake/docker/image /fake/docker/state | paste -sd,)" = palantirtmk:2,running
ptmk "DELETE\nнет\n" uninstall; says "uninstall with a broken database keeps the only copy" "остались в $R-"
check "the only copy is there" bash -c "test -s $R-*/config/frigate.db"

# an update refuses a foreign disk at the mount point before stopping anything
fresh; run "yes\n1\nERASE\n4\n"; run "" /media/kit2
umount $A
echo "/dev/sdc $A" >> /fake/mounts
run "" /media/kit3
says "a foreign disk is refused" "посторонний диск"
check "the system was not stopped" test "$(cat /fake/docker/state)" = running

echo "--- two copies in the same second"
fresh; run "yes\n1\nERASE\n4\n"
# shellcheck disable=SC1091
( . $R/scripts/install.sh; copy_settings same && echo second > $R/config/second && copy_settings same && echo "$BACKUP" ) > /tmp/log 2>&1
check "the second copy gets its own folder" bash -c "tar -tzf $R/backups/same-2/config.tgz | grep -q second"
refuse "the first copy is unchanged" bash -c "ls $R/backups/same | grep part"

echo "--- action log"
says_log() { check "$1" grep -qF "$2" <<<"$(actions)"; }
# (the rollback above) version 3 wrote into the log, the last entry only in -wal
fresh; run "yes\n1\nERASE\n4\n"; run "" /media/kit2; act before; touch $R/config/broken-3; run "" /media/kit3; act after-update; m=$(mark)
ptmk "да\n" rollback; check "the program finds no loss after a rollback" test "$(loss "$m")" = none; says "rollback says that the log stays" "Журнал действий назад не вернётся"
check "rollback keeps the newest log" test "$(actions)" = "start.1 start.2 before start.3 after-update start.2"
check "and its chain is intact" intact
act later; rm $R/config/broken-3 2>/dev/null; run "" /media/kit3; check "the next update goes on with it" test "$(actions)" = "start.1 start.2 before start.3 after-update start.2 later start.3"

fresh; mkdir -p $R/config; cp $K/config/config.yml $R/config/; touch $R/config/nolog-1; run "yes\n1\nERASE\n4\n"; run "" /media/kit2; act entry
ptmk "да\n" rollback; says "older version without a log: warning" "не ведёт журнал действий"
check "the log is kept unchanged" test "$(actions)" = "start.2 entry"
run "" /media/kit2; check "and goes on after the update" test "$(actions)" = "start.2 entry start.2"; check "chain is intact" intact

fresh; run "yes\n1\nERASE\n4\n"; touch $R/config/newlog-2; run "" /media/kit2; check "newer log format" test "$(sql $R/config/action_log/action_log.db 'pragma user_version')" = 2
ptmk "да\n" rollback; says "older version cannot write it: warning" "не умеет писать в нынешний журнал"
check "the newer log is not changed" test "$(actions)" = "start.1 start.2"; check "the program refuses it" grep -q "action log: newer_version" /fake/docker/logs

fresh; run "yes\n1\nERASE\n4\n"; run "" /media/kit2; act after-update
aside=$R/backups/19990101-000000-before-rollback; mkdir -p $aside; mv $R/config $aside/config; echo "ROLLBACK_ASIDE=$aside" >> $R/state.env
ptmk "да\n" rollback; check "power cut in the middle of a rollback" test "$(actions)" = "start.1 start.2 after-update start.1"

fresh; run "yes\n1\nERASE\n4\n"; run "" /media/kit2; rm -r $R/config/action_log; act other
ptmk "да\n" rollback; says "two different logs: warning" "ни один не продолжает другой"
check "the present one stays" test "$(actions)" = "other start.1"; check "the other one is beside it" bash -c "ls $R/config/action_log.other-*/action_log.db"
fresh; run "yes\n1\nERASE\n4\n"; run "" /media/kit2; echo damaged > $R/config/action_log/action_log.db
ptmk "да\n" rollback; says "damaged log: rollback says so" "нынешний журнал действий повреждён"
check "the damaged log is kept beside" bash -c "ls -d $R/config/action_log.damaged-*/action_log.db"
check "the good log is the live one" test "$(actions)" = "start.1 start.1"
check "the chain of the live log is intact" intact

# a copy with a damaged log never replaces a good log on the computer
fresh; run "yes\n1\nERASE\n4\n"; ptmk "" backup
last=$SETTINGS/$(names nightly | tail -n 1)
rm -rf /tmp/x; mkdir /tmp/x; tar -xzf $last/config.tgz -C /tmp/x
echo damaged > /tmp/x/config/action_log/action_log.db
tar -czpf $last/config.tgz -C /tmp/x config
( cd $last && sha256sum config.tgz > config.sha256 )
act entry
( . $R/scripts/install.sh; IMAGE=palantirtmk:1; unpack_settings "$last" /tmp/restore "$IMAGE" \
  && keep_newest_log /tmp/restore/config "$R/config" "$IMAGE" used ) > /tmp/log 2>&1
check "damaged copy log: the good log stays live" test "$(actions)" = "start.1 entry"
check "the damaged log is kept beside" bash -c "ls -d $R/config/action_log.damaged-*/action_log.db"
says "and the person is told" "Повреждённый сохранён рядом"
rm -rf /tmp/restore

echo "--- nightly copy"
fresh; run "yes\n1\nERASE\n4\n"; check "first copy right after the installation" test "$(names nightly | wc -l)" = 1
check "timer catches up" grep -q '^OnBootSec=' /etc/systemd/system/ptmk-backup.timer
night() { bash $R/scripts/install.sh nightly > /tmp/log 2>&1; }
night; check "one copy a night is enough" test "$(names nightly | wc -l)" = 1
sed -i "s/^CREATED=.*/CREATED=$(( $(date +%s) - 90000 ))/" $SETTINGS/*/info.env; mkdir $SETTINGS/20990101-000000-nightly.part
night; check "a copy cut off by a power cut does not count" test "$(names nightly | wc -l)" = 2
echo "rtsp://admin:geheim@10.0.0.5" >> $R/config/config.yml; act entry
python3 -c "
import sqlite3, time
db = sqlite3.connect('$R/config/frigate.db', isolation_level=None); db.execute('create table if not exists busy (n)')
for n in range(100000): db.execute('insert into busy values (?)', (n,)); time.sleep(0.0005)" & writer=$!
# a busy computer may need more than a moment for the first rows
for _ in {1..300}; do [ "$(sql $R/config/frigate.db 'select count(*) from busy' 2>/dev/null || echo 0)" -le 10 ] || break; /usr/bin/sleep 0.1; done
ptmk "" backup; check "copy while the program writes" test $? -eq 0; kill $writer; wait 2>/dev/null
last=$SETTINGS/$(names nightly | tail -n 1)
check "owner and rights" test "$(find $last -type f -printf '%u %m\n' | sort -u)" = "root 600"
check "folders are closed" test "$(find $SETTINGS -type d -printf '%m\n' | sort -u)" = 700
rm -rf /tmp/x; mkdir /tmp/x; tar -xzf $last/config.tgz -C /tmp/x
check "database in the copy is sound" test "$(sql /tmp/x/config/frigate.db 'pragma integrity_check')" = ok
check "all numbers up to one moment, none missing" test "$(sql /tmp/x/config/frigate.db 'select count(*) = max(n) + 1 and count(*) > 10 from busy')" = 1
check "log with the entries from the -wal" test "$(actions /tmp/x/config)" = "start.1 entry"
check "no half files" test -z "$(ls -d $SETTINGS/*.part 2>/dev/null)"
ptmk "" status; says "status shows the age" "копия настроек: меньше часа назад, проверена"
mkdir $SETTINGS/19990101-000000-before-update $SETTINGS/19990101-000000-uninstall
for _ in 1 2 3 4 5 6 7 8 9; do ptmk "" backup; done
check "seven nightly copies stay" test "$(names nightly | wc -l)" = 7
check "copies of update and uninstall stay" test "$(names before-update | wc -l)$(names uninstall | wc -l)" = 11
rmdir $SETTINGS/1999*; check "nothing was renamed" test -z "$(names kept)"
# a damaged action log must not stop the copy: it is copied as it is, marked, reported
# (a power cut can leave the file cut off; without the -wal the damage stays)
truncate -s 10000 $R/config/action_log/action_log.db
rm -f $R/config/action_log/action_log.db-wal $R/config/action_log/action_log.db-shm
ptmk "" backup
check "a damaged log does not stop the copy" test $? -eq 0
last=$SETTINGS/$(names nightly | tail -n 1)
check "the copy is marked" test -f $last/action-log.damaged.txt
check "the damaged log is in the copy as it is" bash -c "tar -xOzf $last/config.tgz config/action_log/action_log.db | cmp -s - $R/config/action_log/action_log.db"
check "the copy says LOG=damaged" grep -q '^LOG=damaged' $last/info.env
ptmk "" status
rc=$?
check "status is not good with a damaged log" test $rc -ne 0
says "status says the live log is damaged" "журнал действий: ПОВРЕЖДЁН на этом компьютере"
# the program proves a damaged log at the next start, keeps it beside, goes on
docker restart palantirtmk >/dev/null
check "the program sets the damaged log aside" bash -c "ls $R/config/action_log/*damaged*"
check "and the new log is intact" intact
ptmk "" status; says "status says the copy has a damaged log" "журнал действий: ПОВРЕЖДЁН"
rm -rf $last
sed -i "s/^CREATED=.*/CREATED=$(( $(date +%s) - 5 * 86400 ))/" $SETTINGS/*/info.env
n=$(names nightly | wc -l)
break_database; ptmk "" backup; check "broken database makes no copy, not even a half one" test "$(names nightly | wc -l)" = "$n"
ptmk "" status; check "status is not good" test $? -ne 0; says "status shows an old copy and why" "СТАРАЯ, 5 дн. назад. копия не получилась"
run "" /media/kit2; says "broken database: no update either" "без проверенной копии"
fresh; run "yes\n1\nERASE\n4\n"; for _ in 1 2 3; do ptmk "" backup; done; echo 1500 > /fake/free; ptmk "" backup
says "full disk: refused" "мало места для копии"; check "the last copy stays" test "$(names nightly | wc -l)" = 1; rm /fake/free
umount $A; ptmk "" backup; says "no disk: refused" "диск записей не подключён"; check "nothing on the system disk" test -z "$(ls -A $A)"

echo "--- system disk is lost"
fresh; run "yes\n1\nERASE\n4\n"; echo "# customer change" >> $R/config/config.yml; act one; head -c 300000 /dev/urandom > $R/config/action_log/reserve.bin; ptmk "" backup
check "the reserve of the log is not copied" test "$(find "$SETTINGS" -name config.tgz -size +200k | wc -l)" = 0
act lost; act lost; act lost; m=$(mark); echo x > $A/recordings/video.mp4
new_system_disk; : > /fake/writes; run "yes\n1\nyes\nyes\n4\n"
says "the log is named in the question" "Журнал действий вернётся вместе с ними, по день и час копии"
check "settings are back" grep -q "customer change" $R/config/config.yml; check "users are back" test "$(users)" = 1
check "the program finds what is lost" test "$(loss "$m")" = rolled_back; check "log is back up to the copy" test "$(actions)" = "start.1 one start.1"; check "chain is intact" intact
check "recordings are there, nothing was erased" bash -c "test -s $A/recordings/video.mp4 && ! test -s /fake/writes"; no_password "old password stays"
echo x >> "$SETTINGS/$(ls $SETTINGS | tail -n 1)/config.tgz"
new_system_disk; run "yes\n1\nyes\nyes\n4\n"; says "damaged newest copy: the older one is taken" "беру более старую"; check "and works" test "$(users)" = 1
new_system_disk; run "yes\n1\nyes\nno\n4\n"; check "answer no: a new log" test "$(actions)" = start.1
for _ in 1 2 3 4 5 6 7 8 9 10 11; do ptmk "" backup; done
check "the only copies of the old log are kept" test "$(names kept | wc -l)" -ge 1; check "and seven nightly ones" test "$(names nightly | wc -l)" = 7
kept=$(names kept | tail -n 1); rm -rf /tmp/x; mkdir /tmp/x; tar -xzf "$SETTINGS/$kept/config.tgz" -C /tmp/x; check "the old log is in them" grep -q one <<<"$(actions /tmp/x/config)"
# leftovers of a first try without config.yml, with a newer log than the copy
fresh; run "yes\n1\nERASE\n4\n"; ptmk "" backup; act newer; cp -a $R/config/action_log /tmp/newer-log
new_system_disk; mkdir -p $R/config; cp -a /tmp/newer-log $R/config/action_log; run "yes\n1\nyes\nyes\n4\n"
check "a newer log is not overwritten by the copy" test "$(actions)" = "start.1 newer start.1"

echo "--- notice: there has never been a copy on the archive disk"
told() { sed -n 's/^{"archive": \([0-9]*\),.*/\1/p' $R/config/.settings-copies.json; }
days() { echo $(( ($(date +%s) - $(told)) / 86400 )); }
fresh; run "yes\n1\nERASE\n4\n"; rm -rf ${SETTINGS:?}/* $R/config/.settings-copies.json; sed -i '/^ARCHIVE_LAST=/d' $R/state.env
sed -i "s/^INSTALLED_AT=.*/INSTALLED_AT=$(TZ=UTC date -d '10 days ago' +%Y-%m-%dT%H:%M:%SZ)/" $R/state.env
echo 1500 > /fake/free; ptmk "" backup; check "the copy fails" grep -q "мало места" /tmp/log
check "the program counts from the installation, not from now" test "$(days)" = 10
# an older settings folder comes back (rollback), the time must not begin again
rm $R/config/.settings-copies.json; sed -i "s/^INSTALLED_AT=.*/INSTALLED_AT=$(TZ=UTC date +%Y-%m-%dT%H:%M:%SZ)/" $R/state.env
ptmk "" backup; check "and does not forget it" test "$(days)" = 10
rm /fake/free; ptmk "" backup; check "a good copy ends it" test "$(days)" = 0

echo "--- second copy"
# a stick sdd1 and the folder that it gets; the fake mount keeps its files in /fake/content
S=/fake/content/sdd1
stick() { disk sdd dos 32000000000 0 1 usb; child sdd1 sdd part "${1:-exfat}"; mkdir -p /fake/uuid $S; echo "${2:-1A2B-3C4D}" > /fake/uuid/sdd1; }
pull() { sed -i '/^sdd/d' /fake/disks; }
second() { find $S/ptmk-copy-*/ -mindepth 1 -maxdepth 1 -name "*-${1:-nightly}*" -printf '%p\n' | sort; }
newest() { second | tail -n 1; }
older() { sed -i "s/^CREATED=.*/CREATED=$(( $(date +%s) - $1 * 3600 ))/" "${@:2}"; }
code() { local d="$1" want="$2" rc=0; shift 2; "$@" || rc=$?; if [ $rc -eq "$want" ]; then ok "$d"; else bad "$d: $rc"; fi; }
PHRASE=correct-horse-battery-7

fresh; run "yes\n1\nERASE\n4\n"; says "without a stick: a word at the end" "второй копии настроек нет"
ptmk "" status; check "and the status stays good" test $? -eq 0; says "but names the command" "вторая копия:  не настроена"
code "ptmk copies, one place" 0 ptmk "" copies
ptmk "" second-copy; says "nothing to choose from" "Подходящего места сейчас нет"

fresh; stick; run "yes\n1\nERASE\n4\n1\nno\n"; check "installation with a second place" test $? -eq 0
says "what a finder can read is said" "Кто найдёт накопитель, прочтёт их"
check "first copy on the stick" test "$(second | wc -l)" = 1
check "it is whole" bash -c "cd $(newest) && sha256sum -c config.sha256"
check "the stick is not left mounted" bash -c '! grep -q sdd1 /fake/mounts'
check "nothing was erased on it" bash -c '! grep -q sdd /fake/writes'
code "ptmk copies: both places" 0 ptmk "" copies; says "says that it was read" "прочитана и цела"; says "and that it is open" "НЕ закрыта фразой"
ptmk "" status; says "status shows both" "вторая копия:  меньше часа назад"
check "state for the program" grep -qE '^\{"archive": [0-9]+, "second": [0-9]+\}$' $R/config/.settings-copies.json
night; says "nothing to do in the same night" "уже есть"

echo "--- second copy: the stick is away, strange or full"
pull; older 30 $SETTINGS/*/info.env $R/second-last
n=$(names nightly | wc -l); code "no stick: the night fails" 1 night; says "and says why" "накопитель не вставлен"
check "the archive has its copy all the same" test "$(names nightly | wc -l)" = $((n + 1))
check "nothing in the empty mount folder" test -z "$(ls -A /run/ptmk-second)"
code "the next try makes no second archive copy" 1 night; check "only one" test "$(names nightly | wc -l)" = $((n + 1))
ptmk "" status; says "status names the failed try" "последняя попытка не удалась: накопитель не вставлен"
code "a stick in a safe with a fresh copy is fine" 0 ptmk "" copies; says "but it was not read" "по памяти этого компьютера"
older 80 $R/second-last; code "an old one is not" 2 ptmk "" copies; ptmk "" status; check "status is not good" test $? -ne 0; says "and says it" "вторая копия:  СТАРАЯ, 3 дн. назад"
disk sde dos 32000000000 0 1 usb; child sde1 sde part exfat; echo 9999-9999 > /fake/uuid/sde1
code "another stick is not taken" 1 night; check "and not touched" test ! -e /fake/content/sde1
sed -i '/^sde/d' /fake/disks; stick exfat; mv $S /tmp/stick; mkdir $S
code "same number, but empty (formatted)" 1 night; says "and says so" "на накопителе нет папки"; check "nothing is written there" test -z "$(ls -A $S)"
rm -rf $S; mv /tmp/stick $S; code "the right stick is back" 0 night; check "copy on it" test "$(second | wc -l)" = 2
ptmk "" status; silent "the error is gone" "последняя попытка"

mkdir "$(dirname "$(newest)")/20990101-000000-nightly.part"
for _ in 1 2 3 4 5 6 7 8 9; do ptmk "" backup; done; check "seven copies stay" test "$(second | wc -l)" = 7
check "no half ones" test -z "$(find $S -name '*.part')"
check "text files of the owner stay" bash -c "echo mine > $S/mine.txt; bash /usr/local/bin/ptmk backup; grep -q mine $S/mine.txt"
echo x >> "$(newest)/config.tgz"; good=$(second | tail -n 2 | head -n 1)
code "a damaged newest copy is found" 0 ptmk "" copies; says "and named" "более новая копия повреждена"
# 3 MB a copy; the stick has room for one more only if old ones go
head -c 3000000 /dev/urandom > $R/config/big.bin; echo 30 > /fake/free-second
ptmk "" backup; check "a small stick: old copies make room" test $? -eq 0
big=$(newest); echo 20 > /fake/free-second; n=$(second | wc -l); m=$(names nightly | tail -n 1)
code "a full stick: the command fails" 1 ptmk "" backup; says "and says what is needed" "мало места"
check "the good copies on it stay" test "$(second | wc -l)" = "$n"; check "the newest too" test -s "$big/config.tgz"
check "the archive has a new copy" test "$(names nightly | tail -n 1)" != "$m"; check "the system runs on" test "$(cat /fake/docker/state)" = running
rm /fake/free-second $R/config/big.bin

# by number, but the last good one stays even behind damaged ones
( . $R/scripts/install.sh; d=$(dirname "$(newest)"); first=$(second | head -n 1)
  for c in $(second | tail -n +2); do echo x >> "$c/config.tgz"; done; drop_nightly "$d" 1; echo "kept $(ls -d "$first")"; second ) > /tmp/log 2>&1
says "the last good copy is never dropped" "kept $S"; check "and only it and the newest stay" test "$(second | wc -l)" = 2

echo "--- second copy: the stick does not answer"
fresh; stick; run "yes\n1\nERASE\n4\n1\nno\n"; n=$(names nightly | wc -l); s=$(second | wc -l); touch /fake/hang; began=$SECONDS
code "a hanging stick is given up" 1 env PTMK_SECOND_LIMIT=3 bash $R/scripts/install.sh backup; check "soon" test $((SECONDS - began)) -lt 40
check "the reason is kept" grep -q "не отвечает" $R/second-error; check "the archive has its copy" test "$(names nightly | wc -l)" = $((n + 1))
rm /fake/hang; code "the next copy works" 0 ptmk "" backup; check "and there is no half one" test "$(second | wc -l),$(find $S -name '*.part' | wc -l)" = $((s + 1)),0

echo "--- second copy: the archive disk is gone"
fresh; stick; run "yes\n1\nERASE\n4\n1\nno\n"; umount $A; act later
code "backup without the archive disk fails" 1 ptmk "" backup; says "for the first place" "диск записей не подключён"
check "but the stick gets its copy from the computer" test "$(second | wc -l)" = 2
rm -rf /tmp/x; mkdir /tmp/x; tar -xzf "$(newest)/config.tgz" -C /tmp/x; check "with the newest entries" grep -q later <<<"$(actions /tmp/x/config)"
check "no work files left" test ! -e $R/backups/second.part
code "ptmk copies: one of two" 2 ptmk "" copies; pull; older 80 $R/second-last; code "ptmk copies: nowhere" 3 ptmk "" copies

echo "--- second copy: passphrase"
fresh; stick; run "yes\n1\nERASE\n4\n1\nyes\nshort\nкириллица-не-годится\n$PHRASE\nwrong\n$PHRASE\n"; check "installation with a passphrase" test $? -eq 0
says "the warning at the installation" "БЕЗ ФРАЗЫ ВТОРУЮ КОПИЮ НЕ ОТКРОЕТ НИКТО"; says "a typing error is found" "Не совпадает"; says "short ones are refused" "Не подходит"
check "closed copy on the stick" test -s "$(newest)/config.tgz.enc"; refuse "no open one" test -e "$(newest)/config.tgz"
refuse "nothing to read in it" grep -rqaE 'SQLite|rtsp|cameras:' $S
refuse "the passphrase is not on the computer" grep -rqF "$PHRASE" $R /var/tmp
check "no leftovers in memory" test -z "$(ls -d /run/ptmk.* 2>/dev/null)"
ptmk "" copies; says "it says closed" "закрыта фразой"
mv $R/second-copy.key /tmp/key; n=$(second | wc -l); code "key is lost: refused" 1 ptmk "" backup; says "never without encryption" "без шифрования не пишу"; check "nothing was written" test "$(second | wc -l)" = "$n"; mv /tmp/key $R/second-copy.key

echo "--- second copy: both disks are lost"
echo "# customer change" >> $R/config/config.yml; act one; ptmk "" backup; m=$(mark); act lost
new_computer() { rm -rf /tmp/keep; mkdir /tmp/keep; cp -a $S /tmp/keep/; fresh; stick; rm -rf $S; cp -a /tmp/keep/sdd1 $S; }
new_computer; run "yes\n1\nERASE\nyes\nwrong phrase here\n4\n0\n$PHRASE\n"; check "new computer, empty archive disk" test $? -eq 0
says "the copy is found" "На втором месте (компьютер"; says "a wrong passphrase is asked again" "Фраза не подошла"; says "no videos: it is said" "Записей видео в копии нет"
check "settings are back" grep -q "customer change" $R/config/config.yml; check "users are back" test "$(users)" = 1; no_password "the old password stays"
check "log is back" test "$(actions)" = "start.1 one start.1"; check "chain is intact" intact; check "nothing before the copy is lost" test "$(loss "$m")" = none
check "no open copy left behind" test ! -e $R/from-second
ptmk "1\n1\nyes\n$PHRASE\n$PHRASE\n" second-copy; ptmk "1\nyes\n$PHRASE\n$PHRASE\n" second-copy; check "the same stick goes on" test $? -eq 0
new_computer; run "yes\n1\nERASE\nyes\n$PHRASE\n4\n1\nyes\n$PHRASE\n$PHRASE\n"; check "restore and go on with the same stick" test $? -eq 0
check "settings are back again" grep -q "customer change" $R/config/config.yml
check "in the same folder" test "$(ls -d $S/ptmk-copy-* | wc -l)" = 1
new_computer; echo x >> "$(newest)/config.tgz.enc"; run "yes\n1\nERASE\nyes\n$PHRASE\n4\n0\n"; check "the newest is damaged: an older one" test "$(users)" = 1; check "log too" intact
new_computer; run "yes\n1\nERASE\nno\n4\n1\nno\n"; check "answer no: a new beginning" test "$(actions)" = start.1
check "the old copies are left alone, in their own folder" test "$(ls -d $S/ptmk-copy-* | wc -l)" = 2
older 1 "$(grep -l . $S/ptmk-copy-*/*/info.env | head -n 1)"; new_computer; run "yes\n1\nERASE\n1\nno\n4\n0\n"; says "two computers on one stick: a question" "Есть несколько копий"

echo "--- second copy: only the archive disk is lost"
fresh; stick; run "yes\n1\nERASE\n4\n1\nno\n"; act one; umount $A; ptmk "" backup; act two
ptmk "DELETE\n" uninstall; says "uninstall keeps the settings on the computer too" "остались в $R-"
sed -i '/^sdc/d' /fake/disks; rm -rf /fake/content/sdc; disk sdc ""; disk sde "" 500000000000 0 0 usb; child sde1 sde part exfat; cp -a $S /fake/content/sde1; echo 1111-2222 > /fake/uuid/sde1; pull
run "yes\n1\nERASE\nyes\n4\n1\nno\n"; check "a new disk, settings from the second place" test "$(actions)" = "start.1 one start.1"; check "chain is intact" intact
says "the disk with the second copy cannot be chosen for the recordings" "НЕЛЬЗЯ: на нём вторая копия настроек"

echo "--- second copy: change and stop"
fresh; stick; run "yes\n1\nERASE\n4\n0\n"; check "answer 0: nothing on the stick" test -z "$(ls -A $S)"
ptmk "1\nyes\n\n" second-copy; says "a phrase is thought out" "фраза:  "; check "of 20 signs" grep -qE 'фраза:  ([a-z2-9]{4}-){4}[a-z2-9]{4}$' /tmp/log; check "not repeated: nothing is set" bash -c "! grep -q SECOND_ID $R/state.env"
ptmk "1\nno\n" second-copy; check "choose it later" test "$(second | wc -l)" = 1
ptmk "0\nno\n" second-copy; check "no: it stays" grep -q SECOND_ID $R/state.env
ptmk "0\nyes\n" second-copy; says "it says what stays on the stick" "пароли камер"; refuse "it is off" grep -q SECOND_ID $R/state.env
mkdir -p "/srv/наш nas"; echo '//nas/Общая\x20папка /srv/наш\x20nas' >> /fake/mounts
ptmk "2\nno\n" second-copy; check "a network folder" bash -c 'ls "/srv/наш nas"/ptmk-copy-*/*-nightly/config.tgz'; says "with spaces in its name" "сетевая папка //nas/Общая папка"; check "kept as it is written" grep -qxF "SECOND_WHERE=/srv/наш nas" $R/state.env; code "and read again" 0 ptmk "" copies; says "both are good" "прочитана и цела"
sed -i '/nas/d' /fake/mounts; n=$(ls "/srv/наш nas"/ptmk-copy-*/ | wc -l); code "it is not connected" 1 ptmk "" backup; says "refused" "сетевая папка не подключена"; check "nothing lands in the empty folder" test "$(ls "/srv/наш nas"/ptmk-copy-*/ | wc -l)" = "$n"
ptmk "DELETE\n\n" uninstall; says "uninstall names the second place" "Вторая копия осталась на своём месте"
rm -rf "/srv/наш nas"
stick ntfs; fresh; stick ntfs; run "yes\n1\nERASE\n4\n"; says "NTFS is refused with advice" "НЕ ПОДХОДИТ: ntfs"

echo "--- check for the acceptance certificate"
check "measurements and verdicts" python3 -m unittest discover -s /src/tests/check
fresh; run "yes\n1\nERASE\n4\n"; cd /tmp || exit 1
before=$(find $R/config $A -type f -exec sha256sum {} + | sort)
python3 /src/tests/check/fake_site.py 8971 & site=$!; /usr/bin/sleep 1
SIGN="admin\ninvented-password\n"
looks() { rm -f /tmp/ptmk-check-*.html; ptmk "${SIGN}24\n2\nyes\nopen\nclosed\nclosed\n" check; cat /tmp/ptmk-check-*.html >> /tmp/log; }
booted=$(awk '$1 == "btime" { print $2 }' /proc/stat); echo $((booted + 7000)) > /fake/login
looks; says "the page is there" "Приложение к акту приёмки"; says "both files are checked" "файл журнала действий цел"
says "the copy is seen" "копия сделана 0 ч назад"; says "ports are seen" "5000 и 8554 наружу не открыты"; silent "no password" "invented-password"
says "file for the second computer" "ptmk-ports.cmd"; check "with the address" grep -q "192.168.1.20" /tmp/ptmk-ports.cmd
check "nothing was changed" test "$before" = "$(find $R/config $A -type f -exec sha256sum {} + | sort)"
bad_line() { says "$1" "НЕ ПРОЙДЕНО  $2"; }
echo 'tcp LISTEN 0 128 0.0.0.0:5000 0.0.0.0:*' > /fake/ports; looks; bad_line "open 5000" "Закрытые порты, на самом сервере: открыты наружу: 5000"
echo 'tcp LISTEN 0 128 127.0.0.1:5000 0.0.0.0:*' > /fake/ports; looks; silent "5000 only for this computer" "НЕ ПРОЙДЕНО  Закрытые порты"; rm /fake/ports
echo 'tcp6 LISTEN 0 128 [::]:5000 [::]:*' > /fake/ports; looks; bad_line "open 5000 over IPv6" "Закрытые порты, на самом сервере: открыты наружу: 5000"
echo 'tcp LISTEN 0 128 *:8554 *:*' > /fake/ports; looks; bad_line "open 8554 on every address" "Закрытые порты, на самом сервере: открыты наружу: 8554"
echo 'tcp6 LISTEN 0 128 [::1]:5000 [::]:*' > /fake/ports; looks; silent "5000 over IPv6 only for this computer" "НЕ ПРОЙДЕНО  Закрытые порты"
echo 'tcp LISTEN 0 128 [::ffff:127.0.0.1]:5000 *:*' > /fake/ports; looks; silent "and written as IPv4 in IPv6" "НЕ ПРОЙДЕНО  Закрытые порты"; rm /fake/ports
echo '8554/tcp -> 0.0.0.0:18554' > /fake/published; looks; bad_line "8554 under another number" "Закрытые порты, на самом сервере: открыты наружу: 8554"; rm /fake/published
echo 'rtsp://admin:geheim@192.168.1.64/1' >> /fake/docker/logs; looks; bad_line "password in the log" "Пароли камер не попадают в журнал программы: строк с открытым паролем: 1"; silent "and not shown" geheim
echo 'rtsp://*:*@192.168.1.64/1 http://cam/flv?user=a&password=*' > /fake/docker/logs; looks; silent "masked ones are fine" "НЕ ПРОЙДЕНО  Пароли"
: > /fake/disabled-ptmk.service; looks; bad_line "no automatic start" "Запуск без входа пользователя"; rm /fake/disabled-ptmk.service
echo Europe/Moscow > /fake/zone; looks; bad_line "wrong time zone" "Часовой пояс: компьютер: Europe/Moscow"; echo Asia/Ashgabat > /fake/zone
echo $(($(/usr/bin/date +%s) - 18000)) > /fake/rtc; looks; bad_line "clock of the board" "Часы компьютера"; rm /fake/rtc
looks; silent "nobody set the clock" "часы переводили"
echo -300 > /fake/clock; looks; says "the clock was set back" "часы переводили назад на 300 с"; rm /fake/clock
sed -i "s/^CREATED=.*/CREATED=$(( $(/usr/bin/date +%s) - 5 * 86400 ))/" $SETTINGS/*/info.env; looks; bad_line "old copy" "Копия настроек"
for f in "$SETTINGS"/*/config.tgz; do cp -p "$f" /tmp/whole.tgz; echo x >> "$f"; done; looks; bad_line "copy that does not read" "Копия настроек: последняя копия не читается"; cp -p /tmp/whole.tgz "$f"
fresh; stick; run "yes\n1\nERASE\n4\n1\nno\n"; looks; says "two places" "копии на обоих местах целые"; pull; older 80 $R/second-last; looks; bad_line "the second copy is old" "Копия настроек: на одном из двух мест"
mv $SETTINGS /tmp/aside; looks; bad_line "no copy" "Копия настроек: копии нет"; mv /tmp/aside $SETTINGS
cp $R/config/frigate.db /tmp/whole.db; break_database; looks; bad_line "broken database" "Базы данных целы: база данных повреждена"
ptmk "$SIGN" check before power; says "no test on a broken system" "не в порядке уже сейчас"; cp /tmp/whole.db $R/config/frigate.db
ptmk "$SIGN" check before disk; says "full disk: what to do" "sudo fallocate -l"; check "the state is kept" test -s $R/site-check/before-disk.json
ptmk "$SIGN" check after disk; says "disk was never full" "диск не был заполнен"; says "test is not passed" "Полный диск: не проверено"
exec 7> $R/site-check/lock; flock -n 7; ptmk "" check report 7>&-; says "only one at a time" "проверка уже открыта в другом окне"; exec 7>&-
ptmk "" check report; silent "free again" "в другом окне"
ptmk "" check after zone; says "after without before" "Сначала нужно: sudo ptmk check before zone"
ptmk "" check before flood; says "unknown test" "sudo ptmk check before power|disk|offline|zone"
ptmk "" check --hours abc; says "wrong number of hours" "sudo ptmk check [--hours 168]"
umount $A; ptmk "" check; says "without the disk" "диск записей не подключён"
kill $site; wait $site 2>/dev/null; cd / || exit 1

echo "--- uninstall"
fresh; run "yes\n1\nERASE\n4\n"; ptmk "delete\n" uninstall; says "wrong word" "ничего не удалено"
ptmk "DELETE\n\n" uninstall; says "recordings stay" "Записи видео остались"; refuse "program is gone" test -e $R
check "fstab is clean" test "$(cat /etc/fstab)" = 'UUID=x / ext4 defaults 0 1'
check "settings are on the archive disk" bash -c 'ls /fake/content/sdc/ptmk-settings/*-uninstall/config.tgz'
: > /fake/writes; run "yes\n1\nyes\nyes\n4\n"; check "installation with the old settings" test "$(users) $(opened)" = "1 1 1"
check "nothing was erased" test ! -s /fake/writes; says "earlier passwords" "прежними именами и паролями"; no_password "no new password"
umount $A; ptmk "" status; says "disk is missing" "НЕ ПОДКЛЮЧЁН"
ptmk "DELETE\n" uninstall; says "without the disk the settings stay" "остались в $R-"; says "and how the office gets them" "USB-накопитель"

echo "--- build-kit: a kit without the licences must not be built"
mkdir -p /tmp/stubbin /tmp/img/layer
printf 'x\n' > /tmp/img/layer/file.txt
tar -czf /tmp/img/layer.tgz -C /tmp/img layer
echo '{"Layers":["layer.tgz"]}' > /tmp/img/manifest.json
tar -cf /tmp/img/image.tar -C /tmp/img manifest.json layer.tgz
cat > /tmp/stubbin/docker <<'STUB'
#!/bin/bash
# just enough docker for build-kit: one small image; /tmp/collector says what
# the licence collector inside it does
if [ "$1 $2" = "image inspect" ]; then
  if [ "$3" = -f ]; then echo amd64; fi
  exit 0
fi
if [ "$1 $2" = "image save" ]; then
  : > /tmp/img/saved
  exec cat /tmp/img/image.tar
fi
if [ "$1" = run ]; then
  case "$(cat /tmp/collector) ${!#}" in
    absent*) echo "python3: can't open file '/opt/frigate/licenses/collect.py'" >&2; exit 2 ;;
    text*) echo "missing: no license text: somepackage-1.0" >&2; exit 3 ;;
    *check) exit 0 ;;
    *export) exec tar -c -C /tmp/img licenses ;;
    # the Docker packages of one system
    *-s) [ -e /tmp/online ] && exec tar -c -C /tmp/img Packages ;;
  esac
fi
exit 1
STUB
chmod 755 /tmp/stubbin/docker
printf '#!/bin/bash\nexit 0\n' > /tmp/stubbin/git
# the collector that the export brings along cannot fetch one source
mkdir -p /tmp/img/licenses
echo '[ "$1" != layers ] || exec cat "$2" > /dev/null; echo "missing: x264-0480cb05fa18.tar.gz from https://example.org: 404" >&2; exit 3' > /tmp/img/licenses/collect.py
printf '#!/bin/bash\nexec bash "$@"\n' > /tmp/stubbin/python3
chmod 755 /tmp/stubbin/git /tmp/stubbin/python3
rm -rf /tmp/kits
# nothing may be left either, a folder "ptmk-kit-check1.building" looks almost like a kit
refused() { # what the collector does, the words expected, the name of the check, options
  echo "$1" > /tmp/collector
  rm -f /tmp/img/saved
  out=$(PATH=/tmp/stubbin:$PATH bash /src/offline/build-kit.sh --image palantirtmk:check-1 --version check1 \
    --output /tmp/kits --docker-version 29.10.2 --containerd-version 2.4.3 --compose-version 5.8.1 \
    --systems debian-13 "${@:4}" 2>&1); rc=$?
  if [ $rc -ne 0 ] && grep -q "$2" <<<"$out" && [ -z "$(ls -A /tmp/kits)" ]; then
    ok "$3"
  else
    bad "$3: rc=$rc $out"
  fi
}
refused absent 'could not be checked' "no kit when the image has no collector"
refused text 'lacks the licence texts or the source code' "no kit when a licence text is missing"
check "and the image is not even saved" test ! -e /tmp/img/saved
refused source 'could not be fetched' "no kit when a source is missing"
says_source() { grep -q 'x264-0480cb05fa18' <<<"$out"; }
check "and the missing source is named" says_source
# a second kit without internet, from the files of the first one
cat > /tmp/img/licenses/collect.py <<'STUB'
if [ "$1" = layers ]; then echo "$2" >> /tmp/layers; exec test -s "$2"; fi
mkdir -p "$2"
if [ "${3-}" = --from ]; then exec cp "$4/x264" "$2/"; fi
if [ -e "$2/x264" ]; then exit 0; fi
if [ -e /tmp/online ]; then echo source > "$2/x264"; exit 0; fi
echo "missing: x264" >&2; exit 3
STUB
echo "Package: docker-ce" > /tmp/img/Packages
echo good > /tmp/collector
build() {
  rm -rf /tmp/kits
  PATH=/tmp/stubbin:$PATH bash /src/offline/build-kit.sh --image palantirtmk:check-1 --version check1 \
    --output /tmp/kits --docker-version 29.10.2 --containerd-version 2.4.3 --compose-version 5.8.1 \
    --systems debian-13 "$@" > /tmp/log 2>&1
}
complete() { [ "$(ls /tmp/kits)" = ptmk-kit-check1 ] && cd /tmp/kits/ptmk-kit-check1 && sha256sum -c --quiet SHA256SUMS && grep -q source licenses/source/x264 && grep -q docker-ce docker/debian-13/Packages; }
touch /tmp/online; build --downloads /tmp/downloads; check "a kit that keeps its downloads" complete
check "the layers of the saved image were looked at" grep -q 'image.tar$' /tmp/layers
rm /tmp/online; build --downloads /tmp/downloads; check "the next kit needs no internet" complete
build; refuse "without the kept files it does" complete
rm -rf /tmp/kits; echo x >> /tmp/downloads/docker/*.tar
refused good 'no Docker packages' "damaged Docker packages are not used" --downloads /tmp/downloads
rm -rf /tmp/stubbin /tmp/img /tmp/kits /tmp/collector /tmp/downloads

echo "--- docker objects of other programs survive every command"
# customers run other things in Docker; the installer may only ever touch
# what it brought itself (its own image name, its own marker, its own
# container, its own network)
plant_foreign() {
  mkdir -p /fake/docker/images /fake/docker/containers /fake/docker/volumes
  echo foreign-app:1 > /fake/docker/images/foreign-app_1
  echo running > /fake/docker/containers/foreign-app
  echo data > /fake/docker/volumes/foreign-data
}
foreign_ok() {
  check "foreign image survives $1" test -e /fake/docker/images/foreign-app_1
  check "foreign container survives $1" test -e /fake/docker/containers/foreign-app
  check "foreign volume survives $1" test -e /fake/docker/volumes/foreign-data
}
fresh; plant_foreign
run "yes\n1\nERASE\n4\n"; check "install with foreign objects" grep -q Готово /tmp/log
foreign_ok install
run "" /media/kit2; check "update ran with foreign objects" grep -q "Обновление готово" /tmp/log
foreign_ok update
ptmk "да\n" rollback; check "rollback ran with foreign objects" grep -q "Прошлая версия работает" /tmp/log
foreign_ok rollback
ptmk "DELETE\nнет\n" uninstall; check "uninstall ran with foreign objects" grep -q "Программа удалена" /tmp/log
foreign_ok uninstall

echo "--- ptmk status with Docker down does not call the log damaged"
fresh; run "yes\n1\nERASE\n4\n"
mv /usr/bin/docker /tmp/docker.saved
ptmk "" status; rc=$?
check "status is not good with Docker down" test $rc -ne 0
check "status does not call the log damaged" bash -c '! grep -q "журнал действий: ПОВРЕЖДЁН" /tmp/log'
says "status says the log could not be checked" "проверить не удалось"
mv /tmp/docker.saved /usr/bin/docker

echo "--- the stand-in refuses to drop a running image, rm honours the name"
fresh; run "yes\n1\nERASE\n4\n"
refuse "rmi of the running image is refused" docker rmi palantirtmk:1
check "the running image is still there" docker image inspect palantirtmk:1
check "rm of ptmk-copy keeps the main container" bash -c 'docker rm -f ptmk-copy >/dev/null; test "$(docker inspect -f "{{.State.Status}}" palantirtmk)" = running'
check "rm of the main container clears it" bash -c 'docker rm -f palantirtmk >/dev/null; test -z "$(docker inspect -f "{{.State.Status}}" palantirtmk 2>/dev/null)"'

echo "--- an honest offer for a copy with a damaged log"
fresh; run "yes\n1\nERASE\n4\n"; ptmk "" backup
last=$SETTINGS/$(names nightly | tail -n 1)
sed -i 's/^LOG=.*/LOG=damaged/' $last/info.env
new_system_disk
run "да\n1\nда\nда\n4\n" $K
says "the offer says the log in the copy is damaged" "в этой копии повреждён"
silent "and it does not promise a whole log" "по день и час копии"

echo
[ $FAILED -eq 0 ] && echo "all fast tests passed" || echo "FAST TESTS FAILED"
exit $FAILED
