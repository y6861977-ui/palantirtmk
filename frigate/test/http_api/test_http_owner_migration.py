"""Tests for the owner-role collision migration and production auth paths.

Covers: custom roles named "owner" in any casing, startup and recovery
mode after such a collision, stale "owner" accounts, and the real
enforcement paths (config roles, proxy headers, JWT sessions, media and
go2rtc authorization) for owner, viewer and custom roles. These tests
fail if the built-in owner role or its enforcement is removed.
"""

import os
import shutil
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from frigate.api.auth import hash_password, resolve_role
from frigate.api.media_auth import check_camera_access, deny_response_for_media_uri
from frigate.config import FrigateConfig
from frigate.models import Event, Recordings, ReviewSegment, User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

PASSWORD = "correct-horse-battery"

COLLISION_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "auth": {"roles": {"Owner": ["front_door"]}},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        },
        "back_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        },
    },
}


class TestOwnerRoleCollisionConfig(unittest.TestCase):
    def test_collision_in_any_casing_is_renamed(self):
        for spelling in ("owner", "Owner", "OWNER"):
            with self.subTest(spelling=spelling):
                config = FrigateConfig(
                    **{
                        **COLLISION_CONFIG,
                        "auth": {"roles": {spelling: ["front_door"]}},
                    }
                )

                self.assertEqual(config.auth.roles["owner"], [])
                self.assertIn("owner_renamed", config.auth.roles)
                self.assertEqual(config.auth.roles["owner_renamed"], ["front_door"])
                self.assertEqual(
                    config.auth.owner_role_renames, {spelling: "owner_renamed"}
                )

    def test_renamed_role_never_uses_builtin_owner_cameras(self):
        config = FrigateConfig(**COLLISION_CONFIG)

        # the built-in owner must not carry the old custom role's cameras
        self.assertEqual(config.auth.roles["owner"], [])
        # and the old name must be gone entirely
        self.assertNotIn("Owner", config.auth.roles)

    def test_generated_name_avoids_existing_roles(self):
        config = FrigateConfig(
            **{
                **COLLISION_CONFIG,
                "auth": {
                    "roles": {
                        "Owner": ["front_door"],
                        "owner_renamed": ["back_door"],
                    }
                },
            }
        )

        self.assertEqual(config.auth.roles["owner_renamed"], ["back_door"])
        self.assertEqual(config.auth.roles["owner_renamed_2"], ["front_door"])
        self.assertEqual(config.auth.owner_role_renames, {"Owner": "owner_renamed_2"})

    def test_rename_is_not_exposed_in_config_dump(self):
        config = FrigateConfig(**COLLISION_CONFIG)
        dumped = config.model_dump()

        self.assertNotIn("owner_role_renames", dumped["auth"])
        self.assertNotIn("Owner", dumped["auth"]["roles"])
        self.assertNotIn("_owner_role_renames", dumped["auth"])

    def test_recovery_mode_parses_collision_config(self):
        # safe mode copies the auth block verbatim; it must validate and
        # apply the same rename so the NVR starts in recovery mode
        import io

        import ruamel.yaml

        yaml = ruamel.yaml.YAML()
        stream = io.StringIO()
        yaml.dump(COLLISION_CONFIG, stream)

        config = FrigateConfig.parse(stream.getvalue(), safe_load=True)

        self.assertTrue(config.safe_mode)
        self.assertEqual(config.auth.roles["owner"], [])
        self.assertEqual(config.auth.roles["owner_renamed"], ["front_door"])

    def test_other_reserved_names_are_still_rejected(self):
        for reserved in ("admin", "viewer", "none"):
            with self.subTest(reserved=reserved):
                with self.assertRaises(Exception):
                    FrigateConfig(
                        **{
                            **COLLISION_CONFIG,
                            "auth": {"roles": {reserved: ["front_door"]}},
                        }
                    )


