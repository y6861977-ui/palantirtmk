# palantirtmk installation kit

Installs palantirtmk on one dedicated Linux computer per customer, offline from
a USB stick. The plan behind it is in [docs/product/install.md](../docs/product/install.md).

- `compose/`: compose file and starting settings of a server.
- `offline/build-kit.sh`: builds the kit on our build computer.
- `offline/fetch-docker-debs.sh`: used by it; loads the Docker packages and what
  they need in a clean container of each target system. The key of Docker's
  repository is compared with its known fingerprint, apt checks the signatures.
- `offline/install.sh`: the installer. After the installation the server has it
  as `ptmk` (`status`, `address`, `rollback`, `support-info`, `uninstall`).
- `offline/guard-and-start.sh`: starts the system only if the archive disk is mounted.
- `docs/installer-guide-ru.md`: the guide for the installer person, also in the
  kit as `GUIDE-RU.txt`.

## Building a kit

```sh
installer/offline/build-kit.sh --image palantirtmk:0.19.0-28dbd76 --version 0.19.0-28dbd76 \
  --output /path/with/space --docker-version 29.10.2 --containerd-version 2.4.3 \
  --compose-version 5.8.1
```

Needs docker and internet. One kit serves Debian 12, Debian 13 and Ubuntu 24.04,
the packages take about 80 MB per system. We recommend Debian 13: it gets
free security updates the longest, and the guide follows its installer. Every other system
is refused.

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
- Nothing from the kit is used before all checksums are right. Files that are
  not in the list are refused, `kit.env` is read, never executed.
- Only 8971 and 8555 are published. 5000 has no password and stays closed, 8554 too.

## Tests

```sh
installer/tests/run-fast.sh               # under a minute, fake disks and fake Docker
installer/tests/run-lab.sh debian-13      # about 15 minutes per system
```

`run-lab.sh` builds real kits with a small stand-in image and installs them in a
container with systemd: real Docker packages, mkfs, mount, fstab, a killed
"computer" and a missing disk. Its disks are sparse files behind loop devices.
Three guards keep it away from real disks, they are described at the top of the
script. It needs a privileged-like container, so run it on a developer computer.
`PTMK_TEST_WORK` sets the folder for its files, `PTMK_KEEP_KITS=1` uses the kits
of the last run again, `PTMK_KEEP_LAB=1` keeps the container after a failure.
