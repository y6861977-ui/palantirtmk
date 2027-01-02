# palantirtmk installation kit

Installs palantirtmk on one dedicated Linux computer per customer, offline from
a USB stick. The plan behind it is in [docs/product/install.md](../docs/product/install.md).

- `compose/`: compose file and starting settings of a server.
- `offline/build-kit.sh`: builds the kit on our build computer.
- `offline/check-kit.py`: checks a finished kit before it goes to a customer.
- `offline/fetch-docker-debs.sh`: used by it; loads the Docker packages and what
  they need in a clean container of each target system. The key of Docker's
  repository is compared with its known fingerprint, apt checks the signatures.
- `offline/install.sh`: the installer. After the installation the server has it
  as `ptmk` (`status`, `check`, `address`, `backup`, `copies`, `second-copy`,
  `rollback`, `support-info`, `uninstall`).
- `offline/settings.py`: copies and checks the SQLite files; `install.sh` runs it
  with the Python of the system image.
- `offline/check.sh` and `offline/site_check.py`: `ptmk check`, the measurements for
  the acceptance certificate. The first collects what the host knows, the second
  asks the program as an administrator, judges and writes the Russian page.
- `offline/guard-and-start.sh`: starts the system only if the archive disk is mounted.
- `client/`: build of the Windows client installer; on the operator computer it
  shows the server web interface in a native window. See `client/README.md`.
- `docs/installer-guide-ru.md`: the guide for the installer person, also in the
  kit as `GUIDE-RU.txt`.

## Building a kit

```sh
installer/offline/build-kit.sh --image palantirtmk:0.19.0-28dbd76 --version 0.19.0-28dbd76 \
  --output /path/with/space --docker-version 29.10.2 --containerd-version 2.4.3 \
  --compose-version 5.8.1 \
  --client-exe installer/client/dist/PalantirmkClient-Setup-0.1.0.exe
```

`--client-exe` is optional: without it the kit has an empty `client/` folder.
With it the Windows client installer is copied there and listed in `kit.env`
(`CLIENT_INSTALLER`) and `SHA256SUMS`.

Build the client installer first (needs .NET 10 SDK and Inno Setup 6):

```sh
installer/client/build-client.sh 0.1.0
```

Needs docker and internet. One kit serves Debian 12, Debian 13 and Ubuntu 24.04,
the packages take about 80 MB per system. We recommend Debian 13: it gets
free security updates the longest, and the guide follows its installer. Every other system
is refused.

The kit also carries the licence texts and the source code of the open parts
(`docs/product/license-kit.md`). Both come from the lists inside the image, the
source is downloaded and compared with its checksums. This needs python3 (3.11 or
newer) and git on the build computer. No kit is built when a licence text or a
source is missing: the script names what is missing before it saves the image.
A refused build leaves nothing behind.

With `--downloads DIR` the script keeps the source code and the Docker packages in
DIR. The next build checks them and uses them again, so it works without internet.

Check the finished kit before it goes to a customer. The script looks for missing
licence texts and source code and for parts that must not be sold:

```sh
python3 installer/offline/check-kit.py /path/with/space/ptmk-kit-0.19.0-28dbd76
```

At the end the script prints a control code. Give it to the installer person
separately from the stick. The checksums inside the kit find damaged files; only
the comparison of this code finds a kit that somebody has changed on purpose.

## Rules the installer keeps

- When in doubt about a disk, refuse. A disk is offered only if it is a whole,
  internal, writable disk from 100 GB, nobody uses it, it does not hold the
  system, swap or the kit, and everything on it is understood (empty, or plain
  file systems whose contents are shown). RAID, LVM, encryption and unknown data
  are refused. It is erased only after `ERASE` or `СТЕРЕТЬ`.
- Recordings never go to the system disk. Without the archive disk the system
  does not start; it starts by itself when the disk is back.
- An update begins with a checked copy of settings and database. `rollback` and
  `uninstall` never delete the only copy.
- Every night (`ptmk-backup.timer`, made up for five minutes after the next start) a checked
  copy of settings, users, list of recordings and action log goes to
  `ptmk-settings/` on the archive disk, while the system records. SQLite files
  are copied with its backup API. The last 7 stay, and all copies of updates and
  uninstalls. 2 GB of the disk always stay free. `ptmk status` shows the age.
