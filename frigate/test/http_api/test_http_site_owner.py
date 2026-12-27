"""Regression tests for the built-in site_owner role.

The installation owner is stored under the internal name "site_owner" so
that installations using "owner" as a custom role need no migration:
that name stays an ordinary custom role, and accounts or proxy claims
that say "owner" without such a role keep behaving exactly as before the
built-in role existed. These tests fail if the built-in role is renamed
back to "owner" or if the guards are removed.
"""

import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from frigate.api.auth import hash_password, resolve_role
from frigate.api.media_auth import check_camera_access
from frigate.config import FrigateConfig
from frigate.models import Event, Recordings, ReviewSegment, User
from frigate.permissions import has_permission, may_read_action_log
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

PASSWORD = "correct-horse-battery"

BASE_CONFIG = {
    "mqtt": {"host": "mqtt"},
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


class TestSiteOwnerRoleConfig(unittest.TestCase):
    def test_builtin_role_is_stored_as_site_owner(self):
        config = FrigateConfig(**BASE_CONFIG)

        self.assertEqual(config.auth.roles["site_owner"], [])
        self.assertEqual(config.auth.roles["admin"], [])
        self.assertEqual(config.auth.roles["viewer"], [])
        self.assertNotIn("owner", config.auth.roles)

    def test_custom_owner_role_stays_ordinary_in_any_casing(self):
        for spelling in ("owner", "Owner", "OWNER"):
            with self.subTest(spelling=spelling):
                config = FrigateConfig(
                    **{
                        **BASE_CONFIG,
                        "auth": {"roles": {spelling: ["front_door"]}},
                    }
                )

                # the custom role keeps exactly its cameras
                self.assertEqual(config.auth.roles[spelling], ["front_door"])
                # the built-in owner does not absorb them
                self.assertEqual(config.auth.roles["site_owner"], [])
                # and the custom role gets no built-in owner permissions
                self.assertFalse(may_read_action_log(spelling))
                self.assertFalse(has_permission(spelling, "cameras:manage"))
                self.assertFalse(has_permission(spelling, "settings:manage"))
                self.assertFalse(has_permission(spelling, "users:manage"))
                self.assertFalse(has_permission(spelling, "action_log:read"))

    def test_site_owner_holds_owner_permissions(self):
        self.assertTrue(may_read_action_log("site_owner"))
        self.assertFalse(may_read_action_log("owner"))

    def test_reserved_name_is_refused_in_any_casing(self):
        for spelling in ("site_owner", "Site_Owner", "SITE_OWNER"):
            with self.subTest(spelling=spelling):
                with self.assertRaises(Exception):
                    FrigateConfig(
                        **{
                            **BASE_CONFIG,
                            "auth": {"roles": {spelling: ["front_door"]}},
                        }
                    )


@patch.dict(os.environ, {"FRIGATE_JWT_SECRET": "test-secret"})
class TestCustomOwnerRoleRegression(BaseTestHttp):
    """A custom role named "owner" behaves like any custom role end to end."""

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment, User])
        self.minimal_config = {
            **BASE_CONFIG,
            "auth": {"roles": {"owner": ["front_door"]}},
        }
        User.insert(
            {
                User.username: "custom_owner_user",
                User.role: "owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()
        self.app = super().create_app()

    def test_login_and_jwt_keep_the_custom_role_scope(self):
        with AuthTestClient(self.app) as client:
            login = client.post(
                "/login",
                json={"user": "custom_owner_user", "password": PASSWORD},
            )
            self.assertEqual(login.status_code, 200)

            cookie = login.cookies.get("frigate_token")
            assert cookie is not None
            auth = client.get(
                "/auth",
                cookies={"frigate_token": cookie},
                headers={"x-original-url": "http://localhost/api/profile"},
            )
            self.assertEqual(auth.status_code, 202)
            # the session resolves to the custom role, not the built-in one
            self.assertEqual(auth.headers["remote-role"], "owner")

            # nginx passes the /auth result through as headers
            profile = client.get(
                "/profile",
                headers={
                    "remote-user": "custom_owner_user",
                    "remote-role": auth.headers["remote-role"],
                },
            )

        body = profile.json()
        self.assertEqual(body["role"], "owner")
        self.assertEqual(body["allowed_cameras"], ["front_door"])
        self.assertFalse(body["full_camera_access"])
        self.assertFalse(body["may_read_action_log"])

    def test_proxy_header_resolves_to_the_custom_role(self):
        config = self.app.frigate_config
        proxy = SimpleNamespace(
            default_role="none",
            separator=",",
            header_map=SimpleNamespace(role="x-role", role_map=None),
        )
        config_roles = set(config.auth.roles.keys())

        self.assertIn("owner", config_roles)
        self.assertEqual(
            resolve_role({"x-role": "owner"}, proxy, config_roles), "owner"
        )
        self.assertEqual(
            resolve_role({"x-role": "site_owner"}, proxy, config_roles), "site_owner"
        )

    def test_proxy_default_role_and_group_map_keep_custom_scope(self):
        # role_map maps a role name to the groups that grant it; with the
        # default denied, these pass only if the mapping itself resolves
        proxy = SimpleNamespace(
            default_role="none",
            separator=",",
            header_map=SimpleNamespace(
                role="x-role",
                role_map={"owner": ["frigate-owner"]},
            ),
        )
        config_roles = set(self.app.frigate_config.auth.roles.keys())

        # no header and no group claim: denied, not the custom role
        self.assertEqual(resolve_role({}, proxy, config_roles), "none")
        self.assertEqual(
            resolve_role({"x-role": "other-group"}, proxy, config_roles), "none"
        )
        # the group claim maps to the custom role
        self.assertEqual(
            resolve_role({"x-role": "frigate-owner"}, proxy, config_roles), "owner"
        )

    def test_media_authorization_uses_the_custom_camera_list(self):
        config = self.app.frigate_config

        self.assertTrue(check_camera_access("owner", "front_door", config))
        self.assertFalse(check_camera_access("owner", "back_door", config))
        # the built-in owner still bypasses the allow-list
        self.assertTrue(check_camera_access("site_owner", "back_door", config))


@patch.dict(os.environ, {"FRIGATE_JWT_SECRET": "test-secret"})
class TestStaleOwnerAccount(BaseTestHttp):
    """An "owner" account with no custom role behind it gets nothing."""

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment, User])
        self.app = super().create_app()

        User.insert(
            {
                User.username: "stale",
                User.role: "owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()
        # rebuild the app so the session map includes the stale account
        self.app = super().create_app()

    def test_stale_owner_account_cannot_log_in(self):
        self.assertIn("stale", self.app.user_sessions)

        with AuthTestClient(self.app) as client:
            login = client.post("/login", json={"user": "stale", "password": PASSWORD})
        self.assertEqual(login.status_code, 401)


@patch.dict(os.environ, {"FRIGATE_JWT_SECRET": "test-secret"})
class TestSiteOwnerAssignedByAdmin(BaseTestHttp):
    """A site_owner account assigned by an admin survives repeated starts."""

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment, User])
        self.app = super().create_app()

        User.insert(
            {
                User.username: "assigned_owner",
                User.role: "site_owner",
                User.password_hash: hash_password(PASSWORD, iterations=1),
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute()

    def test_role_survives_repeated_starts_and_login_works(self):
        for _ in range(3):
            self.app = super().create_app()
            self.assertEqual(User.get_by_id("assigned_owner").role, "site_owner")
            self.assertEqual(self.app.user_sessions["assigned_owner"][0], "site_owner")

        with AuthTestClient(self.app) as client:
            login = client.post(
                "/login", json={"user": "assigned_owner", "password": PASSWORD}
            )
            self.assertEqual(login.status_code, 200)
            cookie = login.cookies.get("frigate_token")
            auth = client.get(
                "/auth",
                cookies={"frigate_token": cookie},
                headers={"x-original-url": "http://localhost/api/profile"},
            )
        self.assertEqual(auth.status_code, 202)
        self.assertEqual(auth.headers["remote-role"], "site_owner")


if __name__ == "__main__":
    unittest.main()
