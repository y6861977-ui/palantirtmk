#!/bin/bash
# Runs inside the container of run-second.sh. Real: the kernel, mount, blkid,
# wipefs, findmnt, mkfs, FAT, exFAT and ext4 on loop devices over files, SQLite, the
# action log, openssl. Fake, from tests/fast: Docker, systemd, apt, the network.
# shellcheck disable=SC1091,SC2012
set -u
R=/opt/palantirtmk A=/mnt/ptmk-archive K=/kit T=/src/tests
export PTMK_ROOT=$R PTMK_ARCHIVE=$A PTMK_HEALTH_TIMEOUT=1 PTMK_SWAPS=/dev/null
FAILED=0
PHRASE=correct-horse-battery-7

ok() { printf 'PASS %s\n' "$1"; }
bad() { printf 'FAIL %s\n' "$1"; FAILED=1; [ ! -s /tmp/log ] || tail -n 15 /tmp/log | sed 's/^/     | /'; }
check() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
refuse() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then bad "$d"; else ok "$d"; fi; }
says() { check "$1" grep -qF -- "$2" /tmp/log; }

mkdir -p /etc/ptmk-lab /fake/docker /run/systemd/system /tmp /opt
echo "second$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')" > /etc/ptmk-lab/token
: > /etc/ptmk-lab/names; : > /etc/ptmk-lab/devices
TOKEN=$(cat /etc/ptmk-lab/token)
for f in apt-get dpkg dpkg-query hwclock ip sleep ss systemctl systemd-escape timedatectl udevadm; do install -m 755 "$T/fast/bin/$f" /usr/local/sbin/; done
install -m 755 "$T"/lab/shims/{lsblk,findmnt} /usr/local/sbin/
for f in wipefs mkfs.ext4 blockdev; do install -m 755 "$T/lab/shims/write-guard" "/usr/local/sbin/$f"; done
export PATH=/usr/local/sbin:$PATH
ln -sfn "$T" /t
# the disks are files in memory: an empty journal and the lists of files, which the
# kernel writes little by little after the mount, must not fill it
printf '[defaults]\nbase_features = sparse_super,large_file,filetype,resize_inode,dir_index,ext_attr,has_journal,extent,flex_bg,metadata_csum,64bit\nlazy_itable_init = 1\nlazy_journal_init = 1\ninode_ratio = 4194304\n[fs_types]\next4 = {\ninode_size = 256\n}\nsmall = {\ninode_size = 256\n}\nbig = {\ninode_size = 256\n}\n' > /etc/mke2fs.conf
echo Asia/Ashgabat > /fake/zone
echo '2: enp1s0    inet 192.168.1.20/24 scope global enp1s0\ ' > /fake/ip

disks() { bash "$T/lab/disks.sh" "$@"; }
file() { echo "/disks/$TOKEN-$1.img"; }
new_disk() { rm -f "$(file "$1")"; truncate -s "$2" "$(file "$1")"; }
finish() { umount "$A" /run/ptmk-second 2>/dev/null; disks free; }
trap finish EXIT

mkdir -p $K/{docker/debian-12,compose,config,scripts}
cp /src/offline/kit-install.sh $K/install.sh; cp /src/offline/{install.sh,guard-and-start.sh,settings.py,ptmk} $K/scripts/
cp /src/compose/docker-compose.yml $K/compose/; cp /src/compose/config/config.yml $K/config/
echo docker-ce=1 > $K/docker/debian-12/VERSIONS.txt; echo IMAGE=palantirtmk:1 > $K/image.tar
printf 'IMAGE=palantirtmk:1\nIMAGE_MB=10\nBUILT_AT=2026-01-01T00:00:00Z\n' > $K/kit.env
( cd $K && find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum > /tmp/sums && mv /tmp/sums SHA256SUMS )