- The second copy (`ptmk second-copy`, also a question of the installation) goes to
  a USB stick, another disk or a network folder that is already mounted. The place
  is known by the UUID of its file system, or the address of the network folder, and
  by a marker in our folder `ptmk-copy-<number>`. The nightly job never makes
  this folder, so nothing lands in an empty mount folder. A stick is mounted only
  while it is used. Nothing is erased or formatted, and NTFS is refused.
- A copy is written as `.part`, synced, read back, compared, then renamed. The
  last 7 stay. To make room, old ones are dropped only if that is enough, and the
  newest whole copy never. The archive copy is made first. The second
  one runs as a process of its own with a time limit (one hour), so a full,
  write-protected or hanging stick does not hold up anything else. If the archive
  disk is away, the second copy is made straight from the computer.
- With a passphrase the second copy is `config.tgz.enc`: scrypt (128 MB), AES-256-CTR by
  the `openssl` of the system image, HMAC-SHA256 over the whole file, checked before
  anything is unpacked. The computer keeps only the derived key
  (`second-copy.key`), not the passphrase. Without the key no copy is written. Date, version,
  image name and the head of the action log (`info.env`) stay readable.
- `ptmk copies` reads the copies at both places. Exit code 0: whole and younger than 50
  hours everywhere; 2: not at one of two places; 3: at no place; 1: the command
  itself failed. A stick that is away counts by what the computer remembers.
- After every copy `.settings-copies.json` in the settings folder says when each place
  got its last good one. The program shows a notice after 3 days.
- The action log is kept for ever. A rollback keeps the present log, not the one
  from the copy. When settings come back from the archive disk, a newer log on
  the computer is not overwritten. Of two logs that do not continue each other
  both are kept (`action_log.other-<time>`). An old nightly copy is dropped only if the
  present log contains its last entry; otherwise it is renamed to `-kept`.
- Nothing from the kit is used before all checksums are right. Files that are
  not in the list are refused, `kit.env` is read, never executed.
- Only 8971 and 8555 are published. 5000 has no password and stays closed, 8554 too.

## Rules of `ptmk check`

- It reads. It signs in and out (both are in the action log), changes no setting and
  deletes nothing. The speed of the archive disk is measured with a file without a
  name, which is gone even after a power cut. Its own notes are in
  `/opt/palantirtmk/site-check`.
- The name and password are typed at the prompt, and are never an argument, in a
  file or on the page. Camera addresses are not on the page either.
- A line is "passed" only if something was measured and nothing was wrong. A value
  that could not be read makes it "not checked". Answers of a person are marked.
- `before` and `after` compare the same system around a test that a person makes:
  power, full disk, a day without internet, time zone. `before power` writes the
  time every second until the plug is pulled, so the loss is known to a second.
- Gaps are counted with the clock of the computer. A clock that was set meanwhile can
  hide one, so the journal is searched for jumps of 2 seconds and more, and the lines
  about recording are then "not checked". A board that stops its clock while the plug
  is out, and goes on afterwards, is not noticed: compare the time with a phone.
- The exit code is 0 if nothing has failed, 1 if something has, 3 if the cameras could
  not be looked at. Code 0 does not mean that everything was checked, the page says it.
- The ports are TCP only. One check runs at a time.
- Only `before` and `after` for `offline` and `zone` look for internet, to prove
  that there is none.

## Tests

```sh
installer/tests/run-fast.sh               # about two minutes, fake disks and fake Docker
installer/tests/run-second.sh             # one minute, real FAT, exFAT and ext4, fake Docker
python3 -m unittest discover -s installer/tests/check   # ptmk check alone, on Linux
installer/tests/run-lab.sh debian-13      # about 15 minutes per system
```

`run-second.sh` needs the stand-in image that `run-fast.sh` builds. It checks the
second copy on loop devices, up to a new computer with an empty archive disk.

`run-lab.sh` builds real kits with a small stand-in image and installs them in a
container with systemd: real Docker packages, mkfs, mount, fstab, a killed
"computer", a missing disk, and a lost system disk: a new computer that gets the
old archive disk. Its disks are sparse files behind loop devices.
Three guards keep it away from real disks, they are described at the top of the
script. It needs a privileged-like container, so run it on a developer computer.
`PTMK_TEST_WORK` sets the folder for its files, `PTMK_KEEP_KITS=1` uses the kits
of the last run again, `PTMK_KEEP_LAB=1` keeps the container after a failure.
