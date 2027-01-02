#!/bin/bash
# Steps that run inside the lab container, started one by one by run-lab.sh.
# shellcheck disable=SC2329,SC1091  # steps are called by name; the kit exists only in the lab
set -u
# shellcheck source=installer/tests/lab/lib.sh
. /lab/lib.sh

step_prepare() {
  install -m 755 /lab/shims/lsblk /lab/shims/findmnt /usr/local/sbin/
  local t
  for t in wipefs mkfs.ext4 blockdev; do install -m 755 /lab/shims/write-guard "/usr/local/sbin/$t"; done
  local stick
  stick=$(bash /lab/disks.sh add stick)
  mkfs.ext4 -q -F "$stick" && mount "$stick" /media
  bash /lab/disks.sh add archive >/dev/null
  local sys
  sys=$(bash /lab/disks.sh add system)
  mkfs.ext4 -q -F "$sys"
  echo "$sys" > /etc/ptmk-lab/root
  refuse "lab guard stops a write to a device that is not ours" wipefs /dev/sda
  refuse "the container cannot open a real disk" bash -c 'mknod /tmp/sda b 8 0 && head -c 1 /tmp/sda'
}

inspect() { # prints the reason for refusing, or "usable" and the contents
  ( set +eu; . /media/kit1/scripts/install.sh; set +eu; make_tmp; find_protected_disks; inspect_disk "$1"
    if [ -n "$REFUSE" ]; then echo "refused: $REFUSE"; else echo "usable old=$OLD_ARCHIVE $CONTENT"; fi ) 2>&1
}
expect() { # expect <text> <dev> <description>
  local out; out=$(inspect "$2")
  if grep -qF "$1" <<<"$out"; then ok "$3"; else bad "$3: $out"; fi
}

step_disks() {
  local sys archive stick d
  sys=$(bash /lab/disks.sh dev system); archive=$(bash /lab/disks.sh dev archive); stick=$(bash /lab/disks.sh dev stick)
  expect "refused: на нём система" "$sys" "system disk is refused"
  expect "refused: на нём система" "$stick" "disk with the kit is refused"
  expect "usable" "$archive" "empty disk is usable"

  d=$(bash /lab/disks.sh add other)
  mkfs.xfs -q -f "$d"; mkdir -p /srv/data; mount "$d" /srv/data; echo accounts > /srv/data/accounts.db; sync
  expect "refused: подключён" "$d" "mounted data disk is refused"
  umount /srv/data
  expect "accounts.db" "$d" "contents of an unmounted disk are shown"
  mount "$d" /srv/data; check "looking at a disk leaves its files alone" has /srv/data/accounts.db accounts; umount /srv/data

  # a disk held without a mount: the kernel's exclusive lock decides
  perl -e 'use Fcntl; sysopen(my $f, $ARGV[0], O_RDWR | O_EXCL) or die; sleep 15' "$d" & sleep 1
  expect "refused: занят" "$d" "disk in use without a mount is refused"; kill %1; wait 2>/dev/null

  /usr/sbin/wipefs -aq "$d"; dd if=/dev/urandom of="$d" bs=1M count=2 status=none
  expect "refused: на нём данные неизвестного вида" "$d" "unknown (encrypted) data is refused"
  echo -n test | cryptsetup -q luksFormat --pbkdf pbkdf2 --pbkdf-force-iterations 1000 "$d" - 2>/dev/null
  expect "refused: на нём особые данные (crypto_LUKS)" "$d" "encrypted disk is refused"
  /usr/sbin/wipefs -aq "$d"; dd if=/dev/zero of="$d" bs=1M count=32 status=none
  # a RAID 1 member as mdadm writes it: superblock 1.2 at 4 KiB
  python_md "$d"
  /usr/sbin/wipefs -aq "$d"; dd if=/dev/zero of="$d" bs=1M count=32 status=none

  if [ -e /etc/ptmk-lab/dm ]; then
    pvcreate -qq --devices "$d" "$d" >/dev/null 2>&1
    expect "refused: на нём особые данные (LVM2_member)" "$d" "LVM disk is refused"
    local vg; vg="lab$(cut -c1-8 /etc/ptmk-lab/token)"
    vgcreate -qq --devices "$d" "$vg" "$d" >/dev/null 2>&1
    DM_DISABLE_UDEV=1 lvcreate -qq --devices "$d" -Zn -Wn -L 1G -n root "$vg" >/dev/null 2>&1; dmsetup mknodes
    expect "refused: входит в RAID, LVM" "$d" "disk with an active LVM volume is refused"
    cp /etc/ptmk-lab/root /tmp/root; echo "/dev/mapper/$vg-root" > /etc/ptmk-lab/root
    expect "refused: на нём система" "$d" "system disk with LVM is found (Ubuntu Server)"
    cp /tmp/root /etc/ptmk-lab/root
    DM_DISABLE_UDEV=1 dmsetup remove "$vg-root"; /usr/sbin/wipefs -aq "$d"; dd if=/dev/zero of="$d" bs=1M count=32 status=none
  fi
  if [ -e /etc/ptmk-lab/parts ]; then
    parted -s "$d" mklabel gpt mkpart a 1MiB 1GiB mkpart b 1GiB 2GiB; partx -u "$d" 2>/dev/null
    local p n
    for p in 1 2; do n=$(cat "/sys/block/${d##*/}/${d##*/}p$p/dev"); [ -b "${d}p$p" ] || mknod "${d}p$p" b "${n%:*}" "${n#*:}"; done
    mkfs.ext4 -q -F "${d}p1"; mkdir -p /srv/p; mount "${d}p1" /srv/p; echo x > /srv/p/photo.jpg
    expect "refused: подключён" "$d" "disk with a mounted partition is refused"
    umount /srv/p
    expect "photo.jpg" "$d" "contents of partitions are shown"
    dd if=/dev/urandom of="${d}p2" bs=1M count=1 status=none
    expect "refused: на нём данные неизвестного вида" "$d" "partition with unknown data is refused"
    dd if=/dev/zero of="${d}p2" bs=1M count=1 status=none
    ( set +eu; . /media/kit1/scripts/install.sh; mkdir -p "$PTMK_ROOT"; format_archive_disk "$d" ) > /tmp/format.log 2>&1
    expect "usable old=no" "$d" "disk with partitions is formatted as a whole"
    partx -d "$d" 2>/dev/null; rm -f "${d}p1" "${d}p2" "$R/format-pending"
  fi
  # leave a data disk behind for the choice in the next step
  mkfs.xfs -q -f "$d"
}

