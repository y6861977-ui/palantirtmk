"""Tests for the license texts and the source that ship with the program."""

import hashlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).parents[2]
LICENSES = REPO / "licenses"


def load_collector():
    """Import licenses/collect.py, which is a script and not a package."""
    spec = importlib.util.spec_from_file_location("collect", LICENSES / "collect.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# the finished image has licenses/ but not the build scripts next to it
@unittest.skipUnless(
    (REPO / "docker/main/Dockerfile").is_file() and LICENSES.is_dir(),
    "needs the repository",
)
class TestLicenseFiles(unittest.TestCase):
    def setUp(self):
        self.components = json.loads((LICENSES / "components.json").read_text("utf-8"))

    def test_versions_match_the_build(self):
        for component in self.components:
            for pin in component.get("pinned", []):
                source = REPO / pin["file"]
                if not source.is_file():
                    continue
                with self.subTest(component=component["id"], text=pin["text"]):
                    self.assertIn(pin["text"], source.read_text("utf-8"))

    def test_every_text_exists(self):
        for component in self.components:
            self.assertTrue(component["texts"], component["id"])
            for text in component["texts"]:
                with self.subTest(component=component["id"], text=text):
                    self.assertTrue((LICENSES / "texts" / text).is_file())

    def test_copyleft_parts_name_their_source(self):
        for component in self.components:
            if re.search(r"GPL", component["license"]):
                with self.subTest(component=component["id"]):
                    self.assertTrue(component["share_source"])
                    self.assertTrue(
                        component.get("archives") or component.get("source_list")
                    )

    def test_every_source_is_pinned(self):
        """A source must be the same tomorrow: a checksum or a full commit id."""
        names = []
        for name, _, _, entry in load_collector().source_entries(LICENSES):
            with self.subTest(source=name):
                if "git" in entry:
                    self.assertRegex(entry["commit"], r"^[0-9a-f]{40}$")
                    self.assertTrue(entry["git"].startswith("https://"))
                else:
                    self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
            names.append(name)
        self.assertEqual(len(names), len(set(names)), "one file would replace another")

    def test_nothing_stops_the_kit(self):
        incomplete = [
            item["id"] for item in self.components if item.get("source_incomplete")
        ]
        self.assertEqual(incomplete, [])

    def test_every_installed_ffmpeg_is_listed(self):
        script = (REPO / "docker/main/install_deps.sh").read_text("utf-8")
        installed = set(re.findall(r"^\s+install_ffmpeg (\S+)", script, re.M))
        listed = {
            item["where"]
            for item in self.components
            if item["where"].startswith("/usr/lib/ffmpeg/")
        }
        self.assertEqual(
            listed, {f"/usr/lib/ffmpeg/{version}/bin" for version in installed}
        )

    def test_source_lists_hold_the_named_ffmpeg(self):
        for component in self.components:
            if "source_list" not in component:
                continue
            with self.subTest(component=component["id"]):
                entries = json.loads(
                    (LICENSES / "source-lists" / component["source_list"]).read_text(
                        "utf-8"
                    )
                )
                commits = {
                    entry["name"]: entry["commit"]
                    for entry in entries
                    if "commit" in entry
                }
                self.assertTrue(component["source"].endswith(commits["ffmpeg"]))
                for name in ("build-scripts", "x264", "x265", "openssl"):
                    self.assertIn(name, commits)

    def test_go_module_texts_are_for_the_shipped_go2rtc(self):
        version = next(
            item["version"] for item in self.components if item["id"] == "go2rtc"
        )
        text = (LICENSES / "texts/go2rtc-modules.txt").read_text("utf-8")
        self.assertIn(f"inside go2rtc {version}\n", text)

    def test_the_kit_variant_is_the_main_image(self):
        dockerfile = (REPO / "docker/main/Dockerfile").read_text("utf-8")
        variant = load_collector().KIT_VARIANT
        self.assertIn(f"ENV FRIGATE_IMAGE_VARIANT={variant}\n", dockerfile)

    def test_versions_inside_packages_are_checked(self):
        for component in self.components:
            if "in the Python packages" in component["where"]:
                with self.subTest(component=component["id"]):
                    self.assertTrue(component.get("python_packages"))

    def test_module_changes_come_only_from_the_shared_patch(self):
        script = (REPO / "docker/main/build_nginx.sh").read_text("utf-8")
        self.assertIn('< "${VOD_MODULE_PATCH}"', script)
        self.assertNotIn("sed -i 's/MAX_CLIPS", script)
        self.assertNotIn("<< 'EOF'", script)

        change = (LICENSES / "nginx-vod-module/palantirtmk.patch").read_bytes()
        self.assertNotIn(b"\r", change)
        # the AGPL asks for a notice at every change
        self.assertEqual(
            change.count(b"\n@@ "), change.count(b"Modified for palantirtmk")
        )

    def test_page_links_are_filled_by_the_build(self):
        page = (LICENSES / "web/index.html").read_text("utf-8")
        dockerfile = (REPO / "docker/main/Dockerfile").read_text("utf-8")
        links = set(re.findall(r'href="([^"]+)"', page))
        self.assertIn("source/nginx-source.tar.gz", links)
        for link in links:
            with self.subTest(link=link):
                # relative, so that it also works behind a path prefix
                self.assertFalse(link.startswith(("/", "http")))
                script = (REPO / "docker/main/build_nginx.sh").read_text("utf-8")
                self.assertIn(link.rsplit("/", 1)[-1], dockerfile + script)

    def test_every_image_collects_its_texts(self):
        for dockerfile in sorted(REPO.glob("docker/*/Dockerfile*")):
            text = dockerfile.read_text("utf-8")
            if "ENV FRIGATE_IMAGE_VARIANT=" in text:
                with self.subTest(dockerfile=str(dockerfile.relative_to(REPO))):
                    self.assertIn("licenses/collect.py installed", text)


@unittest.skipUnless((LICENSES / "collect.py").is_file(), "needs the repository")
class TestLicenseCollector(unittest.TestCase):
    def setUp(self):
        self.collector = load_collector()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name)
        self.root = self.app / "licenses"
        (self.root / "texts/python").mkdir(parents=True)
        (self.root / "texts/Apache-2.0.txt").write_text("apache", "utf-8")
        (self.root / "components.json").write_text("[]", "utf-8")
        self.set_variant("standard")

    def set_variant(self, variant):
        environment = patch.dict("os.environ", {"FRIGATE_IMAGE_VARIANT": variant})
        environment.start()
        self.addCleanup(environment.stop)

    def make_package(self, name, license_name, files):
        site = self.app / "site"
        info = site / f"{name}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n"
            f"License-Expression: {license_name}\n",
            "utf-8",
        )
        for file in files:
            path = site / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"text of {file}", "utf-8")
        (info / "RECORD").write_text("".join(f"{file},,\n" for file in files), "utf-8")
        return self.collector.importlib.metadata.Distribution.at(info)

    def collect(self, *packages):
        with patch.object(
            self.collector.importlib.metadata, "distributions", return_value=packages
        ):
            return {
                item["id"]: item for item in self.collector.collect_python(self.root)
            }

    def test_python_texts_are_copied(self):
        found = self.collect(
            self.make_package(
                "one",
                "MIT",
                [
                    "one-1.0.dist-info/licenses/LICENSE",
                    "one-1.0.dist-info/licenses/vendor/BSD.txt",
                    "one/license.py",
                    "one/data.txt",
                ],
            )
        )
        self.assertEqual(len(found["one-1.0"]["texts"]), 2)
        for text in found["one-1.0"]["texts"]:
            self.assertTrue((self.root / "python" / text).is_file())

    def test_packages_without_a_text_use_ours_or_are_reported(self):
        (self.root / "texts/python/two.txt").write_text("ours", "utf-8")
        found = self.collect(
            self.make_package("two", "MIT", []),
            self.make_package("three", "Apache-2.0", []),
            self.make_package("four", "MIT", []),
        )
        self.assertEqual(
            (self.root / "python" / found["two-1.0"]["texts"][0]).read_text("utf-8"),
            "ours",
        )
        self.assertTrue(found["three-1.0"]["texts"])
        self.assertEqual(found["four-1.0"]["texts"], [])
        self.assertIn(
            "no license text: four-1.0", self.collector.write_index(self.root)
        )

    def test_gpl_in_our_own_process_is_reported(self):
        self.collect(
            self.make_package("strong", "GPL-2.0-or-later", []),
            self.make_package("network", "AGPL-3.0-only", []),
            self.make_package("lesser", "LGPL-2.1-or-later", []),
        )
        report = self.collector.write_index(self.root)
        self.assertIn("own program: strong-1.0", report)
        self.assertIn("own program: network-1.0", report)
        self.assertNotIn("own program: lesser-1.0", report)

    def test_own_terms_and_missing_source_are_reported(self):
        (self.root / "npm").mkdir()
        (self.root / "npm/index.json").write_text(
            json.dumps(
                [
                    {
                        "id": "charts@1.0.0",
                        "license": "SEE LICENSE IN LICENSE.md",
                        "texts": ["charts@1.0.0/LICENSE.md"],
                    }
                ]
            ),
            "utf-8",
        )
        (self.root / "components.json").write_text(
            json.dumps(
                [
                    {
                        "name": "Video tool",
                        "version": "1",
                        "license": "GPL-3.0-or-later",
                        "source": "https://example.com",
                        "texts": ["GPL-3.0.txt"],
                        "source_incomplete": True,
                    }
                ]
            ),
            "utf-8",
        )
        report = self.collector.write_index(self.root)
        self.assertIn("read its text: charts@1.0.0", report)
        self.assertIn("not complete: Video tool", report)
        self.assertNotIn("nothing", report)

    def test_gpl_named_only_by_a_classifier(self):
        pattern = self.collector.STRONG_COPYLEFT
        self.assertTrue(
            pattern.search("GNU General Public License v2 or later (GPLv2+)")
        )
        self.assertTrue(pattern.search("GNU Affero General Public License v3"))
        self.assertFalse(
            pattern.search("GNU Lesser General Public License v3 (LGPLv3)")
        )

    def test_debian_packages_name_their_exact_source(self):
        listing = "libc6\t2.36-9\tglibc\t2.36-9\nbash\t5.2+b1\tbash\t5.2\n"
        with patch.object(
            self.collector.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=listing),
        ):
            packages = self.collector.collect_debian(self.root)
        self.assertEqual(
            [item["source"] for item in packages], ["bash 5.2", "glibc 2.36-9"]
        )

    def make_unnamed(self, name, text):
        package = self.make_package(name, "", [f"{name}-1.0.dist-info/LICENSE"])
        info = self.app / "site" / f"{name}-1.0.dist-info"
        (info / "LICENSE").write_text(text, "utf-8")
        (info / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n", "utf-8")
        return package

    def test_known_packages_get_the_name_their_text_shows(self):
        mit = "Permission is hereby granted, free\nof charge, to any person"
        found = self.collect(
            self.make_unnamed("peewee", mit),
            self.make_unnamed("setuptools", mit),
            self.make_unnamed(
                "namex", "Licensed under the Apache License, Version 2.0 (the"
            ),
        )
        self.assertEqual(
            {name: item["license"] for name, item in found.items()},
            {
                "peewee-1.0": "MIT",
                "setuptools-1.0": "MIT",
                "namex-1.0": "Apache-2.0",
            },
        )
        self.assertTrue(
            self.collector.write_index(self.root).rstrip().endswith("nothing")
        )

    def test_known_package_with_another_text_is_still_reported(self):
        found = self.collect(self.make_unnamed("peewee", "All rights reserved"))
        self.assertEqual(found["peewee-1.0"]["license"], "")
        self.assertIn(
            "read its text: peewee-1.0", self.collector.write_index(self.root)
        )

    def test_broken_packages_are_reported_and_do_not_stop_the_build(self):
        package = self.make_package("broken", "MIT", [])
        info = self.app / "site/broken-1.0.dist-info"
        (info / "METADATA").write_text("Version: 1.0\n", "utf-8")
        empty = self.app / "site/empty-1.0.dist-info"
        empty.mkdir()
        found = self.collect(
            package,
            self.collector.importlib.metadata.Distribution.at(empty),
            self.make_package("fine", "MIT", []),
        )
        self.assertIn("fine-1.0", found)
        self.assertEqual(len(found), 3)

        listing = "libc6\t2.36-9\tglibc\t2.36-9\nodd\t1.0\n"
        with patch.object(
            self.collector.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=listing),
        ):
            self.collector.collect_debian(self.root)

        report = self.collector.write_index(self.root)
        self.assertIn("broken-1.0.dist-info", report)
        self.assertIn("empty-1.0.dist-info", report)
        self.assertIn("odd", report)

    def test_changed_package_versions_are_reported(self):
        entry = {
            "name": "Library inside",
            "version": "1",
            "license": "MIT",
            "source": "https://example.com",
            "texts": ["MIT.txt"],
        }
        for version, reported in (("1.0", False), ("2.0", True)):
            with self.subTest(version=version):
                (self.root / "components.json").write_text(
                    json.dumps(
                        [{**entry, "python_packages": {f"wheel{version[0]}": version}}]
                    ),
                    "utf-8",
                )
                self.collect(self.make_package(f"wheel{version[0]}", "MIT", []))
                self.assertEqual(
                    "out of date: Library inside"
                    in self.collector.write_index(self.root),
                    reported,
                )

    def test_only_the_standard_image_gets_a_kit(self):
        for variant in ("tensorrt-jp6", "rocm", ""):
            with self.subTest(variant=variant):
                self.set_variant(variant)
                self.assertIn("not for sale", self.collector.write_index(self.root))
                with self.assertRaisesRegex(SystemExit, "No kit for the image"):
                    self.collector.export(self.root, io.BytesIO())

    def test_debian_packages_without_a_text_use_ours(self):
        (self.root / "components.json").write_text(
            json.dumps([{"texts": ["maker.txt"], "debian_packages": ["ptmk-maker"]}]),
            "utf-8",
        )
        listing = "ptmk-maker\t1\tptmk-maker\t1\nptmk-other\t1\tptmk-other\t1\n"
        with patch.object(
            self.collector.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=listing),
        ):
            packages = self.collector.collect_debian(self.root)
        self.assertEqual(
            [item["texts"] for item in packages], [["../texts/maker.txt"], []]
        )

    def test_export_refuses_an_incomplete_image(self):
        with self.assertRaises(SystemExit):
            self.collector.export(self.root, io.BytesIO())

    @unittest.skipUnless(
        Path("/usr/share/common-licenses").is_dir(), "needs a Debian system"
    )
    def test_export_holds_the_kit_folder(self):
        (self.app / "LICENSE").write_text("mit", "utf-8")
        source = self.app / "web/licenses/source"
        source.mkdir(parents=True)
        (source / "nginx-source.tar.gz").write_bytes(b"source")

        stream = io.BytesIO()
        self.collector.export(self.root, stream)
        stream.seek(0)
        with tarfile.open(fileobj=stream) as archive:
            names = archive.getnames()
        self.assertIn("licenses/LICENSE", names)
        self.assertIn("licenses/components.json", names)
        self.assertIn("licenses/source/nginx-source.tar.gz", names)
        self.assertIn("licenses/debian/common-licenses/GPL-3", names)

    def write_sources(self, *components):
        """Write a components.json whose parts all have to hand over source."""
        (self.root / "nginx-vod-module").mkdir(exist_ok=True)
        (self.root / "nginx-vod-module/palantirtmk.patch").write_text("p", "utf-8")
        (self.root / "components.json").write_text(
            json.dumps(
                [
                    {
                        "name": item["id"].title(),
                        "share_source": True,
                        "texts": [],
                        **item,
                    }
                    for item in components
                ]
            ),
            "utf-8",
        )
        return self.app / "source"

    def test_download_names_what_is_not_complete(self):
        archive = self.app / "part.tar.gz"
        archive.write_bytes(b"source")
        entry = {"url": archive.as_uri(), "sha256": self.collector.sha256(archive)}
        output = self.write_sources(
            {"id": "whole", "archives": [entry]},
            {"id": "partly", "source_incomplete": True, "note": "x264 is missing"},
            {"id": "free", "share_source": False, "archives": [entry]},
        )
        self.assertEqual(
            self.collector.download_sources(self.root, output),
            ["Partly: x264 is missing"],
        )
        self.assertEqual((output / "whole-part.tar.gz").read_bytes(), b"source")
        self.assertFalse((output / "free-part.tar.gz").exists())
        self.assertIn("x264", (output / "MISSING.txt").read_text("utf-8"))
        self.assertIn("whole-part.tar.gz", (output / "SOURCES.txt").read_text("utf-8"))

    def test_changed_and_lost_sources_are_missing(self):
        changed = self.app / "changed.tar.gz"
        changed.write_bytes(b"something else")
        output = self.write_sources(
            {
                "id": "part",
                "archives": [
                    {"url": changed.as_uri(), "sha256": "0" * 64},
                    {"url": (self.app / "gone.zip").as_uri(), "sha256": "0" * 64},
                ],
            }
        )
        with patch.object(self.collector.time, "sleep"):
            missing = self.collector.download_sources(self.root, output)
        self.assertEqual(len(missing), 2)
        self.assertIn("checksum", missing[0])
        self.assertIn("gone.zip", missing[1])
        self.assertEqual(
            sorted(path.name for path in output.iterdir()),
            ["MISSING.txt", "SOURCES.txt", "nginx-vod-module-palantirtmk.patch"],
        )

    def test_sources_are_used_again_only_when_they_are_right(self):
        origin = self.app / "origin"
        origin.mkdir()
        entries = []
        for name in ("one.zip", "two.zip"):
            (origin / name).write_bytes(name.encode())
            entries.append(
                {
                    "url": (origin / name).as_uri(),
                    "sha256": self.collector.sha256(origin / name),
                }
            )
        earlier = self.write_sources({"id": "part", "archives": entries})
        self.assertEqual(self.collector.download_sources(self.root, earlier), [])
        records = (earlier / "SOURCES.txt").read_text("utf-8")

        shutil.rmtree(origin)
        output = self.app / "kit"
        with patch.object(self.collector.time, "sleep"):
            # the same folder again, and a new folder filled from it
            self.assertEqual(self.collector.download_sources(self.root, earlier), [])
            self.assertEqual(
                self.collector.download_sources(self.root, output, earlier), []
            )
            self.assertEqual((output / "part-one.zip").read_bytes(), b"one.zip")
            for folder in (earlier, output):
                self.assertEqual((folder / "SOURCES.txt").read_text("utf-8"), records)

            (earlier / "part-two.zip").write_bytes(b"damaged")
            shutil.rmtree(output)
            missing = self.collector.download_sources(self.root, output, earlier)
        self.assertEqual(len(missing), 1)
        self.assertIn("two.zip", missing[0])
        self.assertFalse((output / "part-two.zip").exists())

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_a_commit_is_packed_whole(self):
        """Files that a project leaves out of its releases are handed over too."""
        project = self.app / "project"
        project.mkdir()
        (project / "main.c").write_text("int main;", "utf-8")
        (project / "test.c").write_text("int test;", "utf-8")
        (project / ".gitattributes").write_text("test.c export-ignore\n", "utf-8")

        def git(*command):
            return subprocess.run(
                ["git", "-C", str(project), *command],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "--quiet")
        git("add", ".")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "t")
        commit = git("rev-parse", "HEAD")
        entry = {"name": "lib", "git": project.as_uri(), "commit": commit}
        (self.root / "source-lists").mkdir()
        (self.root / "source-lists/big.json").write_text(
            json.dumps(
                [
                    {**entry, "submodules": {"sub/mod": {**entry}}},
                    {**entry, "name": "headers", "paths": ["main.c"]},
                    {**entry, "name": "wrong", "commit": "1" * 40},
                ]
            ),
            "utf-8",
        )
        output = self.write_sources({"id": "big", "source_list": "big.json"})
        with patch.object(self.collector.time, "sleep"):
            missing = self.collector.download_sources(self.root, output)

        self.assertEqual(len(missing), 1)
        self.assertIn("big/wrong-111111111111", missing[0])
        folder = output / "big"
        for name, files in (
            ("lib", {".gitattributes", "main.c", "test.c"}),
            ("lib-sub-mod", {".gitattributes", "main.c", "test.c"}),
            ("headers", {"main.c"}),
        ):
            with self.subTest(name=name):
                label = f"{name}-{commit[:12]}"
                with tarfile.open(folder / f"{label}.tar.gz") as archive:
                    found = {item.name for item in archive if item.isfile()}
                self.assertEqual(found, {f"{label}/{file}" for file in files})

        # without the project and without internet
        shutil.rmtree(project, ignore_errors=True)
        with (
            patch.object(self.collector.time, "sleep"),
            patch.object(
                self.collector, "fetch_commit", side_effect=OSError("offline")
            ),
        ):
            again = self.collector.download_sources(self.root, output)
            self.assertEqual(len(again), 1)
            self.assertIn("big/wrong", again[0])
            kit = self.app / "kit"
            self.assertEqual(
                len(self.collector.download_sources(self.root, kit, output)), 1
            )
            packed = folder / f"headers-{commit[:12]}.tar.gz"
            self.assertEqual(
                (kit / "big" / packed.name).read_bytes(), packed.read_bytes()
            )

            # the same commit, but other files of it: not the same source
            lists = self.root / "source-lists/big.json"
            lists.write_text(
                json.dumps([{**entry, "name": "headers", "paths": ["test.c"]}]), "utf-8"
            )
            self.assertEqual(
                len(self.collector.download_sources(self.root, kit, output)), 1
            )
            # changed after the download
            lists.write_text(json.dumps([entry]), "utf-8")
            with (folder / f"lib-{commit[:12]}.tar.gz").open("ab") as file:
                file.write(b"x")
            self.assertEqual(len(self.collector.download_sources(self.root, output)), 1)

    def test_a_subversion_revision_is_read_over_http(self):
        pages = {
            "": b'<li><a href="../">..</a></li><li><a href="src/">src/</a></li>'
            b'<li><a href="a%20b.txt">a b.txt</a></li>',
            "src/": b'<li><a href="../">..</a></li><li><a href="x.c">x.c</a></li>',
            "a%20b.txt": b"text",
            "src/x.c": b"code",
        }
        lines = "".join(
            f"{hashlib.sha256(content).hexdigest()}  {name}\n"
            for name, content in (("a b.txt", b"text"), ("src/x.c", b"code"))
        )
        entry = {
            "name": "lame",
            "svn": "https://svn.example/!svn/bc/7/",
            "revision": "7",
            "sha256": hashlib.sha256(lines.encode()).hexdigest(),
        }
        target = self.app / "lame-r7.tar.gz"
        with patch.object(
            self.collector,
            "open_url",
            lambda url, login: io.BytesIO(pages[url.removeprefix(entry["svn"])]),
        ):
            self.collector.fetch_revision(entry, target)
            with self.assertRaisesRegex(ValueError, "checksum"):
                self.collector.fetch_revision({**entry, "sha256": "0"}, target)
        with tarfile.open(target) as archive:
            self.assertEqual(archive.getnames(), ["lame-r7/a b.txt", "lame-r7/src/x.c"])
        record = (self.collector.sha256(target), entry["svn"])
        for changed, result in (({}, True), ({"sha256": "0"}, False)):
            self.assertIs(
                self.collector.is_right_source(
                    target, entry["svn"], {**entry, **changed}, record
                ),
                result,
            )
        target.write_bytes(target.read_bytes()[:-20])
        self.assertFalse(
            self.collector.is_right_source(target, entry["svn"], entry, record)
        )

    def debian_snapshot(self, files):
        """Stand in for snapshot.debian.org, which names files by their SHA-1."""
        by_id = {hashlib.sha1(content).hexdigest(): content for content in files}

        def open_url(url, login=""):
            if url.endswith("/mr/package/tool/1%3A1.0~rc1-1/srcfiles?fileinfo=1"):
                return io.BytesIO(
                    json.dumps(
                        {
                            "fileinfo": {
                                key: [{"name": files[content]}]
                                for key, content in by_id.items()
                            }
                        }
                    ).encode()
                )
            if url.rsplit("/", 1)[-1] in by_id:
                return io.BytesIO(by_id[url.rsplit("/", 1)[-1]])
            raise OSError("404")

        return patch.object(self.collector, "open_url", open_url)

    def test_debian_sources_are_fetched_by_exact_version(self):
        output = self.write_sources(
            {"id": "maker", "share_source": False, "debian_packages": ["maker-tool"]}
        )
        (self.root / "debian").mkdir(exist_ok=True)
        packages = [
            {"id": "tool 1:1.0~rc1-1+b2", "source": "tool 1:1.0~rc1-1"},
            {"id": "libtool1 1:1.0~rc1-1+b2", "source": "tool 1:1.0~rc1-1"},
            {"id": "maker-tool 7", "source": "maker-tool 7"},
        ]
        index = self.root / "debian/index.json"
        index.write_text(json.dumps(packages), "utf-8")
        code = b"code"
        description = (
            "-----BEGIN PGP SIGNED MESSAGE-----\n\nSource: tool\nBinary: tool\n"
            "Version: 1:1.0~rc1-1\nChecksums-Sha256:\n"
            f" {hashlib.sha256(code).hexdigest()} 4 tool_1.0.orig.tar.gz\n"
            "Files:\n 0 4 tool_1.0.orig.tar.gz\n"
        ).encode()
        files = {
            description: "tool_1.0~rc1-1.dsc",
            b"another": "tool_1.0.orig.tar.gz",
            code: "tool_1.0.orig.tar.gz",
        }
        with self.debian_snapshot(files):
            self.assertEqual(self.collector.download_sources(self.root, output), [])
        self.assertEqual(
            [path.name for path in (output / "debian").iterdir()],
            ["tool_1_1.0_rc1-1.tar"],
        )
        with tarfile.open(output / "debian/tool_1_1.0_rc1-1.tar") as archive:
            self.assertEqual(
                archive.getnames(), ["tool_1.0~rc1-1.dsc", "tool_1.0.orig.tar.gz"]
            )
            self.assertEqual(
                archive.extractfile("tool_1.0.orig.tar.gz").read(), b"code"
            )

        # without internet: the same files again, and a refusal for a new version
        with (
            patch.object(self.collector, "open_url", side_effect=OSError("offline")),
        ):
            self.assertEqual(self.collector.download_sources(self.root, output), [])
            index.write_text(
                json.dumps([{"id": "tool 2", "source": "tool 2"}]), "utf-8"
            )
            missing = self.collector.download_sources(self.root, output)
        self.assertEqual(len(missing), 1)
        self.assertIn("debian/tool_2.tar", missing[0])

    def test_debian_sources_must_be_the_named_ones(self):
        entry = {"debian": "tool 1:1.0~rc1-1"}
        good = (
            "Source: tool\nVersion: 1:1.0~rc1-1\nChecksums-Sha256:\n"
            f" {hashlib.sha256(b'code').hexdigest()} 4 tool.tar.gz\n"
        )
        other = good.replace("rc1", "rc2")
        for name, files in (
            ("changed file", {good: "tool.dsc", "other": "tool.tar.gz"}),
            ("file is not there", {good: "tool.dsc"}),
            ("another version", {other: "tool.dsc", "code": "tool.tar.gz"}),
            ("no checksums", {"Source: tool\nVersion: 1\n": "tool.dsc"}),
            ("no description", {"code": "tool.tar.gz"}),
        ):
            with self.subTest(name=name):
                encoded = {key.encode(): value for key, value in files.items()}
                with self.debian_snapshot(encoded), self.assertRaises(ValueError):
                    self.collector.fetch_debian(entry, self.app / "tool.tar")

    def test_packages_of_lower_layers_are_listed(self):
        """An upgrade leaves the files of the old version in the image."""

        def packed(files):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                for name, text in files.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(text)
                    archive.addfile(member, io.BytesIO(text.encode()))
            return stream.getvalue()

        def status(version, extra=""):
            return {
                "var/lib/dpkg/status": "Package: libc6\nStatus: install ok installed\n"
                f"Source: glibc\nVersion: {version}\n\n"
                "Package: gone\nStatus: deinstall ok config-files\nVersion: 1\n\n"
                f"{extra}"
            }

        removed = (
            "Package: helper\nStatus: install ok installed\n"
            "Source: tools (3.0-1)\nVersion: 3.0-1+b1\n"
        )
        layers = [
            packed(status("2.36", removed)),
            packed({"etc/x": ""}),
            packed(status("2.41")),
        ]
        image = self.app / "image.tar"
        with tarfile.open(image, "w") as archive:
            files = {f"{number}.tgz": layer for number, layer in enumerate(layers)}
            files["manifest.json"] = json.dumps([{"Layers": list(files)}]).encode()
            for name, content in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))

        self.write_sources({"id": "whole"})
        (self.root / "debian").mkdir(exist_ok=True)
        (self.root / "debian/index.json").write_text(
            json.dumps([{"id": "libc6 2.41", "source": "glibc 2.41"}]), "utf-8"
        )
        self.collector.collect_layers(self.root, image)
        self.assertEqual(
            [item[0] for item in self.collector.debian_entries(self.root)],
            [
                "debian/glibc_2.36.tar",
                "debian/glibc_2.41.tar",
                "debian/tools_3.0-1.tar",
            ],
        )

    def test_check_names_every_gap(self):
        self.write_sources({"id": "whole"})
        for kind in ("python", "npm", "debian"):
            (self.root / kind).mkdir(exist_ok=True)
            (self.root / kind / "index.json").write_text(
                json.dumps([{"id": f"{kind}-part", "license": "MIT", "texts": ["t"]}]),
                "utf-8",
            )
        self.assertEqual(self.collector.check(self.root), [])

        (self.root / "npm/index.json").write_text(
            json.dumps([{"id": "bare", "license": "MIT", "texts": []}]), "utf-8"
        )
        (self.root / "debian/index.json").unlink()
        self.write_sources(
            {"id": "partly", "source_incomplete": True, "texts": ["lost.txt"]}
        )
        self.set_variant("rocm")
        problems = "\n".join(self.collector.check(self.root))
        for words in (
            "'rocm'",
            "list of the debian packages",
            "no license text: bare",
            "no license text: Partly, lost.txt",
            "source is missing: Partly",
        ):
            with self.subTest(words=words):
                self.assertIn(words, problems)


if __name__ == "__main__":
    unittest.main()
