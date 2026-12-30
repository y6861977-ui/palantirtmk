"""Tests for the model licence policy (allow_restricted_models).

Models with a non-commercial or unclear licence must not run while the
product is sold unless the operator opts in expressly: a change that switches
one on is refused with a clear text, and an existing config starts with the
feature switched off and a notice instead of a crash.
"""

import copy
import os
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError
from ruamel.yaml import YAML

from frigate.config import FrigateConfig
from frigate.config.model_policy import (
    RESTRICTED_FEATURES,
    requested_restricted_features,
    restricted_change_refusal,
    without_restricted_features,
)
from frigate.notices.restricted_models import notice_kind, report_restricted_models
from frigate.notices.types import NOTICE_KINDS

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


ALL_ON = {
    "semantic_search": {"enabled": True, "model": "jinav2"},
    "face_recognition": {"enabled": True, "min_area": 900},
    "classification": {"bird": {"enabled": True}},
    "lpr": {"enabled": True, "known_plates": {"neighbor": ["AB1234"]}},
}


class TestRawConfigPolicy(unittest.TestCase):
    def test_detects_each_restricted_feature(self):
        self.assertEqual(
            requested_restricted_features(ALL_ON), list(RESTRICTED_FEATURES)
        )

    def test_reads_switches_the_way_the_config_does(self):
        for value in (False, "false", "no", "off", 0, None, "nonsense"):
            with self.subTest(value=value):
                raw = {"lpr": {"enabled": value}}
                self.assertEqual(requested_restricted_features(raw), [])

        for value in (True, "true", "yes", "on", 1):
            with self.subTest(value=value):
                raw = {"lpr": {"enabled": value}}
                self.assertEqual(requested_restricted_features(raw), ["lpr"])

    def test_reads_an_anchored_switch(self):
        raw = YAML().load("record: {enabled: &on true}\nlpr: {enabled: *on}\n")

        self.assertEqual(requested_restricted_features(raw), ["lpr"])

    def test_search_is_only_restricted_when_on_and_with_jinav2(self):
        for search in ({"model": "jinav2"}, {"enabled": True}, {"enabled": "yes"}):
            with self.subTest(search=search):
                self.assertEqual(
                    requested_restricted_features({"semantic_search": search}), []
                )

    def test_a_quoted_false_does_not_allow_the_models(self):
        for flag in (False, "false", "no", 0, "nonsense"):
            with self.subTest(flag=flag):
                raw = {**ALL_ON, "allow_restricted_models": flag}
                self.assertEqual(
                    without_restricted_features(raw)[1], list(RESTRICTED_FEATURES)
                )

    def test_the_flag_leaves_the_settings_alone(self):
        raw = {**ALL_ON, "allow_restricted_models": True}

        self.assertEqual(without_restricted_features(raw), (raw, []))

    def test_only_the_switch_changes_and_the_input_is_kept(self):
        raw = copy.deepcopy(ALL_ON)

        result, _ = without_restricted_features(raw)

        self.assertEqual(raw, ALL_ON)
        self.assertEqual(
            result["lpr"],
            {"enabled": False, "known_plates": {"neighbor": ["AB1234"]}},
        )
        self.assertEqual(
            result["face_recognition"], {"enabled": False, "min_area": 900}
        )

    def test_a_section_shared_by_a_yaml_alias_stays_on(self):
        shared = {"enabled": True}

        result, _ = without_restricted_features({"record": shared, "lpr": shared})

        self.assertTrue(result["record"]["enabled"])
        self.assertFalse(result["lpr"]["enabled"])


