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

        self.assertIn("owner", config.auth.roles)
        self.assertEqual(config.auth.roles["owner"], [])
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
        self.assertIn("owner", config.auth.roles)

    def test_custom_owner_role_is_migrated_not_rejected(self):
        # an existing custom role named "owner" is renamed, not an error, so
        # older installations keep starting; see test_http_owner_migration
        config = FrigateConfig(
            **{
                **MINIMAL_CONFIG,
                "auth": {"roles": {"owner": ["front_door"]}},
            }
        )

        self.assertEqual(config.auth.roles["owner"], [])
        self.assertEqual(config.auth.roles["owner_renamed"], ["front_door"])
        self.assertEqual(config.auth.owner_role_renames, {"owner": "owner_renamed"})

    def test_owner_is_reserved_regardless_of_case(self):
        config = FrigateConfig(
            **{
                **MINIMAL_CONFIG,
                "auth": {"roles": {"OWNER": ["front_door"]}},
            }
        )

        self.assertEqual(config.auth.roles["owner"], [])
        self.assertEqual(config.auth.roles["owner_renamed"], ["front_door"])
        self.assertEqual(config.auth.owner_role_renames, {"OWNER": "owner_renamed"})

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
        self.assertTrue(may_read_action_log("owner"))

    def test_viewer_may_not_read_action_log(self):
        self.assertFalse(may_read_action_log("viewer"))

    def test_custom_role_may_not_read_action_log(self):
        self.assertFalse(may_read_action_log("guard"))

    def test_unknown_role_may_not_read_action_log(self):
        self.assertFalse(may_read_action_log("does_not_exist"))

    def test_admin_inherits_every_owner_permission(self):
        for permission in _OWNER_PERMISSIONS:
            self.assertTrue(has_permission("admin", permission))

    def test_owner_holds_action_log_permission(self):
        self.assertTrue(has_permission("owner", PERMISSION_ACTION_LOG_READ))
        self.assertTrue(has_permission("admin", PERMISSION_ACTION_LOG_READ))
        self.assertFalse(has_permission("viewer", PERMISSION_ACTION_LOG_READ))

    def test_unknown_permission_is_denied(self):
        self.assertFalse(has_permission("admin", "no_such_permission"))
        self.assertFalse(has_permission("owner", "video:delete"))


class TestManagePermissions(unittest.TestCase):
    def test_owner_has_manage_permissions(self):
        for permission in (
            PERMISSION_CAMERAS_MANAGE,
            PERMISSION_SETTINGS_MANAGE,
            PERMISSION_USERS_MANAGE,
        ):
            self.assertTrue(has_permission("owner", permission))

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
        self.assertFalse(has_permission("owner", "video:delete"))
        self.assertFalse(has_permission("viewer", "video:delete"))


class TestOwnerConfigGuards(unittest.TestCase):
    def _config(self, camera_overrides=None, **top_level):
        camera = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        if camera_overrides:
            camera.update(camera_overrides)
        return FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "cameras": {"front_door": camera},
                **top_level,
            }
        )

    def test_benign_change_is_allowed(self):
        current = self._config()
        new = self._config({"detect": {"height": 720, "width": 1280, "fps": 5}})
        self.assertIsNone(owner_config_change_violation(current, new))

    def test_retention_change_is_refused(self):
        current = self._config()
        new = self._config({"record": {"enabled": True, "continuous": {"days": 0}}})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_alert_retention_change_is_refused(self):
        current = self._config()
        new = self._config(
            {"record": {"alerts": {"retain": {"days": 1, "mode": "active_objects"}}}}
        )
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_recording_disable_is_refused(self):
        current = self._config({"record": {"enabled": True}})
        new = self._config({"record": {"enabled": False}})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_recording_enable_change_is_refused(self):
        current = self._config({"record": {"enabled": False}})
        new = self._config({"record": {"enabled": True}})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_database_path_change_is_refused(self):
        current = self._config()
        new = self._config(database={"path": "/somewhere/else.db"})
        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_new_camera_is_allowed(self):
        current = self._config()
        other = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        new = FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect"],
                                }
                            ]
                        },
                        "detect": {"height": 1080, "width": 1920, "fps": 5},
                    },
                    "garage": other,
                },
            }
        )
        self.assertIsNone(owner_config_change_violation(current, new))

    def test_removed_camera_is_allowed(self):
        current = self._config()
        new = FrigateConfig(**{"mqtt": {"host": "mqtt"}, "cameras": {}})
        self.assertIsNone(owner_config_change_violation(current, new))

    def test_retention_set_path_is_refused(self):
        self.assertIsNotNone(
            owner_config_set_violation("cameras.front_door.record.continuous.days", 1)
        )
        self.assertIsNotNone(
            owner_config_set_violation(
                "cameras.front_door.record.alerts.retain.days", 1
            )
        )

    def test_recording_disable_set_is_refused_but_enable_allowed(self):
        self.assertIsNotNone(
            owner_config_set_violation("cameras.front_door.record.enabled", False)
        )
        self.assertIsNone(
            owner_config_set_violation("cameras.front_door.record.enabled", True)
        )

    def test_database_path_set_is_refused(self):
        self.assertIsNotNone(owner_config_set_violation("database.path", "/x.db"))

    def test_benign_set_path_is_allowed(self):
        self.assertIsNone(owner_config_set_violation("ui.timezone", "UTC"))
        self.assertIsNone(
            owner_config_set_violation("cameras.front_door.detect.fps", 10)
        )
