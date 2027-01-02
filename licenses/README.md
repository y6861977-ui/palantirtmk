# Licenses of the parts we ship

What a customer has to receive together with the program, and how it gets there.
What the seller does is described in Russian in `docs/product/license-kit.md`.

| File | Content |
| --- | --- |
| `components.json` | Programs that are not Python, npm or Debian packages: version, license, source |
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

```sh
docker run --rm --network none --entrypoint python3 IMAGE \
    /opt/frigate/licenses/collect.py export | tar -x -C KIT
python3 licenses/collect.py sources KIT/licenses/source
```

Only the `standard` image gets a kit. The other variants contain parts that
`components.json` does not list, for example the FFmpeg with GPL code that the Jetson
image builds for itself, so `export` refuses them.

The first command fills `KIT/licenses` and needs no network. The second downloads
the source archives of the other GPL and LGPL parts, writes their checksums to
`SOURCES.txt` and names in `MISSING.txt` what has to be added by hand.

## When you change a version

Change `components.json` too. `frigate/test/test_licenses.py` fails if the build
scripts and the list name different versions. For libraries inside Python packages
the image build compares `python_packages` with what is installed and writes a changed
version to the last section of `INDEX.txt`.