class TestExistingInstallation(unittest.TestCase):
    """A config from before the policy, as load() and the API parse it."""

    def config(self, **extra) -> dict:
        return {**copy.deepcopy(BASE), **copy.deepcopy(ALL_ON), **extra}

    def test_starts_with_every_restricted_feature_off(self):
        config = FrigateConfig.parse_object(self.config())

        self.assertEqual(config.restricted_models_disabled, list(RESTRICTED_FEATURES))
        self.assertFalse(config.semantic_search.enabled)
        self.assertFalse(config.face_recognition.enabled)
        self.assertFalse(config.classification.bird.enabled)
        self.assertFalse(config.lpr.enabled)
        self.assertFalse(config.cameras["front_door"].lpr.enabled)

    def test_camera_and_profile_switches_do_not_stop_the_start(self):
        raw = self.config(profiles={"night": {"friendly_name": "Night"}})
        raw["cameras"]["front_door"].update(
            face_recognition={"enabled": True},
            lpr={"enabled": True, "min_area": 500},
            profiles={"night": {"lpr": {"enabled": True}}},
        )

        camera = FrigateConfig.parse_object(raw).cameras["front_door"]

        self.assertFalse(camera.face_recognition.enabled)
        self.assertFalse(camera.lpr.enabled)
        self.assertEqual(camera.lpr.min_area, 500)
        self.assertFalse(camera.profiles["night"].lpr.enabled)

    def test_a_camera_switch_without_the_global_one_is_still_an_error(self):
        raw = copy.deepcopy(BASE)
        raw["cameras"]["front_door"]["lpr"] = {"enabled": True}

        with self.assertRaises(ValidationError) as ctx:
            FrigateConfig.parse_object(raw)

        self.assertIn("lpr is disabled at the global level", str(ctx.exception))

    def test_the_flag_restores_the_features(self):
        config = FrigateConfig.parse_object(self.config(allow_restricted_models=True))

        self.assertEqual(config.restricted_models_disabled, [])
        self.assertTrue(config.face_recognition.enabled)
        self.assertTrue(config.cameras["front_door"].lpr.enabled)

    def test_load_does_not_change_the_file(self):
        text = """version: 0.19-0
mqtt:
  enabled: false
face_recognition:
  enabled: true
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://10.0.0.1:554/video
          roles: [detect]
    detect: {height: 1080, width: 1920, fps: 5}
    face_recognition:
      enabled: true
"""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config.yml")
            with open(path, "w") as f:
                f.write(text)

            with (
                patch("frigate.config.config.find_config_file", return_value=path),
                patch("frigate.config.config.migrate_frigate_config"),
            ):
                config = FrigateConfig.load()

            with open(path) as f:
                self.assertEqual(f.read(), text)

        self.assertEqual(config.restricted_models_disabled, ["face_recognition"])


class TestChangeRefusal(unittest.TestCase):
    ON = {"lpr": {"enabled": True}}
    OFF = {"lpr": {"enabled": False}}

    def test_switching_a_feature_on_is_refused(self):
        refusal = restricted_change_refusal(self.OFF, self.ON)

        self.assertIn("allow_restricted_models", refusal)
        self.assertIn("license plate", refusal)

    def test_switching_on_together_with_the_flag_is_accepted(self):
        new = {**self.ON, "allow_restricted_models": True}

        self.assertIsNone(restricted_change_refusal(self.OFF, new))

    def test_other_settings_can_be_saved_while_the_feature_stays_listed(self):
        self.assertIsNone(
            restricted_change_refusal(self.ON, self.ON, {"lpr.min_area": 700})
        )

    def test_switching_on_again_what_the_policy_keeps_off_is_refused(self):
        for key in ("lpr.enabled", "cameras.front_door.lpr.enabled"):
            with self.subTest(key=key):
                self.assertIsNotNone(
                    restricted_change_refusal(self.ON, self.ON, {key: True})
                )

    def test_switching_a_camera_off_is_accepted(self):
        self.assertIsNone(
            restricted_change_refusal(
                self.ON, self.ON, {"cameras.front_door.lpr.enabled": False}
            )
        )

    def test_the_permission_can_always_be_withdrawn(self):
        old = {**self.ON, "allow_restricted_models": True}

        self.assertIsNone(
            restricted_change_refusal(old, self.ON, {"allow_restricted_models": False})
        )

    def test_a_damaged_file_can_be_repaired(self):
        self.assertIsNone(restricted_change_refusal(None, self.ON))


class TestNotices(unittest.TestCase):
    def test_every_feature_has_a_notice_kind(self):
        for feature in RESTRICTED_FEATURES:
            self.assertIn(notice_kind(feature), NOTICE_KINDS)

    def test_raises_what_is_off_and_resolves_the_rest(self):
        with (
            patch("frigate.notices.restricted_models.raise_notice") as raised,
            patch("frigate.notices.restricted_models.resolve_notice") as resolved,
        ):
            report_restricted_models(["lpr"])

        raised.assert_called_once_with("restricted_lpr_disabled")
        self.assertEqual(resolved.call_count, len(RESTRICTED_FEATURES) - 1)


if __name__ == "__main__":
    unittest.main()
