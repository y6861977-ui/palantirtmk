"""Tests for the live motion switch across saves, restarts and profiles.

Everything here runs on a real Dispatcher, ProfileManager and runtime state
file. Only the transport is replaced: a stand-in worker applies the published
updates to its own copy of the config, the way the camera process does, so the
tests can compare what the API reports with what the camera process runs on.
"""

import copy
import os
import tempfile
from typing import Any
from unittest.mock import MagicMock, patch

import ruamel.yaml
from fastapi import Request

from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
from frigate.api.fastapi_app import create_fastapi_app
from frigate.comms.dispatcher import Dispatcher
from frigate.config import FrigateConfig
from frigate.config.camera.updater import CameraConfigUpdateTopic
from frigate.config.profile_manager import ProfileManager
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import (
    AuthTestClient,
    BaseTestHttp,
    open_test_action_log,
)

CAMERA = "front_door"


class FakeWorker:
    """Stand-in for the publisher and the camera process behind it."""

    def __init__(self) -> None:
        self.publisher = MagicMock()
        self.config: FrigateConfig | None = None

    def start(self, config: FrigateConfig) -> None:
        """Take a copy of the config, as a process does when it starts."""
        self.config = copy.deepcopy(config)

    def publish_update(self, topic: CameraConfigUpdateTopic, settings: Any) -> None:
        # updates sent before the process subscribed are lost
        if self.config is None:
            return

        setattr(
            self.config.cameras[topic.camera],
            topic.update_type.name,
            copy.deepcopy(settings),
        )


class FakeMqtt:
    """Records the retained switch states."""

    def __init__(self) -> None:
        self.config: FrigateConfig | None = None
        self.retained: dict[str, Any] = {}

    def attach_dispatcher(self, dispatcher: Dispatcher) -> None:
        pass

    def subscribe(self, receiver: Any) -> None:
        pass

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        if retain:
            self.retained[topic] = payload


