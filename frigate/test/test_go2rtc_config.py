"""Tests for the generated go2rtc config: no third-party STUN by default."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOTFS = Path(__file__).parents[2] / "docker/main/rootfs"


class TestGo2RtcConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = Path(self.tmp.name) / "config.yml"
        # a path of this test alone: nothing to clean up, no shared file that
        # another run may hold, no sticky /dev/shm surprises in CI
        self.output_path = Path(self.tmp.name) / "go2rtc.yaml"

    def _run(self) -> dict:
        result = subprocess.run(
            [sys.executable, str(ROOTFS / "usr/local/go2rtc/create_config.py")],
            env={
                **os.environ,
                "CONFIG_FILE": str(self.config_path),
                "GO2RTC_CONFIG_FILE": str(self.output_path),
                "PYTHONPATH": str(ROOTFS.parents[2]),
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        with open(self.output_path) as f:
            return yaml.safe_load(f)

    def test_no_user_setting_means_no_candidate_and_no_third_party_stun(self):
        self.config_path.write_text("mqtt:\n  host: mqtt\n")

        config = self._run()

        webrtc = config["webrtc"]
        # an explicit empty list: the browser asks no third-party STUN server
        self.assertEqual(webrtc["ice_servers"], [])
        # no candidate at all: inside Docker the only local addresses are the
        # container's own, and those must not be offered as if they worked.
        # The stream relay adds the address the browser reached the page on
        # to every WebRTC answer.
        self.assertEqual(webrtc["candidates"], [])

    def test_no_container_address_is_generated(self):
        self.config_path.write_text("mqtt:\n  host: mqtt\n")

        config = self._run()

        for candidate in config["webrtc"]["candidates"]:
            self.assertNotIn("stun:", candidate)
            self.assertNotIn("127.0.0.1", candidate)

    def test_internal_candidate_env_is_advertised_first(self):
        self.config_path.write_text("mqtt:\n  host: mqtt\n")

        with patch.dict(
            os.environ, {"FRIGATE_GO2RTC_WEBRTC_CANDIDATE_INTERNAL": "10.0.0.5"}
        ):
            config = self._run()

        self.assertEqual(config["webrtc"]["candidates"][0], "10.0.0.5")

    def test_user_ice_servers_are_kept(self):
        self.config_path.write_text(
            "mqtt:\n  host: mqtt\n"
            "go2rtc:\n  webrtc:\n"
            "    ice_servers:\n"
            "      - urls: [stun:stun.own.example:3478]\n"
        )

        config = self._run()

        self.assertEqual(
            config["webrtc"]["ice_servers"],
            [{"urls": ["stun:stun.own.example:3478"]}],
        )


if __name__ == "__main__":
    unittest.main()