python_md() {
  perl -e 'use bytes; open(my $f, "+<", $ARGV[0]) or die; seek($f, 4096, 0);
    my $s = pack("V V V V", 0xa92b4efc, 1, 0, 0) . ("\x11" x 16) . ("\0" x 32) . pack("Q< V V Q< V V", 0, 1, 0, 200000000, 0, 2) . pack("V", 0) . ("\0" x 28);
    $s .= pack("Q< Q< Q< Q<", 2048, 200000000, 8, 0) . pack("V V", 0, 0) . ("\x22" x 16) . ("\0" x 8) . pack("Q< Q< Q< V V", 0, 0, 0, 0, 2);
    $s .= "\0" x (256 - length $s); $s .= pack("v2", 0, 1);
    my ($sum, $t) = (0, $s); $sum += $_ for unpack("V*", $t); $sum = ($sum & 0xffffffff) + ($sum >> 32); $sum = ($sum & 0xffffffff) + ($sum >> 32);
    substr($s, 216, 4) = pack("V", $sum & 0xffffffff); print $f $s; close $f' "$1"
  expect "refused: на нём особые данные (linux_raid_member)" "$1" "RAID member is refused"
}

step_kit() {
  cp -R /media/kit1 /media/bad
  echo x > /media/bad/docker/docker-0.deb
  run /tmp/k1 "" bash /media/bad/install.sh; check "extra file in the kit is refused" has /tmp/k1 "лишние файлы"
  rm /media/bad/docker/docker-0.deb; echo 'touch /tmp/pwned' >> /media/bad/kit.env
  run /tmp/k2 "" bash /media/bad/install.sh; check "changed kit is refused" has /tmp/k2 "повреждены или изменены"
  refuse "kit.env is not executed" test -e /tmp/pwned
  rm -rf /media/bad
  refuse "nothing was installed" test -e "$R/compose"
}

