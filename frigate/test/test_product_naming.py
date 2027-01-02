"""Tests for the product name and for outbound checks being off by default."""

import unittest
from unittest.mock import patch

from frigate.api.app import is_healthy
from frigate.config import FrigateConfig
from frigate.const import PRODUCT_NAME
from frigate.stats.util import get_latest_version

MINIMAL_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
    },
}


class TestProductName(unittest.TestCase):
    def test_product_name_is_set(self):
        # the owner may still correct the spelling: it lives in one place
        self.assertEqual(PRODUCT_NAME, "Palantirmk")
        self.assertTrue(PRODUCT_NAME.strip())

    def test_health_endpoint_uses_product_name(self):
        self.assertIn(PRODUCT_NAME, is_healthy())
        self.assertNotIn("Frigate", is_healthy())


class TestOutboundChecksDefaultOff(unittest.TestCase):
    def test_version_check_is_off_by_default(self):
        config = FrigateConfig(**MINIMAL_CONFIG)

        self.assertFalse(config.telemetry.version_check)

    def test_latest_version_is_disabled_without_network(self):
        config = FrigateConfig(**MINIMAL_CONFIG)

        with patch(
            "frigate.stats.util.requests.get",
            side_effect=AssertionError("no network call when the check is off"),
        ):
            self.assertEqual(get_latest_version(config), "disabled")

    def test_analytics_is_off_by_default(self):
        config = FrigateConfig(**MINIMAL_CONFIG)

        self.assertFalse(config.telemetry.analytics)

    def test_analytics_has_no_address_by_default(self):
        config = FrigateConfig(**MINIMAL_CONFIG)

        self.assertEqual(config.telemetry.analytics_url, "")

    def test_version_check_can_be_enabled(self):
        config = FrigateConfig(
            **{**MINIMAL_CONFIG, "telemetry": {"version_check": True}}
        )

        self.assertTrue(config.telemetry.version_check)


if __name__ == "__main__":
    unittest.main()
