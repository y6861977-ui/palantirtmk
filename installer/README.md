# palantirtmk installation kit

Customer installation kit for the palantirtmk video system (a private Frigate
fork). It implements the plan in [docs/product/install.md](../../docs/product/install.md):
one dedicated Linux computer per customer, installed offline from a USB drive.

Contents:

- `compose/` - reference compose file and starting configuration for one
  server. Pinned image version, restart after power loss, config and database
  on the system disk, recordings on a separate disk, only the needed ports
  (5000 is never published), `Asia/Ashgabat` time zone, all internet calls
  (version check, WebRTC STUN) disabled, shared memory and cache sized by
  camera count.
- `offline/build-kit.sh` - builds the offline kit on our build computer:
  image as a file, Docker Engine packages, compose plugin, scripts,
  SHA256 checksums, version manifest.
- `offline/install.sh` - the installer for a fresh Debian or Ubuntu server,
  run with sudo from the USB drive without internet. It checks the computer,
  asks in Russian for the recordings disk (never erases without a typed
  confirmation), installs Docker from the kit, sets up autostart, guarantees
  that recordings never fall back to the system disk, waits until the system
  is healthy and shows the address and the one-time first admin password.
  Running it again updates safely. Subcommands: `update`, `rollback`,
  `uninstall` (keeps the recordings), `support-info` (no passwords).
- `docs/installer-guide-ru.md` - step-by-step guide for the installer person,
  in Russian.
- `tests/` - shellcheck plus install tests in throw-away Debian and Ubuntu
  containers without network.

Test locally (needs docker, runs shellcheck in a container):

```sh
tests/run-tests.sh
```