run() { printf %b "$1" | bash $K/install.sh > /tmp/log 2>&1; }
ptmk() { printf %b "$1" | bash /usr/local/bin/ptmk "${@:2}" > /tmp/log 2>&1; }
py() { PYTHONPATH=/app python3 -c "$@"; }
act() { py "
import sys
from storage import ActionLog, NewActionLogEntry
ActionLog.open('$R/config/action_log/action_log.db').append(NewActionLogEntry(ts_ms=1, actor_kind='user', via='web', action=sys.argv[1], phase='single', result='ok'))" "$1"; }
head_of() { py "
from storage import ActionLog
print(*ActionLog.open('$R/config/action_log/action_log.db').head())"; }
intact() { py "
from storage import ActionLog
r = ActionLog.open('$R/config/action_log/action_log.db').verify(); print(r); raise SystemExit(not r.valid)"; }
actions() { py "
import sqlite3
print(' '.join(r[0] for r in sqlite3.connect('$R/config/action_log/action_log.db').execute('select action from action_log order by seq')))"; }
users() { py "
import sqlite3
print(sqlite3.connect('$R/config/frigate.db').execute('select count(*) from user').fetchone()[0])"; }
nightly() { find $A/ptmk-settings -maxdepth 1 -name '*-nightly*' | wc -l; }
look() { mkdir -p /look; mount -o ro "$(disks dev stick)" /look || return; "$@"; local rc=$?; umount /look; return $rc; }
on_stick() { look find /look -path '*-nightly*' -name config.sha256 | wc -l; }

new_computer() { # everything inside it is new, only the stick is carried over
  umount "$A" 2>/dev/null; disks remove archive; disks remove system
  rm -rf "${R:?}"/* "$R" /usr/bin/docker /usr/local/bin/ptmk /fake/docker /etc/systemd/system/ptmk*; mkdir -p /fake/docker
  echo 'UUID=x / ext4 defaults 0 1' > /etc/fstab
  new_disk system 1G; new_disk archive 120G
  disks add system > /etc/ptmk-lab/root; disks add archive > /dev/null
}
stick() { # stick <vfat|exfat|ext4> <size>
  disks remove stick; new_disk stick "$2"
  case "$1" in ext4) /usr/sbin/mkfs.ext4 -q -F -N 4096 "$(file stick)" ;; *) python3 "$T/second/mkstick.py" "$1" "$(file stick)" 1A2B3C4D ;; esac
  disks add stick >/dev/null
}

for fs in vfat exfat ext4; do
  echo "--- $fs: installation"
  new_computer; stick $fs 80M
  mkdir -p /look; if ! mount "$(disks dev stick)" /look 2>/tmp/log; then echo "SKIP $fs: this kernel cannot mount it: $(cat /tmp/log)"; continue; fi
  echo mine > /look/mine.txt; umount /look
  run "yes\n1\nERASE\n4\n1\nyes\n$PHRASE\n$PHRASE\n"; check "$fs: installation with a closed second copy" test $? -eq 0
  says "$fs: first copy" "Вторая копия: "
  check "$fs: it is there and nothing else was touched" look bash -c 'ls /look/ptmk-copy-*/*-nightly/config.tgz.enc && grep -q mine /look/mine.txt'
  refuse "$fs: nobody can read it" look grep -rqaE 'SQLite|cameras:' /look
  refuse "$fs: not left mounted" mountpoint -q /run/ptmk-second
  ptmk "" copies; check "$fs: ptmk copies" test $? -eq 0; says "$fs: read and whole" "прочитана и цела"

  echo "--- $fs: another device name"
  before=$(disks dev stick); disks remove stick; new_disk other 50M; disks add other >/dev/null; disks add stick >/dev/null
  refuse "$fs: the name is another one" test "$(disks dev stick)" = "$before"
  ptmk "" backup; check "$fs: found all the same" test $? -eq 0; check "$fs: second copy" test "$(on_stick)" = 2
  disks remove other

  echo "--- $fs: full, write-protected, away, pulled out"
  mount "$(disks dev stick)" /look; dd if=/dev/zero of=/look/film.avi bs=1M count=200 2>/dev/null; umount /look
  n=$(nightly); ptmk "" backup; check "$fs: full: the command fails" test $? -eq 1; says "$fs: full: it says so" "ОШИБКА"
  check "$fs: full: the archive has its copy" test "$(nightly)" = $((n + 1)); check "$fs: full: the old ones stay" test "$(on_stick)" = 2
  check "$fs: full: no half copy" look bash -c '! ls -d /look/ptmk-copy-*/*.part'
  mount "$(disks dev stick)" /look; rm /look/film.avi; umount /look
  disks remove stick; disks add stick -r >/dev/null
  n=$(nightly); ptmk "" backup; check "$fs: write-protected: fails" test $? -eq 1; check "$fs: write-protected: the archive has its copy" test "$(nightly)" = $((n + 1))
  ptmk "" copies; check "$fs: write-protected: can still be read" test $? -eq 0
  disks remove stick
  ptmk "" backup; says "$fs: away" "накопитель не вставлен"; check "$fs: away: nothing in the empty folder" test -z "$(ls -A /run/ptmk-second)"
  disks add stick >/dev/null
  # the system lets go of the mount while the copy is being written
  ( . $R/scripts/install.sh; set +e; open_second rw && /usr/bin/umount -l /run/ptmk-second && mkdir ./x.part && echo late > ./x.part/file; cd / ) > /tmp/log 2>&1
  check "$fs: pulled out: nothing in the empty folder" test -z "$(ls -A /run/ptmk-second)"
  ptmk "" backup; check "$fs: and the next copy works" test $? -eq 0; check "$fs: and clears up" look bash -c '! ls -d /look/ptmk-copy-*/*.part'

  echo "--- $fs: a new computer, an empty archive disk, only the stick is old"
  echo "# customer change" >> $R/config/config.yml; act last-entry; ptmk "" backup; check "$fs: last copy" test $? -eq 0
  was=$(head_of); new_computer
  run "yes\n1\nERASE\nyes\n$PHRASE\n4\n1\nyes\n$PHRASE\n$PHRASE\n"; check "$fs: installation from the stick alone" test $? -eq 0
  says "$fs: old names and passwords" "прежними именами и паролями"
  check "$fs: settings" grep -q "customer change" $R/config/config.yml; check "$fs: users" test "$(users)" = 1
  check "$fs: action log" test "$(actions)" = "start.1 last-entry start.1"; check "$fs: its chain" intact
  check "$fs: the last entry is the same one" py "
import sys; from storage import ActionLog
log = ActionLog.open('$R/config/action_log/action_log.db'); raise SystemExit(log._find_loss(log._conn, log.head()[0], (int(sys.argv[1]), sys.argv[2])) is not None)" ${was/ /$'\n'}
  check "$fs: the stick goes on in the same folder" look bash -c '[ "$(ls -d /look/ptmk-copy-* | wc -l)" = 1 ]'
  ptmk "" copies; check "$fs: both places are good" test $? -eq 0
done

echo "--- a network folder with spaces in its name, as the real findmnt shows it"
# a folder in memory takes the place of the network folder; only its type is changed
mkdir -p "/srv/наш nas"; mount -t tmpfs '//nas/Общая папка' "/srv/наш nas"
mv /usr/local/sbin/findmnt /usr/local/sbin/findmnt-lab
printf '#!/bin/bash\n/usr/local/sbin/findmnt-lab "$@" | sed "s#^tmpfs //nas#cifs //nas#"\nexit "${PIPESTATUS[0]}"\n' > /usr/local/sbin/findmnt; chmod 755 /usr/local/sbin/findmnt
new_computer; disks remove stick
run "yes\n1\nERASE\n4\n1\nno\n"; check "network: installation" test $? -eq 0; says "network: its name is readable" "сетевая папка //nas/Общая папка"
check "network: copy" bash -c 'ls "/srv/наш nas"/ptmk-copy-*/*-nightly/config.tgz'
ptmk "" copies; check "network: read again" test $? -eq 0
act last-entry; ptmk "" backup; new_computer
run "yes\n1\nERASE\nyes\n4\n0\n"; check "network: restore on a new computer" test $? -eq 0
check "network: action log" test "$(actions)" = "start.1 last-entry start.1"; check "network: its chain" intact
umount "/srv/наш nas"

echo
[ $FAILED -eq 0 ] && echo "all tests of the second copy passed" || echo "TESTS FAILED"
exit $FAILED