step_install() {
  local archive other n m
  archive=$(bash /lab/disks.sh dev archive)
  other=$(bash /lab/disks.sh dev other) || { other=$(bash /lab/disks.sh add other); mkfs.xfs -q -f "$other"; }
  n=$(number_of "$archive"); m=$(number_of "$other")

  run /tmp/i0 "yes\n$n\n" bash /media/kit1/install.sh
  check "closed input stops before erasing" has /tmp/i0 "ввод закончился"
  check "disk is still empty" test -z "$(/usr/sbin/wipefs "$archive")"
  run /tmp/i1 "yes\n$m\nerase\n$m\nнет\n" bash /media/kit1/install.sh
  check "wrong word erases nothing" test "$(/usr/sbin/wipefs -niO TYPE "$other")" = xfs

  date +%s > /tmp/start
  run /tmp/install.log "yes\n99\n$n\nERASE\n0\n1000\n08\n0\n" bash /media/kit1/install.sh || { bad "installation"; tail -n 40 /tmp/install.log; return; }
  cp /tmp/install.log /var/lib/ptmk-lab-install.log # a restart empties /tmp
  ok "installation finished in $(( $(date +%s) - $(cat /tmp/start) )) seconds"
  check "Docker comes from the kit" grep -q "$(sed -n 's/^docker-ce=//p' "/media/kit1/docker/$(cat /etc/ptmk-lab/system)/VERSIONS.txt")" <(dpkg-query -W docker-ce)
  check "system is healthy" healthy
  check "password is shown" grep -qE 'пароль: +[0-9a-f]{32}$' /tmp/install.log
  check "certificate warning is explained" has /tmp/install.log "сертификат создал сам этот компьютер"
  check "only 8971 and 8555 are open" test "$(docker port palantirtmk | sed 's/.*://' | sort -u | paste -sd,)" = 8555,8971
  refuse "5000 does not answer" bash -c 'exec 3<>/dev/tcp/127.0.0.1/5000'
  check "log size is limited" test "$(docker inspect -f '{{index .HostConfig.LogConfig.Config "max-size"}}' palantirtmk)" = 20m
  check "folder is closed to other accounts" test "$(stat -c %a "$R")" = 700
  check "archive is closed to other accounts" test "$(stat -c %a "$A")" = 700
  refuse "another account cannot read the settings" setpriv --reuid 65534 --clear-groups cat "$R/config/config.yml"
  check "server address is in the settings" grep -qE '^ +- ([0-9]+\.){3}[0-9]+:8555$' "$R/config/config.yml"
  check "archive is in fstab once" test "$(grep -c " $A " /etc/fstab)" = 1
  check "recordings go to the archive disk" wait_for 20 recorded
  check "status is good" ptmk status
  check "first copy of the settings is made" test "$(nightly)" = 1
}

step_again() {
  run /tmp/again "" bash /media/kit1/install.sh; check "same kit again changes nothing" has /tmp/again "уже установлена"
  check "still running" healthy
}

