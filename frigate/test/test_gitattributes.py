"""The root .gitattributes, checked through real Git checkouts.

Images are built from Windows checkouts too. A CRLF line end breaks the build
and the s6 services, and a conversion inside a picture damages the picture.
"""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEXT_FILES = (
    "docker/main/install_go2rtc.sh",
    "docker/main/rootfs/etc/s6-overlay/s6-rc.d/frigate/run",
    "docker/main/Dockerfile",
    "installer/offline/ptmk",
    "frigate/app.py",
    "labelmap.txt",
    "web/package.json",
)
# a CR LF pair, but also a NUL as every real JPEG has
PICTURE = b"\xff\xd8\xff\xe0\x00\x10JFIF\r\n\x00\r\nend"
# no NUL at all, so only the attribute protects it
PLAIN_PICTURE = b"P6 like bytes\r\nwithout a zero byte\r\n"


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestGitattributes(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origin = os.path.join(tmp.name, "origin")
        self.clone = os.path.join(tmp.name, "clone")
        os.makedirs(self.origin)

        self._git(self.origin, "init", "-q")
        shutil.copy(os.path.join(ROOT, ".gitattributes"), self.origin)
        for name in TEXT_FILES:
            self._write(name, b"first\nsecond\n")
        self._write("docker/rockchip/COCO/picture.jpg", PICTURE)
        self._write("docker/rockchip/COCO/plain.jpg", PLAIN_PICTURE)
        self._git(self.origin, "-c", "core.autocrlf=false", "add", "-A")
        self._git(self.origin, "commit", "-q", "-m", "files")

    def _write(self, name: str, content: bytes) -> None:
        path = os.path.join(self.origin, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)

    def _git(self, cwd: str, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def _read(self, name: str) -> bytes:
        with open(os.path.join(self.clone, name), "rb") as f:
            return f.read()

    def test_checkout_is_lf_and_pictures_stay_whole(self) -> None:
        # what Git for Windows does by default, and with autocrlf switched off
        for autocrlf in ("true", "false"):
            with self.subTest(autocrlf=autocrlf):
                shutil.rmtree(self.clone, ignore_errors=True)
                self._git(
                    self.origin,
                    "clone",
                    "-q",
                    "-c",
                    f"core.autocrlf={autocrlf}",
                    "-c",
                    "core.eol=crlf",
                    self.origin,
                    self.clone,
                )

                for name in TEXT_FILES:
                    self.assertEqual(self._read(name), b"first\nsecond\n", name)
                self.assertEqual(
                    self._read("docker/rockchip/COCO/picture.jpg"), PICTURE
                )
                self.assertEqual(
                    self._read("docker/rockchip/COCO/plain.jpg"), PLAIN_PICTURE
                )

                # a changed time stamp makes Git compare the content again
                for folder, _, files in os.walk(os.path.join(self.clone, "docker")):
                    for name in files:
                        os.utime(os.path.join(folder, name), (1, 1))
                self.assertEqual(self._git(self.clone, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
