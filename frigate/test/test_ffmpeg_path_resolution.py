"""Tests for ffmpeg.path, which only accepts builds that come with the program."""

import os
import tempfile
import unittest
from unittest.mock import patch

from frigate.util import config as config_util
from frigate.util.config import (
    _warn_ignored_ffmpeg_path,
    bundled_ffmpeg_version,
    resolve_ffmpeg_path,
    service_is_granular_root,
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
