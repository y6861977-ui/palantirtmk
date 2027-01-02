# Licenses of the parts we ship

What a customer has to receive together with the program, and how it gets there.
What the seller does is described in Russian in `docs/product/license-kit.md`.

| File | Content |
| --- | --- |
| `components.json` | Programs that are not Python, npm or Debian packages: version, license, source |
| `source-lists/` | The sources inside the prebuilt FFmpeg files, pinned one by one |
| `texts/` | License texts, also for the few packages that carry none themselves |
| `nginx-vod-module/palantirtmk.patch` | Our changes to the AGPL module, applied by `docker/main/build_nginx.sh` |
| `web/index.html` | The page at `/licenses/` that offers the source, as section 13 of the AGPL asks |
| `SOURCE-OFFER.txt` | The written offer, filled in by the seller |
| `collect.py` | Collects the texts during the image build and exports them for the kit |

## In the image

The build adds `python/`, `npm/`, `debian/index.json` and `INDEX.txt` to
`/opt/frigate/licenses`. `INDEX.txt` names every part. Its last section, "To check
before a sale", lists what is still open: packages without a license text or with
terms of their own, GPL code inside our own program, and parts whose source we do
not have in full.

The page is served at `/licenses/` without a login. The complete source of our
nginx is at `/licenses/source/nginx-source.tar.gz`: the original archives, our
patch and the build script.

## In the installation kit

`installer/offline/build-kit.sh` runs these commands:

```sh
docker run --rm --network none --entrypoint python3 IMAGE \
    /opt/frigate/licenses/collect.py check
docker run --rm --network none --entrypoint python3 IMAGE \
    /opt/frigate/licenses/collect.py export | tar -x -C KIT
python3 KIT/licenses/collect.py sources KIT/licenses/source
```

`check` and `sources` exit with 3 and name every gap when a license text or a source is
missing, and then there is no kit.

Only the `standard` image gets a kit. The other variants contain parts that
`components.json` does not list, for example the FFmpeg with GPL code that the Jetson
image builds for itself, so `export` refuses them.

`export` fills `KIT/licenses` and needs no network. `sources` downloads what the GPL and
LGPL parts were built from, needs git, writes `SOURCES.txt` with the checksums and names
what it could not fetch in `MISSING.txt`.

### Where the sources are listed

A part of `components.json` with `share_source` has `archives`, or `source_list` with the
name of a file in `source-lists/` when there are many. An entry is one of:

- `url` with `sha256`.
- `git` with the full `commit`, which is the checksum of everything in it. `submodules`
  are packed one by one, `paths` takes only a part of a large project.
- `svn` with `revision` and `sha256`, made from the checksum and name of every file.

Debian packages are not listed by hand. The image build writes their exact source
versions to `debian/index.json`, `collect.py layers` adds the versions that only lower
layers of the image still have, and `collect.py sources` packs each source package from
snapshot.debian.org into `source/debian/`. The `.dsc` file inside names the checksum of
every other file. A package of another maker needs an entry in `components.json` with
`debian_packages`, otherwise it is looked for at Debian and the kit is refused.

`source_incomplete` stops the kit. Use it with a `note` that says what is missing. Never
enter a checksum to make a changed file pass: find the old file.

## When you change a version

Change `components.json` too. `frigate/test/test_licenses.py` fails if the build
scripts and the list name different versions. For libraries inside Python packages
the image build compares `python_packages` with what is installed and writes a changed
version to the last section of `INDEX.txt`.

After a new go2rtc, `texts/go2rtc-modules.txt` has to be collected again: `go version -m`
names the modules inside the program file, and each module archive holds its license.
