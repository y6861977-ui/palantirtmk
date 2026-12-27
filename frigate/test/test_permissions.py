"""Tests for the owner role, the installation property, and permissions."""

import unittest

from pydantic import ValidationError

from frigate.config import FrigateConfig
from frigate.permissions import (
    _OWNER_PERMISSIONS,
    PERMISSION_ACTION_LOG_READ,
    has_permission,
    may_read_action_log,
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
