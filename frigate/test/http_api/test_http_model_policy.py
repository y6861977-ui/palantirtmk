"""Tests for the model licence policy on the routes that write the config."""

import os
import tempfile
from unittest.mock import patch

import ruamel.yaml

from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

CAMERA = """mqtt:
  enabled: false
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://10.0.0.1:554/video
          roles: [detect]
    detect: {height: 1080, width: 1920, fps: 5}
"""
FACES_ON = CAMERA + "face_recognition:\n  enabled: true\n"
ALLOWED = "allow_restricted_models: true\n"


class TestModelPolicyRoutes(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.client = AuthTestClient(self.create_app())
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "config.yml")
        find = patch("frigate.api.app.find_config_file", return_value=self.path)
        find.start()
        self.addCleanup(find.stop)

    def write(self, text: str) -> None:
        with open(self.path, "w") as f:
            f.write(text)

    def read(self) -> str:
        with open(self.path) as f:
            return f.read()

    def set(self, data: dict, **kwargs):
        return self.client.put(
            "/config/set", json={"config_data": data, "requires_restart": 1}, **kwargs
        )

    def save(self, text: str, **kwargs):
        return self.client.post(
            "/config/save?save_option=saveonly", content=text, **kwargs
        )

    def assert_refused(self, response, saved: str) -> None:
        self.assertEqual(response.status_code, 400)
        self.assertIn("allow_restricted_models", response.json()["message"])
        self.assertEqual(self.read(), saved)

    def test_set_refuses_to_switch_a_feature_on(self):
        self.write(CAMERA)

        for data in (
            {"face_recognition": {"enabled": True}},
            {"lpr": {"enabled": True}},
            {"classification": {"bird": {"enabled": True}}},
            {"semantic_search": {"enabled": True, "model": "jinav2"}},
        ):
            with self.subTest(data=data):
                self.assert_refused(self.set(data), CAMERA)

    def test_a_camera_and_a_profile_are_refused_with_the_licence_reason(self):
        profiles = "profiles:\n  night:\n    friendly_name: Night\n"
        self.write(CAMERA + profiles)

        for feature in ("lpr", "face_recognition"):
            on = {feature: {"enabled": True}}
            for camera in (on, {"profiles": {"night": on}}):
                with self.subTest(camera=camera):
                    response = self.set({"cameras": {"front_door": camera}})
                    self.assert_refused(response, CAMERA + profiles)
                    self.assertEqual(response.json()["restricted_features"], [feature])

    def test_the_editor_refuses_a_profile_and_a_camera(self):
        self.write(CAMERA)

        for extra in (
            "    lpr: {enabled: true}\n",
            "    profiles: {night: {lpr: {enabled: true}}}\n"
            "profiles: {night: {friendly_name: Night}}\n",
        ):
            with self.subTest(extra=extra):
                self.assert_refused(self.save(CAMERA + extra), CAMERA)

    def test_a_change_that_is_not_saved_is_refused_too(self):
        config = self.client.app.frigate_config
        name = next(iter(config.cameras))
        data = {"cameras": {name: {"lpr": {"enabled": True}}}}

        def send():
            return self.client.put(
                "/config/set", json={"config_data": data, "skip_save": True}
            )

        response = send()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["restricted_features"], ["lpr"])
        self.assertFalse(config.cameras[name].lpr.enabled)

        config.allow_restricted_models = True
        self.assertEqual(send().status_code, 200)
        self.assertTrue(config.cameras[name].lpr.enabled)

    def test_the_editor_refuses_to_switch_a_feature_on(self):
        self.write(CAMERA)

        self.assert_refused(self.save(FACES_ON), CAMERA)

    def test_an_existing_installation_can_save_other_settings(self):
        self.write(FACES_ON)

        response = self.set({"record": {"enabled": True}})

        self.assertEqual(response.status_code, 200, response.text)
        saved = ruamel.yaml.YAML(typ="safe").load(self.read())
        self.assertTrue(saved["record"]["enabled"])
        self.assertTrue(saved["face_recognition"]["enabled"])

    def test_an_existing_installation_can_use_the_editor(self):
        self.write(FACES_ON)
        text = FACES_ON + "record:\n  enabled: true\n"

        self.assertEqual(self.save(text).status_code, 200)
        self.assertEqual(self.read(), text)

    def test_switching_on_what_the_policy_keeps_off_is_refused(self):
        self.write(FACES_ON)

        self.assert_refused(self.set({"face_recognition": {"enabled": True}}), FACES_ON)

    def test_the_flag_allows_the_feature(self):
        self.write(CAMERA)

        response = self.set(
            {"allow_restricted_models": True, "face_recognition": {"enabled": True}}
        )

        self.assertEqual(response.status_code, 200, response.text)

    def test_the_permission_can_be_withdrawn(self):
        self.write(FACES_ON + ALLOWED)

        response = self.set({"allow_restricted_models": False})

        self.assertEqual(response.status_code, 200, response.text)

    def test_only_an_admin_changes_the_flag(self):
        self.write(CAMERA)

        for role in ("viewer", "seller"):
            headers = {"remote-user": "someone", "remote-role": role}
            with self.subTest(role=role):
                response = self.set({"allow_restricted_models": True}, headers=headers)
                self.assertEqual(response.status_code, 403)
                response = self.save(CAMERA + ALLOWED, headers=headers)
                self.assertEqual(response.status_code, 403)

        self.assertEqual(self.read(), CAMERA)
