#!/bin/bash
# Runs inside the container of run-fast.sh.
set -u
R=/opt/palantirtmk A=/mnt/ptmk-archive K=/media/kit
export PTMK_ROOT=$R PTMK_ARCHIVE=$A PTMK_HEALTH_TIMEOUT=1 PTMK_SWAPS=/fake/swaps PTMK_CPUINFO=/fake/cpu PTMK_MEMINFO=/fake/mem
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
  cp /src/offline/{install.sh,guard-and-start.sh,ptmk} "$1/scripts/"
  cp /src/compose/docker-compose.yml "$1/compose/"; cp /src/compose/config/config.yml "$1/config/"
  echo "docker-ce=1" | tee "$1"/docker/{debian-12,debian-13,ubuntu-24.04}/VERSIONS.txt >/dev/null
  printf 'IMAGE=palantirtmk:%s\nIMAGE_MB=10\nBUILT_AT=%s\n' "$2" "$3" > "$1/kit.env"
  echo "IMAGE=palantirtmk:$2" > "$1/image.tar"
  sums "$1"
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
says "first password" "0123456789abcdef0123456789abcdef"
check "08 cameras are eight" grep -q PTMK_SHM_SIZE=1024m $R/compose/.env
check "address for WebRTC" grep -q 192.168.1.20:8555 $R/config/config.yml
check "settings are closed" test "$(stat -c %a $R $R/compose/.env | paste -sd,)" = 700,600
check "Docker comes only from the kit" grep -q 'Dir::Etc::sourceparts=/dev/null' /fake/apt
run ""; says "same kit again" "уже установлена"; silent "password is shown once" 0123456789abcdef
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
ptmk "да\n" rollback; check "rollback" grep -q palantirtmk:2 $R/compose/.env
refuse "database is from before the update" grep -q "opened by 3" $R/config/frigate.db
check "newer database is kept aside" grep -q "opened by 3" $R/backups/*-before-rollback/config/frigate.db
ptmk "да\n" rollback; says "no second rollback" "возвращаться не к чему"
echo BROKEN >> $R/config/frigate.db; rm $R/config/broken-3; run "" /media/kit3; says "broken database: no update" "без проверенной копии настроек"
check "and version 2 runs on" test "$(cat /fake/docker/image /fake/docker/state | paste -sd,)" = palantirtmk:2,running
ptmk "DELETE\nнет\n" uninstall; says "uninstall with a broken database keeps the only copy" "остались в $R-"
check "the only copy is there" bash -c "test -s $R-*/config/frigate.db"

echo "--- two copies in the same second"
fresh; run "yes\n1\nERASE\n4\n"
# shellcheck disable=SC1091
( . $R/scripts/install.sh; copy_settings same && echo second > $R/config/second && copy_settings same && echo "$BACKUP" ) > /tmp/log 2>&1
check "the second copy gets its own folder" bash -c "tar -tzf $R/backups/same-2/config.tgz | grep -q second"
refuse "the first copy is unchanged" bash -c "ls $R/backups/same | grep part"

echo "--- uninstall"
fresh; run "yes\n1\nERASE\n4\n"; ptmk "delete\n" uninstall; says "wrong word" "ничего не удалено"
ptmk "DELETE\n\n" uninstall; says "recordings stay" "Записи видео остались"; refuse "program is gone" test -e $R
check "fstab is clean" test "$(cat /etc/fstab)" = 'UUID=x / ext4 defaults 0 1'
check "settings are on the archive disk" bash -c 'test -s /fake/content/sdc/ptmk-settings/*/config.tgz'
: > /fake/writes; run "yes\n1\nyes\nyes\n4\n"; check "installation with the old settings" test "$(grep -c '^user$' $R/config/frigate.db)" = 1
check "nothing was erased" test ! -s /fake/writes; says "earlier passwords" "прежними именами и паролями"; silent "no new password" 0123456789abcdef
umount $A; ptmk "" status; says "disk is missing" "НЕ ПОДКЛЮЧЁН"
ptmk "DELETE\n" uninstall; says "without the disk the settings stay" "остались в $R-"

echo
[ $FAILED -eq 0 ] && echo "all fast tests passed" || echo "FAST TESTS FAILED"
exit $FAILED
