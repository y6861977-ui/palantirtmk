"""Tests for the owner role, the installation property, and permissions."""

import unittest

from pydantic import ValidationError

from frigate.config import FrigateConfig
from frigate.permissions import (
    _OWNER_PERMISSIONS,
    PERMISSION_ACTION_LOG_READ,
    PERMISSION_CAMERAS_MANAGE,
    PERMISSION_SETTINGS_MANAGE,
    PERMISSION_USERS_MANAGE,
    has_permission,
    may_read_action_log,
    owner_camera_source_violation,
    owner_camera_value_violation,
    owner_config_change_violation,
    owner_config_set_violation,
)

MINIMAL_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {
                "height": 1080,
                "width": 1920,
                "fps": 5,
            },
        }
    },
}


class TestOwnerRoleConfig(unittest.TestCase):
    def test_owner_role_is_added_by_default(self):
        config = FrigateConfig(**MINIMAL_CONFIG)

        self.assertIn("site_owner", config.auth.roles)
        self.assertEqual(config.auth.roles["site_owner"], [])
        self.assertEqual(config.auth.roles["admin"], [])
        self.assertEqual(config.auth.roles["viewer"], [])

    def test_custom_roles_are_preserved(self):
        config = FrigateConfig(
            **{
                **MINIMAL_CONFIG,
                "auth": {"roles": {"guard": ["front_door"]}},
            }
        )

        self.assertEqual(config.auth.roles["guard"], ["front_door"])
        self.assertIn("site_owner", config.auth.roles)

    def test_custom_owner_role_stays_ordinary(self):
        # an existing custom role named "owner" is untouched: no migration,
        # no rename; see frigate/test/http_api/test_http_site_owner.py
        config = FrigateConfig(
            **{
                **MINIMAL_CONFIG,
                "auth": {"roles": {"owner": ["front_door"]}},
            }
        )

        self.assertEqual(config.auth.roles["owner"], ["front_door"])
        self.assertEqual(config.auth.roles["site_owner"], [])

    def test_site_owner_is_reserved_regardless_of_case(self):
        for spelling in ("site_owner", "Site_Owner", "SITE_OWNER"):
            with self.subTest(spelling=spelling):
                with self.assertRaises(ValidationError):
                    FrigateConfig(
                        **{
                            **MINIMAL_CONFIG,
                            "auth": {"roles": {spelling: ["front_door"]}},
                        }
                    )

    def test_builtin_roles_cannot_be_limited(self):
        for reserved in ("admin", "viewer"):
            with self.assertRaises(ValidationError):
                FrigateConfig(
                    **{
                        **MINIMAL_CONFIG,
                        "auth": {"roles": {reserved: ["front_door"]}},
                    }
                )


class TestInstallationProperty(unittest.TestCase):
    def test_ordinary_pc_defaults_to_false(self):
        config = FrigateConfig(**MINIMAL_CONFIG)

        self.assertFalse(config.installation.ordinary_pc)

    def test_ordinary_pc_is_set_explicitly(self):
        config = FrigateConfig(
            **{**MINIMAL_CONFIG, "installation": {"ordinary_pc": True}}
        )

        self.assertTrue(config.installation.ordinary_pc)


class TestActionLogPermission(unittest.TestCase):
    def test_admin_may_read_action_log(self):
        self.assertTrue(may_read_action_log("admin"))

    def test_owner_may_read_action_log(self):
        self.assertTrue(may_read_action_log("site_owner"))

    def test_viewer_may_not_read_action_log(self):
        self.assertFalse(may_read_action_log("viewer"))

    def test_custom_role_may_not_read_action_log(self):
        self.assertFalse(may_read_action_log("guard"))

    def test_unknown_role_may_not_read_action_log(self):
        self.assertFalse(may_read_action_log("does_not_exist"))
        self.assertFalse(may_read_action_log("owner"))

    def test_admin_inherits_every_owner_permission(self):
        for permission in _OWNER_PERMISSIONS:
            self.assertTrue(has_permission("admin", permission))

    def test_owner_holds_action_log_permission(self):
        self.assertTrue(has_permission("site_owner", PERMISSION_ACTION_LOG_READ))
        self.assertTrue(has_permission("admin", PERMISSION_ACTION_LOG_READ))
        self.assertFalse(has_permission("viewer", PERMISSION_ACTION_LOG_READ))
        self.assertFalse(has_permission("owner", PERMISSION_ACTION_LOG_READ))

    def test_unknown_permission_is_denied(self):
        self.assertFalse(has_permission("admin", "no_such_permission"))
        self.assertFalse(has_permission("site_owner", "video:delete"))
        self.assertFalse(has_permission("viewer", "video:delete"))


