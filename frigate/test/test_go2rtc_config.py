"""Tests for the generated go2rtc config: no third-party STUN by default."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOTFS = Path(__file__).parents[2] / "docker/main/rootfs"
GO2RTC_CONFIG = Path("/dev/shm/go2rtc.yaml")


class TestGo2RtcConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = Path(self.tmp.name) / "config.yml"
        GO2RTC_CONFIG.unlink(missing_ok=True)
        self.addCleanup(GO2RTC_CONFIG.unlink, True)

    def _run(self) -> dict:
        result = subprocess.run(
            [sys.executable, str(ROOTFS / "usr/local/go2rtc/create_config.py")],
            env={
                **os.environ,
                "CONFIG_FILE": str(self.config_path),
                "PYTHONPATH": str(ROOTFS.parents[2]),
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        with open(GO2RTC_CONFIG) as f:
            return yaml.safe_load(f)

    def test_no_user_setting_means_no_third_party_stun(self):
        self.config_path.write_text("mqtt:\n  host: mqtt\n")

        config = self._run()

        webrtc = config["webrtc"]
        # an explicit empty list switches off go2rtc's default Google STUN;
        # local viewing reaches the server through the candidates below
        self.assertEqual(webrtc["ice_servers"], [])
        self.assertIn("stun:8555", webrtc["candidates"])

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