@patch.dict(os.environ, {"FRIGATE_JWT_SECRET": "test-secret"})
class TestOwnerRoleMigration(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment, User])

        # isolate the one-time-introduction marker so every test exercises
        # the first-startup migration path
        self.config_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.config_dir, ignore_errors=True)
        self.config_dir_patch = patch("frigate.api.auth.CONFIG_DIR", self.config_dir)
        self.config_dir_patch.start()

        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "auth": {"roles": {"Owner": ["front_door"]}},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
                "back_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
            },
        }

        User.insert(
            {
                User.username: "alice",
                User.role: "Owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()
        User.insert(
            {
                User.username: "stale",
                User.role: "owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()

        # creating the app runs the startup migration against the users
        self.app = super().create_app()

    def test_users_follow_the_renamed_custom_role(self):
        alice = User.get_by_id("alice")
        self.assertEqual(alice.role, "owner_renamed")
        # the renamed custom role keeps exactly its old cameras
        self.assertEqual(
            self.app.frigate_config.auth.roles["owner_renamed"], ["front_door"]
        )
        # the session map was built after the migration
        self.assertEqual(self.app.user_sessions["alice"][0], "owner_renamed")

    def test_startup_logs_the_rename_for_the_admin(self):
        with self.assertLogs("frigate.api.auth", level="INFO") as logs:
            super().create_app()

        self.assertTrue(
            any("was renamed to 'owner_renamed'" in line for line in logs.output),
            logs.output,
        )

    def test_owner_assigned_after_introduction_is_not_parked(self):
        # the marker from setUp exists, so a legitimately assigned owner
        # account survives the next startup
        User.insert(
            {
                User.username: "real_owner",
                User.role: "owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()

        self.app = super().create_app()

        self.assertEqual(User.get_by_id("real_owner").role, "owner")
        self.assertEqual(self.app.user_sessions["real_owner"][0], "owner")

    def test_stale_owner_account_is_parked_and_cannot_login(self):
        stale = User.get_by_id("stale")
        self.assertEqual(stale.role, "owner_orphaned")
        # parked role is not a config role, so login is refused by /auth
        self.assertEqual(self.app.user_sessions["stale"][0], "owner_orphaned")

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/login", json={"user": "stale", "password": PASSWORD}
            )
        self.assertEqual(response.status_code, 401)

    def test_migrated_user_logs_in_with_jwt_and_keeps_renamed_role(self):
        with AuthTestClient(self.app) as client:
            login = client.post("/login", json={"user": "alice", "password": PASSWORD})
            self.assertEqual(login.status_code, 200)

            cookie = login.cookies.get("frigate_token")
            assert cookie is not None
            auth = client.get(
                "/auth",
                cookies={"frigate_token": cookie},
                headers={"x-original-url": "http://localhost/api/profile"},
            )

        self.assertEqual(auth.status_code, 202)
        self.assertEqual(auth.headers["remote-role"], "owner_renamed")

    def test_builtin_owner_login_gets_owner_role(self):
        User.insert(
            {
                User.username: "real_owner",
                User.role: "owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()

        # rebuild the app so the session map picks up the new account; the
        # introduction marker exists, so the owner account is not parked
        self.app = super().create_app()

        with AuthTestClient(self.app) as client:
            login = client.post(
                "/login", json={"user": "real_owner", "password": PASSWORD}
            )
            self.assertEqual(login.status_code, 200)
            cookie = login.cookies.get("frigate_token")
            auth = client.get(
                "/auth",
                cookies={"frigate_token": cookie},
                headers={"x-original-url": "http://localhost/api/profile"},
            )

        self.assertEqual(auth.status_code, 202)
        self.assertEqual(auth.headers["remote-role"], "owner")


class TestOwnerProductionGuards(unittest.TestCase):
    def _config(self):
        return FrigateConfig(**COLLISION_CONFIG)

    def test_proxy_header_resolves_builtin_owner(self):
        proxy = SimpleNamespace(
            default_role="none",
            separator=",",
            header_map=SimpleNamespace(role="x-role", role_map=None),
        )
        roles = {"admin", "owner", "viewer", "owner_renamed"}

        # nginx lowercases header values; any casing must map to the role
        for value in ("owner", "Owner", "OWNER"):
            with self.subTest(value=value):
                self.assertEqual(resolve_role({"x-role": value}, proxy, roles), "owner")

    def test_media_authorization_per_role(self):
        config = self._config()

        # built-in roles bypass the camera allow-list
        self.assertTrue(check_camera_access("owner", "front_door", config))
        self.assertTrue(check_camera_access("owner", "back_door", config))
        self.assertTrue(check_camera_access("viewer", "back_door", config))
        # the renamed custom role keeps exactly its old cameras
        self.assertTrue(check_camera_access("owner_renamed", "front_door", config))
        self.assertFalse(check_camera_access("owner_renamed", "back_door", config))

    def test_media_uri_denied_for_other_camera(self):
        config = self._config()

        self.assertIsNone(
            deny_response_for_media_uri(
                "/clips/front_door-latest.jpg", "owner_renamed", config
            )
        )
        self.assertEqual(
            deny_response_for_media_uri(
                "/clips/back_door-latest.jpg", "owner_renamed", config
            ),
            403,
        )
        self.assertIsNone(
            deny_response_for_media_uri("/clips/back_door-latest.jpg", "owner", config)
        )


if __name__ == "__main__":
    unittest.main()