class TestLiveMotionSwitch(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.config_path = os.path.join(tmp_dir.name, "config.yml")
        self.minimal_config["profiles"] = {"away": {"friendly_name": "Away"}}
        self.minimal_config["cameras"][CAMERA]["profiles"] = {
            "away": {"motion": {"threshold": 44}}
        }

        for target, value in (
            ("frigate.api.app.find_config_file", self.config_path),
            ("frigate.comms.runtime_state.find_config_file", self.config_path),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

        # the activity managers open sockets that are never closed
        for target in (
            "frigate.comms.dispatcher.CameraActivityManager",
            "frigate.comms.dispatcher.AudioActivityManager",
            "frigate.config.profile_manager.ProfileManager._persist_active_profile",
        ):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_config(self, *, detect: bool, motion: bool) -> None:
        camera = self.minimal_config["cameras"][CAMERA]
        camera["detect"]["enabled"] = detect
        camera["motion"] = {"enabled": motion}

        with open(self.config_path, "w") as f:
            ruamel.yaml.YAML().dump(self.minimal_config, f)

    def _start(self, *, profile: str | None = None) -> None:
        """Start Frigate on the current files, in the order FrigateApp does."""
        with open(self.config_path) as f:
            config = FrigateConfig.parse(f.read())

        self.worker = FakeWorker()
        self.mqtt = FakeMqtt()
        self.dispatcher = Dispatcher(config, self.worker, None, {}, [self.mqtt])
        self.profiles = ProfileManager(config, self.worker, self.dispatcher)

        # the broker gets the initial states when it connects, which can be
        # before the overrides are applied
        self.mqtt.publish(
            f"{CAMERA}/motion/state",
            "ON" if config.cameras[CAMERA].motion.enabled else "OFF",
            retain=True,
        )

        with patch.object(
            ProfileManager, "load_persisted_profile", return_value=profile
        ):
            self.profiles.restore_persisted_profile_to_config()
            self.dispatcher.reapply_runtime_state_to_config()
            self.worker.start(config)
            self.profiles.restore_persisted_profile()
            self.dispatcher.restore_runtime_state()

        self.app = create_fastapi_app(
            config,
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            self.worker,
            None,
            dispatcher=self.dispatcher,
            enforce_default_admin=False,
            action_log=open_test_action_log(self),
        )
        self.app.profile_manager = self.profiles

        async def current_user(request: Request) -> dict[str, str]:
            return {"username": "admin", "role": "admin"}

        async def allowed_cameras(request: Request) -> list[str]:
            return [CAMERA]

        self.app.dependency_overrides[get_current_user] = current_user
        self.app.dependency_overrides[get_allowed_cameras_for_filter] = allowed_cameras

    def _save(
        self,
        camera_config: dict[str, Any],
        topic: str | None = None,
        requires_restart: int = 0,
    ) -> int:
        body: dict[str, Any] = {
            "config_data": {"cameras": {CAMERA: camera_config}},
            "requires_restart": requires_restart,
        }

        if topic is not None:
            body["update_topic"] = f"config/cameras/{CAMERA}/{topic}"

        with AuthTestClient(self.app) as client:
            return client.put("/config/set", json=body).status_code

    def _switch(self, topic: str, payload: str) -> None:
        """Flip a live switch the way MQTT and the websocket do."""
        self.dispatcher._camera_settings_handlers[topic](CAMERA, payload)

    def _assert_state(self, *, detect: bool, motion: bool) -> None:
        """The API, the camera process and MQTT all report the same state."""
        with AuthTestClient(self.app) as client:
            api = client.get("/config").json()["cameras"][CAMERA]

        worker = self.worker.config.cameras[CAMERA]
        self.assertEqual(
            {
                "api": (api["detect"]["enabled"], api["motion"]["enabled"]),
                "worker": (worker.detect.enabled, worker.motion.enabled),
                "mqtt motion": self.mqtt.retained[f"{CAMERA}/motion/state"],
            },
            {
                "api": (detect, motion),
                "worker": (detect, motion),
                "mqtt motion": "ON" if motion else "OFF",
            },
        )

    def test_motion_off_survives_unrelated_save(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")
        self._assert_state(detect=False, motion=False)

        self.assertEqual(self._save({"snapshots": {"enabled": True}}), 200)
        self._assert_state(detect=False, motion=False)

        # another motion setting is unrelated to the switch as well
        self.assertEqual(self._save({"motion": {"threshold": 41}}, "motion"), 200)
        self._assert_state(detect=False, motion=False)
        self.assertEqual(self.worker.config.cameras[CAMERA].motion.threshold, 41)

    def test_motion_on_survives_unrelated_save(self) -> None:
        self._write_config(detect=False, motion=False)
        self._start()
        self._switch("motion", "ON")

        self.assertEqual(self._save({"snapshots": {"enabled": True}}), 200)

        self._assert_state(detect=False, motion=True)

    def test_motion_off_survives_restart(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")

        self._start()

        self._assert_state(detect=False, motion=False)

    def test_settings_can_tell_live_off_from_config_off(self) -> None:
        """The settings page marks the field by comparing these two values."""
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")
        self._start()

        with AuthTestClient(self.app) as client:
            motion = client.get("/config").json()["cameras"][CAMERA]["motion"]

        self.assertFalse(motion["enabled"])
        self.assertTrue(motion["enabled_in_config"])

    def test_both_switched_off_survive_restart(self) -> None:
        self._write_config(detect=True, motion=True)
        self._start()
        self._switch("detect", "OFF")
        self._switch("motion", "OFF")
        self._assert_state(detect=False, motion=False)

        self._start()

        self._assert_state(detect=False, motion=False)

    def test_saved_motion_value_wins(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")

        self.assertEqual(self._save({"motion": {"enabled": True}}, "motion"), 200)
        self._assert_state(detect=False, motion=True)

        self._start()
        self._assert_state(detect=False, motion=True)

    def test_saved_motion_value_wins_without_update_topic(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")

        self.assertEqual(self._save({"motion": {"enabled": True}}), 200)

        self._assert_state(detect=False, motion=True)

    def test_motion_off_refused_while_detect_is_on(self) -> None:
        self._write_config(detect=True, motion=True)
        self._start()

        with self.assertLogs("frigate.comms.dispatcher", "ERROR"):
            self._switch("motion", "OFF")

        self._assert_state(detect=True, motion=True)
        self.assertEqual(self.dispatcher._runtime_state.load(), {})

        self._start()
        self._assert_state(detect=True, motion=True)

    def test_detect_on_turns_motion_on_for_good(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")
        self._switch("detect", "ON")
        self._assert_state(detect=True, motion=True)

        self._save({"snapshots": {"enabled": True}})
        self._assert_state(detect=True, motion=True)

        self._start()
        self._assert_state(detect=True, motion=True)

        # the old "motion off" must not come back once detect is off again
        self._switch("detect", "OFF")
        self._save({"snapshots": {"enabled": False}})
        self._assert_state(detect=False, motion=True)
        self._start()
        self._assert_state(detect=False, motion=True)

    def test_detect_on_turns_motion_on_when_config_has_it_off(self) -> None:
        self._write_config(detect=False, motion=False)
        self._start()
        self._switch("detect", "ON")

        self._start()

        self._assert_state(detect=True, motion=True)

    def test_stored_detect_on_without_motion_entry(self) -> None:
        """A state file written before motion was stored has only detect."""
        self._write_config(detect=False, motion=False)
        self._start()
        self.dispatcher._runtime_state.set(CAMERA, "detect", True)

        self._start()

        self._assert_state(detect=True, motion=True)

    def test_detect_saved_on_brings_motion_back(self) -> None:
        self._write_config(detect=True, motion=True)
        self._start()
        self._switch("detect", "OFF")
        self._switch("motion", "OFF")

        self.assertEqual(self._save({"detect": {"enabled": True}}, "detect"), 200)
        self._assert_state(detect=True, motion=True)

        # and the dropped override stays gone
        self._switch("detect", "OFF")
        self._save({"snapshots": {"enabled": True}})
        self._assert_state(detect=False, motion=True)

    def test_detect_saved_on_for_the_next_restart(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self._switch("motion", "OFF")

        self.assertEqual(
            self._save({"detect": {"enabled": True}}, requires_restart=1), 200
        )
        self._assert_state(detect=False, motion=False)

        self._start()
        self._assert_state(detect=True, motion=True)

    def test_profile_switch_returns_to_the_config_value(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()

        for profile in ("away", None):
            with self.subTest(profile=profile):
                self._switch("motion", "OFF")
                self._assert_state(detect=False, motion=False)

                self.assertIsNone(self.profiles.activate_profile(profile))
                self._assert_state(detect=False, motion=True)

                self._start(profile=profile)
                self._assert_state(detect=False, motion=True)

    def test_motion_off_under_an_active_profile(self) -> None:
        self._write_config(detect=False, motion=True)
        self._start()
        self.profiles.activate_profile("away")
        self._switch("motion", "OFF")

        self._save({"snapshots": {"enabled": True}})
        self._assert_state(detect=False, motion=False)

        self._start(profile="away")
        self._assert_state(detect=False, motion=False)
        self.assertEqual(self.worker.config.cameras[CAMERA].motion.threshold, 44)
