"""Tests for ffmpeg.path, which only accepts builds that come with the program."""

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from frigate.config import FrigateConfig
from frigate.util import config as config_util
from frigate.util.config import (
    _warn_ignored_ffmpeg_path,
    bundled_ffmpeg_version,
    resolve_ffmpeg_path,
    service_is_granular_root,
)

REPO = Path(__file__).parents[2]


# the finished image has no build scripts next to the program
@unittest.skipUnless(
    (REPO / "docker/main/Dockerfile").is_file(), "needs the repository"
)
class TestShippedVersions(unittest.TestCase):
    """The versions in the image, and files that name one that was removed."""

    def setUp(self) -> None:
        _warn_ignored_ffmpeg_path.cache_clear()
        dockerfile = (REPO / "docker/main/Dockerfile").read_text("utf-8")
        values = dict(
            re.findall(r'^ENV (\w+_FFMPEG_VERSIONS?)="(.*)"$', dockerfile, re.M)
        )
        self.default = values["DEFAULT_FFMPEG_VERSION"]
        self.included = (
            values["INCLUDED_FFMPEG_VERSIONS"]
            .replace("${DEFAULT_FFMPEG_VERSION}", self.default)
            .split(":")
        )
        for name, value in (
            ("DEFAULT_FFMPEG_VERSION", self.default),
            ("INCLUDED_FFMPEG_VERSIONS", self.included),
        ):
            patcher = patch.object(config_util, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_list_names_what_is_installed(self) -> None:
        script = (REPO / "docker/main/install_deps.sh").read_text("utf-8")
        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch):
                start = script.index(f"# ffmpeg -> {arch}")
                block = script[start : script.index("\nfi\n", start)]
                installed = re.findall(r"^\s+install_ffmpeg (\S+)", block, re.M)
                self.assertEqual(sorted(installed), sorted(self.included))

    def test_no_code_names_a_folder_that_is_not_in_the_image(self) -> None:
        named = {}
        for folder in ("frigate", "docker/main", "docker/ffmpeg"):
            for path in (REPO / folder).rglob("*"):
                if not path.is_file() or "test" in path.relative_to(REPO).parts:
                    continue
                text = path.read_bytes().decode("utf-8", "ignore")
                for version in re.findall(r"/usr/lib/ffmpeg/(\d+\.\d+)", text):
                    named[str(path)] = version
        # the folder of the export is fixed, so an empty result is a broken search
        self.assertIn(self.default, named.values())
        self.assertLessEqual(set(named.values()), set(self.included), named)

    def test_a_removed_version_starts_with_the_default(self) -> None:
        for path in ("7.0", "5.0", "/usr/lib/ffmpeg/7.0"):
            for place in ("ffmpeg", "cameras.gate.ffmpeg"):
                with self.subTest(path=path, place=place):
                    self.start(path, place)

    def start(self, path: str, place: str) -> None:
        gate = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/gate", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        config = {"mqtt": {"host": "mqtt"}, "cameras": {"gate": gate}}
        if place == "ffmpeg":
            config["ffmpeg"] = {"path": path}
        else:
            gate["ffmpeg"]["path"] = path

        with self.assertLogs("frigate", "WARNING") as logs:
            result = FrigateConfig.parse_object(config, install=True)

        self.assertFalse(result.safe_mode)
        self.assertTrue(result.cameras["gate"].enabled)
        self.assertEqual(
            result.cameras["gate"].ffmpeg.ffmpeg_path,
            f"/usr/lib/ffmpeg/{self.default}/bin/ffmpeg",
        )
        # the Health tab lists it, the log says what happened
        self.assertEqual(result.ignored_settings, [f"{place}.path"])
        version = path.rsplit("/", 1)[-1]
        self.assertIn(
            f"FFmpeg {version} was removed, the program uses {self.default} instead",
            "\n".join(logs.output),
        )


