"""Tests for the model licence policy (allow_restricted_models).

Models with a non-commercial or unclear licence must not run while the
product is sold unless the operator opts in expressly: validation refuses
new configs with a clear text, and an existing config starts with the
feature switched off and a notice instead of a crash.
"""

import unittest

from pydantic import ValidationError

from frigate.config import FrigateConfig
from frigate.config.config import (
    disable_restricted_models,
    restricted_models_in_raw_config,
)

BASE = {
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


class TestRestrictedModelValidation(unittest.TestCase):
    def test_default_config_has_no_restricted_models(self):
        FrigateConfig(**BASE)

    def test_jinav2_is_refused_without_the_flag(self):
        config = {
            **BASE,
            "semantic_search": {"enabled": True, "model": "jinav2"},
        }

        with self.assertRaises(ValidationError) as ctx:
            FrigateConfig(**config)

        message = str(ctx.exception)
        self.assertIn("allow_restricted_models", message)
        self.assertIn("jinav2", message)

    def test_jinav2_is_allowed_with_the_flag(self):
        config = {
            **BASE,
            "allow_restricted_models": True,
            "semantic_search": {"enabled": True, "model": "jinav2"},
        }

        FrigateConfig(**config)

    def test_face_large_is_refused_without_the_flag(self):
        config = {**BASE, "face_recognition": {"enabled": True, "model_size": "large"}}

        with self.assertRaises(ValidationError) as ctx:
            FrigateConfig(**config)

        self.assertIn("allow_restricted_models", str(ctx.exception))

    def test_face_small_lpr_and_bird_are_refused_without_the_flag(self):
        for extra in (
            {"face_recognition": {"enabled": True}},
            {"lpr": {"enabled": True}},
            {"classification": {"bird": {"enabled": True}}},
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(ValidationError):
                    FrigateConfig(**{**BASE, **extra})

    def test_restricted_features_pass_with_the_flag(self):
        FrigateConfig(
            **BASE,
            allow_restricted_models=True,
            face_recognition={"enabled": True},
            lpr={"enabled": True},
            classification={"bird": {"enabled": True}},
        )


class TestRawConfigPolicy(unittest.TestCase):
    def test_detects_each_restricted_feature(self):
        raw = {
            "semantic_search": {"enabled": True, "model": "jinav2"},
            "face_recognition": {"enabled": True},
            "classification": {"bird": {"enabled": True}},
            "lpr": {"enabled": True},
        }

        found = restricted_models_in_raw_config(raw)

        self.assertEqual(
            set(found),
            {"semantic_search", "face_recognition", "bird", "lpr"},
        )

    def test_ignores_disabled_and_allowed_features(self):
        raw = {
            "allow_restricted_models": True,
            "semantic_search": {"enabled": False, "model": "jinav2"},
            "face_recognition": {"enabled": False},
        }

        self.assertEqual(restricted_models_in_raw_config(raw), [])

    def test_disable_switches_features_off_and_names_them(self):
        raw = {
            "semantic_search": {"enabled": True, "model": "jinav2"},
            "lpr": {"enabled": True},
        }

        disabled = disable_restricted_models(raw)

        self.assertFalse(raw["semantic_search"]["enabled"])
        self.assertFalse(raw["lpr"]["enabled"])
        self.assertEqual(len(disabled), 2)
        self.assertTrue(all(isinstance(name, str) for name in disabled))


if __name__ == "__main__":
    unittest.main()
