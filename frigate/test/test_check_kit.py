"""Tests for installer/offline/check-kit.py, the last look at a finished kit."""

import contextlib
import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]
SCRIPT = REPO / "installer/offline/check-kit.py"


def packed(files):
    """Return a tar.gz with these files."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return stream.getvalue()


# the finished image has neither the installer nor the build scripts
@unittest.skipUnless(
    SCRIPT.is_file() and (REPO / "licenses/collect.py").is_file(),
    "needs the repository",
)
class TestCheckKit(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("check_kit", SCRIPT)
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.kit = Path(folder.name) / "ptmk-kit-1"
        self.write("licenses/LICENSE", "mit")
        self.write("licenses/INDEX.txt", "Parts\n\nTo check before a sale\n\nnothing\n")
        self.write("licenses/SOURCE-OFFER.txt", "Seller: somebody")
        self.write("licenses/texts/GPL-3.0.txt", "gpl")
        self.write(
            "licenses/components.json",
            json.dumps(
                [
                    {
                        "id": "tool",
                        "name": "Tool",
                        "texts": ["GPL-3.0.txt"],
                        "share_source": True,
                        "archives": [
                            {
                                "url": "https://example.org/tool.zip",
                                "sha256": hashlib.sha256(b"code").hexdigest(),
                            }
                        ],
                    }
                ]
            ),
        )
        self.packages("python", "numpy-2.0.0", "numpy-2.0.0/LICENSE.txt")
        self.packages("npm", "apexcharts@4.7.0", "apexcharts@4.7.0/LICENSE")
        self.write("licenses/python/numpy-2.0.0/LICENSE.txt", "bsd")
        self.write("licenses/npm/apexcharts@4.7.0/LICENSE", "mit")
        self.packages("debian", "bash 5.2", "/usr/share/doc/bash/copyright")
        self.write("licenses/debian/layers.json", "[]")
        description = (
            "Source: bash\nVersion: 5.2\nChecksums-Sha256:\n"
            f" {hashlib.sha256(b'bash').hexdigest()} 4 bash.tar.xz\n"
        )
        bash = packed({"bash.dsc": description.encode(), "bash.tar.xz": b"bash"})
        self.write("licenses/source/debian/bash_5.2.tar", bash)
        self.write(
            "licenses/source/SOURCES.txt",
            f"{hashlib.sha256(bash).hexdigest()}  debian/bash_5.2.tar  "
            "https://snapshot.debian.org/package/bash/5.2/\n",
        )
        self.write("licenses/debian/bash.txt", "gpl")
        self.write("licenses/source/tool-tool.zip", "code")
        self.write("licenses/source/nginx-source.tar.gz", "nginx")
        self.write("licenses/source/nginx-vod-module-palantirtmk.patch", "patch")
        self.write("licenses/source/MISSING.txt", "")
        self.image({"usr/lib/ffmpeg/8.0/bin/ffmpeg": b"x"})

    def write(self, name, content):
        path = self.kit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())

    def packages(self, kind, name, *texts):
        self.write(
            f"licenses/{kind}/index.json",
            json.dumps(
                [{"id": name, "license": "MIT", "texts": texts, "source": name}]
            ),
        )

    def image(self, *layers):
        files = {f"{number}.tgz": packed(layer) for number, layer in enumerate(layers)}
        manifest = json.dumps([{"Layers": list(files)}]).encode()
        self.write("image.tar", packed({"manifest.json": manifest, **files}))

    def sums(self):
        lines = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  "
            f"./{path.relative_to(self.kit).as_posix()}\n"
            for path in self.kit.rglob("*")
            if path.is_file() and path.name != "SHA256SUMS"
        ]
        self.write("SHA256SUMS", "".join(lines))

    def check(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.script.check_kit(self.kit)

    def assert_refused(self, *words):
        """One problem for each of the words, and no other."""
        self.sums()
        problems, _ = self.check()
        self.assertEqual(len(problems), len(words), problems)
        for word in words:
            self.assertIn(word, "\n".join(problems))

    def test_a_complete_kit(self):
        self.sums()
        self.assertEqual(self.check(), ([], []))

    def test_files_that_changed_after_the_build(self):
        self.sums()
        self.write("licenses/LICENSE", "other")
        self.write("extra.txt", "")
        (self.kit / "licenses/debian/bash.txt").unlink()
        problems = "\n".join(self.check()[0])
        for words in (
            "changed or damaged: licenses/LICENSE",
            "not listed: extra.txt",
            "lost: licenses/debian/bash.txt",
        ):
            self.assertIn(words, problems)

    def test_names_that_the_installer_refuses(self):
        script = (REPO / "installer/offline/install.sh").read_text("utf-8")
        self.assertIn(self.script.SAFE_NAME.pattern + "$'", script)
        self.write("licenses/npm/@radix-ui+react-slot@1.2.3/LICENSE", "mit")
        self.write("licenses/python/a b.txt", "mit")
        self.assert_refused("refuses this file name: licenses/python/a b.txt")

    def test_lost_texts(self):
        for name in (
            "texts/GPL-3.0.txt",
            "python/numpy-2.0.0/LICENSE.txt",
            "npm/apexcharts@4.7.0/LICENSE",
            "debian/bash.txt",
        ):
            (self.kit / "licenses" / name).unlink()
        self.assert_refused("Tool", "numpy-2.0.0", "apexcharts@4.7.0", "bash 5.2")

    def test_open_points_of_the_index(self):
        self.write(
            "licenses/INDEX.txt", "To check before a sale\n\nno license text: x\n"
        )
        self.assert_refused("INDEX.txt: no license text: x")

    def test_sources(self):
        self.write("licenses/source/tool-tool.zip", "other code")
        self.write("licenses/source/MISSING.txt", "x264")
        (self.kit / "licenses/source/nginx-source.tar.gz").unlink()
        self.assert_refused(
            "not the listed one: tool-tool.zip", "MISSING.txt", "nginx-source.tar.gz"
        )
        (self.kit / "licenses/source/tool-tool.zip").unlink()
        self.assert_refused(
            "source is missing: tool-tool.zip", "MISSING.txt", "nginx-source.tar.gz"
        )

    def test_debian_sources(self):
        (self.kit / "licenses/source/debian/bash_5.2.tar").unlink()
        (self.kit / "licenses/debian/layers.json").unlink()
        self.assert_refused("source is missing: debian/bash_5.2.tar", "layers.json")

    def test_packages_that_must_not_be_sold(self):
        text = "numpy-2.0.0/LICENSE.txt"
        for name in ("Unidecode-1.4.0", "av-18.1.1"):
            with self.subTest(name=name):
                self.packages("python", name, text)
                self.assert_refused(f"not for sale: python package {name}")
        self.packages("python", "avro-1.0", text)
        text = "apexcharts@4.7.0/LICENSE"
        for name in ("apexcharts@8.10.1", "react-apexcharts@2.2.1"):
            with self.subTest(name=name):
                self.packages("npm", name, text)
                self.assert_refused(f"not for sale: npm package {name}")

    def test_files_that_must_not_be_sold(self):
        """Also in a layer whose files a later layer deletes."""
        self.image(
            {
                "usr/lib/ffmpeg/7.0/bin/ffmpeg": b"x",
                "usr/lib/ffmpeg/7.0/bin/ffprobe": b"x",
                "usr/lib/python3/Unidecode-1.4.0.dist-info/METADATA": b"x",
                "models/arcface.onnx": b"x",
                "opt/frigate/web/assets/main.js": b'd:"M130 446.5C131.6 459.3 145"',
                "opt/frigate/web/images/marker.png": b"ours",
            },
            {"usr/lib/ffmpeg/.wh.7.0": b""},
        )
        self.assert_refused(
            "/usr/lib/ffmpeg/7.0/,",
            "Unidecode-1.4.0",
            "arcface.onnx",
            "assets/main.js, the logo",
        )

    def test_questions_do_not_refuse(self):
        self.write("licenses/SOURCE-OFFER.txt", "Seller: [name]")
        self.packages(
            "debian",
            "i965-va-driver-shaders 2.4.1-1",
            "/usr/share/doc/bash/copyright",
        )
        index = self.kit / "licenses/debian/index.json"
        index.write_bytes(index.read_bytes().replace(b'"source": "i965', b'"x": "i965'))
        self.sums()
        problems, questions = self.check()
        self.assertEqual(problems, [])
        self.assertEqual(len(questions), 2)


if __name__ == "__main__":
    unittest.main()