class TestBundledFfmpeg(unittest.TestCase):
    def setUp(self) -> None:
        # the warning is memoized so it fires once per path, not per camera
        _warn_ignored_ffmpeg_path.cache_clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.realpath(folder.name)
        self.bundled = os.path.join(self.root, "ffmpeg")
        for name in ("ffmpeg/8.0/bin", "ffmpeg/7.0/bin", "own/bin"):
            os.makedirs(os.path.join(self.root, name))
        for name, value in (
            ("_BUNDLED_FFMPEG_DIR", self.bundled),
            ("DEFAULT_FFMPEG_VERSION", "8.0"),
            ("INCLUDED_FFMPEG_VERSIONS", ["8.0", "7.0", ""]),
        ):
            patcher = patch.object(config_util, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def link(self, target: str, name: str = "link") -> str:
        path = os.path.join(self.root, name)
        os.symlink(target, path)
        return path

    def test_versions(self) -> None:
        for path, version in (
            ("default", "8.0"),
            ("8.0", "8.0"),
            ("7.0", "7.0"),
            (f"{self.bundled}/7.0", "7.0"),
            (f"{self.bundled}/7.0/", "7.0"),
            (f"{self.bundled}/8.0/../7.0", "7.0"),
        ):
            with self.subTest(path=path):
                self.assertEqual(bundled_ffmpeg_version(path), version)
                self.assertEqual(
                    resolve_ffmpeg_path(path, "ffprobe"),
                    f"{self.bundled}/{version}/bin/ffprobe",
                )

    def test_everything_else_gives_the_default(self) -> None:
        own = os.path.join(self.root, "own")
        for path in (
            own,
            f"{self.bundled}/7.0/../../own",
            f"../{self.root}/own",
            "7.0/../../own",
            self.link(own),
            self.bundled,
            "/",
            "/usr",
            "/config/custom-ffmpeg",
            "/opt/x y;id",
            "6.0",
            "",
        ):
            with self.subTest(path=path):
                self.assertIsNone(bundled_ffmpeg_version(path))
                self.assertEqual(
                    resolve_ffmpeg_path(path), f"{self.bundled}/8.0/bin/ffmpeg"
                )

    def test_a_link_cannot_be_turned_round_after_the_check(self) -> None:
        link = self.link(f"{self.bundled}/7.0")
        self.assertEqual(resolve_ffmpeg_path(link), f"{self.bundled}/7.0/bin/ffmpeg")

    def test_warns_once(self) -> None:
        with self.assertLogs("frigate.util.config", "WARNING") as logs:
            for _ in range(3):
                resolve_ffmpeg_path("/config/custom-ffmpeg")
        self.assertEqual(len(logs.output), 1)


class TestServiceIsGranularRoot(unittest.TestCase):
    """Root via FRIGATE_ROOT_SERVICES only, never via the escape hatch."""

    def _check(self, *, euid: int, env: dict, service: str = "frigate") -> bool:
        with (
            patch("os.geteuid", return_value=euid),
            patch.dict("os.environ", env, clear=True),
        ):
            return service_is_granular_root(service)

    def test_false_without_any_root_signal(self) -> None:
        self.assertFalse(self._check(euid=0, env={}))

    def test_escape_hatch_is_not_granular_root(self) -> None:
        # the escape hatch restores old behavior wholesale, sweep included
        self.assertFalse(self._check(euid=0, env={"FRIGATE_RUN_AS_ROOT": "true"}))
        self.assertFalse(
            self._check(
                euid=0,
                env={"FRIGATE_RUN_AS_ROOT": "true", "FRIGATE_ROOT_SERVICES": "frigate"},
            )
        )

    def test_membership_ignores_whitespace_and_other_entries(self) -> None:
        self.assertTrue(
            self._check(euid=0, env={"FRIGATE_ROOT_SERVICES": "go2rtc, frigate"})
        )
        self.assertFalse(
            self._check(euid=0, env={"FRIGATE_ROOT_SERVICES": "go2rtc,nginx"})
        )

    def test_matches_the_named_service(self) -> None:
        env = {"FRIGATE_ROOT_SERVICES": "go2rtc"}
        self.assertTrue(self._check(euid=0, env=env, service="go2rtc"))
        self.assertFalse(self._check(euid=0, env=env, service="frigate"))
        self.assertFalse(self._check(euid=1000, env=env, service="go2rtc"))

    def test_substring_of_a_service_name_does_not_match(self) -> None:
        self.assertFalse(self._check(euid=0, env={"FRIGATE_ROOT_SERVICES": "frigatee"}))


if __name__ == "__main__":
    unittest.main()
