"""Tests for the license texts and the source that ship with the program."""

import importlib.util
import io
import json
import re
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
                        component.get("archives") or component.get("source_incomplete")
                    )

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

    def test_download_names_what_is_not_complete(self):
        archive = self.app / "part.tar.gz"
        archive.write_bytes(b"source")
        (self.root / "nginx-vod-module").mkdir()
        (self.root / "nginx-vod-module/palantirtmk.patch").write_text("p", "utf-8")
        (self.root / "components.json").write_text(
            json.dumps(
                [
                    {
                        "id": "whole",
                        "name": "Whole",
                        "share_source": True,
                        "archives": [archive.as_uri()],
                    },
                    {
                        "id": "partly",
                        "name": "Partly",
                        "share_source": True,
                        "source_incomplete": True,
                        "note": "x264 is missing",
                    },
                    {"id": "free", "name": "Free", "share_source": False},
                ]
            ),
            "utf-8",
        )
        output = self.app / "source"
        self.assertEqual(
            self.collector.download_sources(self.root, output),
            ["Partly: x264 is missing"],
        )
        self.assertEqual((output / "whole-part.tar.gz").read_bytes(), b"source")
        self.assertIn("x264", (output / "MISSING.txt").read_text("utf-8"))
        self.assertIn("whole-part.tar.gz", (output / "SOURCES.txt").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