class TestManagePermissions(unittest.TestCase):
    def test_owner_has_manage_permissions(self):
        for permission in (
            PERMISSION_CAMERAS_MANAGE,
            PERMISSION_SETTINGS_MANAGE,
            PERMISSION_USERS_MANAGE,
        ):
            self.assertTrue(has_permission("site_owner", permission))

    def test_admin_inherits_manage_permissions(self):
        for permission in _OWNER_PERMISSIONS:
            self.assertTrue(has_permission("admin", permission))

    def test_viewer_and_custom_have_no_manage_permissions(self):
        for role in ("viewer", "guard", "does_not_exist"):
            for permission in (
                PERMISSION_CAMERAS_MANAGE,
                PERMISSION_SETTINGS_MANAGE,
                PERMISSION_USERS_MANAGE,
            ):
                self.assertFalse(has_permission(role, permission))

    def test_video_delete_is_admin_only(self):
        self.assertFalse(has_permission("site_owner", "video:delete"))
        self.assertFalse(has_permission("viewer", "video:delete"))
        self.assertFalse(has_permission("viewer", "video:delete"))


class TestOwnerConfigGuards(unittest.TestCase):
    def _raw(self, camera_overrides=None, **top_level):
        camera = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
            "record": {"enabled": True, "continuous": {"days": 3}},
            "enabled": True,
        }
        if camera_overrides:
            camera.update(camera_overrides)
        return {
            "mqtt": {"host": "mqtt"},
            "cameras": {"front_door": camera},
            **top_level,
        }

    def test_benign_change_is_allowed(self):
        current = self._raw()
        new = self._raw({"detect": {"height": 720, "width": 1280, "fps": 5}})
        self.assertIsNone(owner_config_change_violation(current, new))

    def test_identical_config_is_allowed(self):
        current = self._raw()
        self.assertIsNone(owner_config_change_violation(current, self._raw()))

    def test_ui_change_is_allowed(self):
        current = self._raw()
        new = self._raw()
        new["ui"] = {"timezone": "UTC"}
        self.assertIsNone(owner_config_change_violation(current, new))

    def test_retention_change_is_refused(self):
        current = self._raw()
        new = self._raw({"record": {"enabled": True, "continuous": {"days": 1}}})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_snapshot_retention_change_is_refused(self):
        current = self._raw({"snapshots": {"enabled": True, "retain": {"days": 7}}})
        new = self._raw({"snapshots": {"enabled": True, "retain": {"days": 1}}})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_recording_disable_is_refused(self):
        current = self._raw()
        new = self._raw({"record": {"enabled": False, "continuous": {"days": 3}}})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_camera_disable_is_refused(self):
        current = self._raw()
        new = self._raw({"enabled": False})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_camera_removal_is_refused(self):
        current = self._raw()
        new = self._raw()
        del new["cameras"]["front_door"]
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_new_camera_is_allowed(self):
        current = self._raw()
        new = self._raw()
        new["cameras"]["garage"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        self.assertIsNone(owner_config_change_violation(current, new))

    def test_new_camera_with_recording_config_is_refused(self):
        current = self._raw()
        new = self._raw()
        new["cameras"]["garage"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
            "record": {"enabled": True},
        }
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_new_disabled_camera_is_refused(self):
        current = self._raw()
        new = self._raw()
        new["cameras"]["garage"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
            "enabled": False,
        }
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_auth_changes_are_refused(self):
        for auth_key in (
            {"enabled": False},
            {"reset_admin_password": True},
            {"roles": {"guard": ["front_door"]}},
        ):
            with self.subTest(auth_key=auth_key):
                current = self._raw()
                new = self._raw()
                new["auth"] = auth_key
                self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_proxy_changes_are_refused(self):
        current = self._raw()
        new = self._raw()
        new["proxy"] = {
            "header_map": {"role": "x-admin-role"},
            "default_role": "admin",
        }
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_storage_and_environment_changes_are_refused(self):
        for section in (
            {"database": {"path": "/elsewhere.db"}},
            {"environment_vars": {"FOO": "bar"}},
            {"go2rtc": {"streams": {"cam": "exec:evil"}}},
            {"ffmpeg": {"ffmpeg_path": "/bin/evil"}},
            {"mqtt": {"host": "evil"}},
        ):
            with self.subTest(section=section):
                current = self._raw()
                new = self._raw()
                new.update(section)
                self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_unknown_new_section_is_refused(self):
        current = self._raw()
        new = self._raw()
        new["future_feature"] = {"enabled": True}
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_camera_ffmpeg_path_change_is_refused(self):
        current = self._raw()
        new = self._raw()
        new["cameras"]["front_door"]["ffmpeg"]["path"] = "/bin/evil"
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_enrichment_changes_are_refused(self):
        for section in (
            {"genai": {"test": {"provider": "openai"}}},
            {"semantic_search": {"enabled": True}},
            {"face_recognition": {"enabled": True}},
            {"lpr": {"enabled": True}},
        ):
            with self.subTest(section=section):
                current = self._raw()
                new = self._raw()
                new.update(section)
                self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_notifications_email_change_is_refused(self):
        current = self._raw()
        new = self._raw()
        new["notifications"] = {"enabled": True}
        self.assertIsNone(owner_config_change_violation(current, new))
        new["notifications"]["email"] = "admin@example.com"
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_retention_set_path_is_refused(self):
        self.assertIsNotNone(
            owner_config_set_violation("cameras.front_door.record.continuous.days", 1)
        )
        self.assertIsNotNone(
            owner_config_set_violation("cameras.front_door.snapshots.retain.days", 1)
        )
        self.assertIsNotNone(owner_config_set_violation("record.continuous.days", 1))

    def test_recording_and_camera_switches_are_refused(self):
        self.assertIsNotNone(owner_config_set_violation("record.enabled", False))

        current = self._raw()
        disabled_camera = self._raw({"enabled": False})
        self.assertIsNotNone(owner_config_change_violation(current, disabled_camera))

        recording_off = self._raw()
        recording_off["record"] = {"enabled": True, "continuous": {"days": 3}}
        recording_off["cameras"]["front_door"]["record"] = {
            "enabled": False,
            "continuous": {"days": 3},
        }
        self.assertIsNotNone(owner_config_change_violation(current, recording_off))

    def test_admin_surface_is_refused(self):
        for key_path in (
            "auth.enabled",
            "auth.reset_admin_password",
            "auth.roles.guard",
            "proxy.header_map.role",
            "proxy.default_role",
            "database.path",
            "environment_vars.FOO",
            "go2rtc.streams.cam",
            "ffmpeg.ffmpeg_path",
            "mqtt.host",
            "cameras.front_door.record.export.timelapse",
            "cameras.front_door.genai.test.provider",
            "notifications.email",
            "future_feature.enabled",
        ):
            with self.subTest(key_path=key_path):
                self.assertIsNotNone(owner_config_set_violation(key_path, "x"))

    def test_camera_ffmpeg_path_and_unknown_fields_are_refused(self):
        current = self._raw()
        binary_change = self._raw()
        binary_change["cameras"]["front_door"]["ffmpeg"]["path"] = "/bin/evil"
        self.assertIsNotNone(owner_config_change_violation(current, binary_change))

        unknown_field = self._raw()
        unknown_field["cameras"]["front_door"]["hacked"] = True
        self.assertIsNotNone(owner_config_change_violation(current, unknown_field))

        profile_record = self._raw()
        profile_record["cameras"]["front_door"].setdefault("profiles", {})["night"] = {
            "record": {"enabled": False}
        }
        self.assertIsNotNone(owner_config_change_violation(current, profile_record))

    def test_allowed_set_paths_pass(self):
        for key_path in (
            "ui.timezone",
            "birdseye.mode",
            "cameras.front_door.detect.fps",
            "cameras.front_door.ffmpeg.inputs",
            "cameras.front_door.motion.threshold",
            "notifications.enabled",
        ):
            with self.subTest(key_path=key_path):
                self.assertIsNone(owner_config_set_violation(key_path, "x"))


class TestOwnerCameraSourceGuard(unittest.TestCase):
    def test_allowed_protocols_pass(self):
        for source in (
            "rtsp://10.0.0.1:554/video",
            "rtsps://camera.example.com/stream",
            "http://10.0.0.2/flv",
            "https://camera.example.com/stream",
            "rtmp://camera.example.com/live",
        ):
            with self.subTest(source=source):
                self.assertIsNone(owner_camera_source_violation(source))

    def test_exec_and_transform_sources_are_refused(self):
        for source in (
            "exec:echo owned",
            "echo:owned",
            "expr:1+1",
            "ffmpeg:device?input_format=exec",
        ):
            with self.subTest(source=source):
                self.assertIsNotNone(owner_camera_source_violation(source))

    def test_local_paths_and_pipes_are_refused(self):
        for source in (
            "/etc/passwd",
            "media/frigate/car-stopping.mp4",
            "pipe:0",
            "lavfi:some=device",
        ):
            with self.subTest(source=source):
                self.assertIsNotNone(owner_camera_source_violation(source))


class TestOwnerCameraValueGuard(unittest.TestCase):
    def test_input_path_outside_allow_list_is_refused(self):
        violation = owner_camera_value_violation(
            ["cameras", "front_door", "ffmpeg", "inputs"],
            [{"path": "/etc/passwd", "roles": ["detect"]}],
        )
        self.assertIsNotNone(violation)

    def test_allowed_input_path_passes(self):
        self.assertIsNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "inputs"],
                [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}],
            )
        )

    def test_unchanged_inputs_are_skipped(self):
        current = [{"path": "/media/frigate/test.mp4", "roles": ["detect"]}]
        self.assertIsNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "inputs"],
                current,
                current_value=current,
            )
        )

    def test_custom_input_args_are_refused_but_presets_pass(self):
        self.assertIsNotNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "input_args"],
                "-f lavfi -i movie=/etc/passwd",
            )
        )
        self.assertIsNotNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "input_args"],
                ["-f", "lavfi"],
            )
        )
        self.assertIsNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "input_args"],
                "preset-rtsp-generic",
            )
        )

    def test_custom_output_args_are_refused_but_presets_pass(self):
        self.assertIsNotNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "output_args"],
                {"detect": "-f rawvideo"},
            )
        )
        self.assertIsNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "output_args"],
                {"record": "preset-record-generic"},
            )
        )

    def test_global_and_hwaccel_args_rules(self):
        base = ["cameras", "front_door", "ffmpeg"]
        self.assertIsNone(owner_camera_value_violation(base + ["global_args"], []))
        self.assertIsNone(
            owner_camera_value_violation(
                base + ["global_args"],
                ["-hide_banner", "-loglevel", "warning", "-threads", "2"],
            )
        )
        self.assertIsNone(owner_camera_value_violation(base + ["hwaccel_args"], "auto"))
        self.assertIsNone(
            owner_camera_value_violation(
                base + ["hwaccel_args"], "preset-intel-qsv-h264"
            )
        )
        self.assertIsNotNone(
            owner_camera_value_violation(base + ["global_args"], ["-i", "/etc/passwd"])
        )
        self.assertIsNotNone(
            owner_camera_value_violation(
                base + ["hwaccel_args"], "-init_hw_device vaapi"
            )
        )

    def test_input_item_arguments_are_checked(self):
        self.assertIsNotNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "inputs"],
                [
                    {
                        "path": "rtsp://10.0.0.1:554/video",
                        "roles": ["detect"],
                        "global_args": ["-i", "/etc/passwd"],
                    }
                ],
            )
        )
        self.assertIsNone(
            owner_camera_value_violation(
                ["cameras", "front_door", "ffmpeg", "inputs"],
                [
                    {
                        "path": "rtsp://10.0.0.1:554/video",
                        "roles": ["detect"],
                        "global_args": [],
                        "hwaccel_args": [],
                        "input_args": [],
                    }
                ],
            )
        )

    def test_non_camera_paths_are_not_checked(self):
        self.assertIsNone(owner_camera_value_violation(["ui", "timezone"], "UTC", None))