step_update() {
  echo "# customer change" >> "$R/config/config.yml"
  chown 1000:1000 "$R/config/config.yml"
  run /tmp/u2 "" bash /media/kit2/install.sh || { bad "update"; tail -n 30 /tmp/u2; return; }
  check "update finished" has /tmp/u2 "Обновление готово"
  check "new version runs" test "$(docker inspect -f '{{.Config.Image}}' palantirtmk)" = palantirtmk:standin-2
  check "settings kept" has "$R/config/config.yml" "customer change"
  check "owner of the settings kept" test "$(stat -c %u "$R/config/config.yml")" = 1000
  run /tmp/u1 "" bash /media/kit1/install.sh; check "older kit is refused" has /tmp/u1 "старше установленной"

  touch "$R/config/broken-3"
  PTMK_HEALTH_TIMEOUT=15 run /tmp/u3 "" bash /media/kit3/install.sh
  check "broken update says how to go back" has /tmp/u3 "sudo ptmk rollback"
  local backup; backup=$(sed -n 's/^PREVIOUS_BACKUP=//p' "$R/state.env")
  PTMK_HEALTH_TIMEOUT=15 run /tmp/u3 "" bash /media/kit3/install.sh
  check "second try keeps the good copy" test "$backup" = "$(sed -n 's/^PREVIOUS_BACKUP=//p' "$R/state.env")"
  check "the broken version has changed the database" grep -q 3 <(db "select version from opened order by rowid desc limit 1")

  cp "$backup/config.tgz" /tmp/good.tgz; truncate -s 300 "$backup/config.tgz"
  run /tmp/r0 "yes\n" ptmk rollback; check "damaged copy is refused" has /tmp/r0 "ничего не изменено"
  check "settings are still there" has "$R/config/config.yml" "customer change"
  cp /tmp/good.tgz "$backup/config.tgz"
  run /tmp/r1 "no\n" ptmk rollback; check "rollback can be cancelled" has /tmp/r1 "отменено"
  local before; before=$(last_action)
  run /tmp/r2 "да\n" ptmk rollback || { bad "rollback"; tail -n 30 /tmp/r2; return; }
  check "version 2 runs again" test "$(docker inspect -f '{{.Config.Image}}' palantirtmk)" = palantirtmk:standin-2
  check "database is from before the update" test "$(db "select count(*) from opened where version='3'")" = 0
  check "settings are back" has "$R/config/config.yml" "customer change"
  check "action log did not go back" test "$(last_action)" -ge "$before"
  check "action log knows the broken version" grep -q "start.3 " <<<"$(actions) "
  check "chain of the action log is intact" intact
  check "newer settings were kept aside" bash -c "ls -d $R/backups/*-before-rollback/config"
  check "recordings untouched" recorded
}

step_nightly() { # as systemd does it at night, while the system records
  check "timer is on" systemctl is-active ptmk-backup.timer
  systemctl start ptmk-backup.service
  check "no second copy in the same night" test "$(nightly)" = 1
  a_day_later
  check "copy by the service" systemctl start ptmk-backup.service
  check "one more copy" test "$(nightly)" = 2
  check "recording went on" healthy
  local last; last=$(find "$A/ptmk-settings" -maxdepth 1 -name '*-nightly' | sort | tail -n 1)
  check "only root can read it" test "$(find "$last" -type f -printf '%u %m\n' | sort -u)" = "root 600"
  rm -rf /tmp/copy; mkdir /tmp/copy; tar -xzf "$last/config.tgz" -C /tmp/copy
  check "database in the copy is sound" test "$(db 'pragma integrity_check' /tmp/copy/config)" = ok
  check "recordings are listed in it" test "$(db 'select count(*) from recordings' /tmp/copy/config)" -gt 5
  run /tmp/st "" ptmk status; check "status shows the copy" has /tmp/st "копия настроек: меньше часа назад"
  # the computer was off at night; five minutes are too long for the test
  a_day_later
  mkdir -p /etc/systemd/system/ptmk-backup.timer.d
  printf '[Timer]\nOnBootSec=15s\n' > /etc/systemd/system/ptmk-backup.timer.d/lab.conf
}
a_day_later() { sed -i "s/^CREATED=.*/CREATED=$(( $(date +%s) - 90000 ))/" "$A"/ptmk-settings/*-nightly/info.env; }

step_before_loss() {
  echo "# last customer change" >> "$R/config/config.yml"
  sleep 8
  check "last night's copy" ptmk backup
  last_action > "$A/lab-last-action"
}

step_lost() { # a new computer, only the archive disk is the old one
  local n; n=$(number_of "$(bash /lab/disks.sh dev archive)")
  run /tmp/lost "yes\n$n\nyes\nyes\n4\n0\n" bash /media/kit1/install.sh || { bad "installation after the loss"; tail -n 40 /tmp/lost; return; }
  check "it offers the copy with the log" has /tmp/lost "Журнал действий вернётся вместе с ними"
  check "system is healthy" healthy
  check "settings are back" has "$R/config/config.yml" "last customer change"
  check "users are back" test "$(db "select count(*) from user")" = 1
  check "no new password" hasnt /tmp/lost "Первый вход"
  check "recordings are visible again" visible
  check "action log goes on" test "$(last_action)" -ge "$(cat "$A/lab-last-action")"
  check "chain of the action log is intact" intact
  check "status is good" ptmk status
}

step_power_no_disk() { # after a hard stop, archive disk missing at boot
  sleep 25
  refuse "archive disk is not there" mountpoint -q "$A"
  refuse "Docker did not start the system by itself" running
  check "nothing was written to the system disk" test -z "$(ls -A "$A")"
  refuse "status shows the problem" ptmk status
  bash /lab/disks.sh nodes; bash /lab/disks.sh udev
  check "disk returns: system starts by itself" wait_for 100 running
  check "recordings go to the disk" mountpoint -q "$A"
}

step_power() { # after a hard stop with all disks
  check "system starts by itself" wait_for 100 healthy
  check "archive disk is mounted" mountpoint -q "$A"
  check "the missed night is made up for" wait_for 120 bash -c "test \$(find $A/ptmk-settings -maxdepth 1 -name '*-nightly' | wc -l) -ge 3"
  check "password is not asked again, data is there" test "$(db "select count(*) from user")" = 1
}

step_uninstall() {
  mount "$(bash /lab/disks.sh dev stick)" /media 2>/dev/null
  run /tmp/support "" ptmk support-info
  local f; f=$(ls -t ptmk-support-*.tar.gz | head -n 1); mkdir -p /tmp/s; tar -xzf "$f" -C /tmp/s
  local pw; pw=$(sed -n 's/.*пароль: *//p' /var/lib/ptmk-lab-install.log)
  check "the password of the installation is known to the test" test "${#pw}" = 32
  refuse "support report has no password" grep -rqF "$pw" /tmp/s
  run /tmp/un0 "delete\n" ptmk uninstall; check "wrong word removes nothing" has /tmp/un0 "ничего не удалено"
  run /tmp/un1 "DELETE\nнет\n" ptmk uninstall || { bad "uninstall"; tail -n 20 /tmp/un1; }
  refuse "program is gone" test -e "$R"
  check "computer is clean" bash -c "! test -e /usr/local/bin/ptmk && ! grep -q ptmk /etc/fstab && ! mountpoint -q $A"
  check "message about recordings is right" has /tmp/un1 "Записи видео остались"

  local n; n=$(number_of "$(bash /lab/disks.sh dev archive)")
  run /tmp/re "yes\n$n\nyes\nyes\n8\n0\n" bash /media/kit2/install.sh || { bad "installation with old settings"; tail -n 30 /tmp/re; return; }
  check "settings came back from the archive disk" has "$R/config/config.yml" "customer change"
  check "database came back" test "$(db "select count(*) from user")" = 1
  check "old recordings are still there" recorded

  run /tmp/un2 "УДАЛИТЬ\nСТЕРЕТЬ-АРХИВ\n" ptmk uninstall
  check "message after erasing is right" has /tmp/un2 "Записи видео стёрты"
  check "message does not say the opposite" hasnt /tmp/un2 "остались на диске архива."
}

step_interrupted() { # the first start is not healthy in time
  local n; n=$(number_of "$(bash /lab/disks.sh dev archive)")
  mkdir -p "$R/config"; cp /media/kit1/config/config.yml "$R/config/"; touch "$R/config/broken-1"; chmod 700 "$R"
  PTMK_HEALTH_TIMEOUT=10 run /tmp/p1 "yes\n$n\nyes\n4\n0\n" bash /media/kit1/install.sh
  check "first try fails" has /tmp/p1 "запустите ту же команду ещё раз"
  check "password was shown all the same" grep -qE 'пароль: +[0-9a-f]{32}$' /tmp/p1
  # worst case: the password was never seen and the log is gone
  sed -i '/PASSWORD_SHOWN/d' "$R/state.env"; docker rm -f palantirtmk >/dev/null
  rm "$R/config/broken-1"
  run /tmp/p2 "yes\nyes\n4\n0\n" bash /media/kit1/install.sh || { bad "second try"; tail -n 30 /tmp/p2; }
  check "a new password is shown" grep -qE 'пароль: +[0-9a-f]{32}$' /tmp/p2
  check "earlier settings were kept aside" bash -c "ls $R/backups/unfinished-*/frigate.db"
}

"step_$1"
exit "$FAILED"
