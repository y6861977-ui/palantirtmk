"""Regression tests for installations that still hold owner-role data.

The built-in installation owner role (site_owner) was removed. A database
user or JWT token that still carries that role must never grant access, and
loading such a user at startup must not fail.
"""

import os
import time
import unittest
from unittest.mock import patch

from frigate.api.auth import create_encoded_jwt, hash_password, load_user_sessions
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

LEGACY_OWNER_ROLE = "site_owner"


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestHttpOwnerRoleRemoval(BaseTestHttp):
    def setUp(self):
        super().setUp([User])
        User.insert(
            username="legacy_owner",
            password_hash=hash_password("correct-horse-battery", iterations=1000),
            role=LEGACY_OWNER_ROLE,
            notification_tokens=[],
        ).execute()
        self.app = super().create_app()

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def test_startup_loads_user_with_removed_role(self):
        """A stored user with the removed role must not break session loading."""
        sessions = load_user_sessions()

        self.assertIn("legacy_owner", sessions)
        self.assertEqual(sessions["legacy_owner"][0], LEGACY_OWNER_ROLE)

    def test_login_is_refused_for_user_with_removed_role(self):
        """A correct password must not sign in a user whose role is gone."""
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/login",
                json={"user": "legacy_owner", "password": "correct-horse-battery"},
            )

        self.assertEqual(response.status_code, 401)
        self.assertNotIn(self.app.frigate_config.auth.cookie_name, response.cookies)

    def test_already_issued_token_is_rejected_for_user_with_removed_role(self):
        """A JWT issued before the role removal must not authenticate."""
        expiration = int(time.time()) + self.app.frigate_config.auth.session_length
        encoded_jwt = create_encoded_jwt(
            "legacy_owner", LEGACY_OWNER_ROLE, expiration, self.app.jwt_token
        )

        with AuthTestClient(self.app) as client:
            response = client.get(
                "/auth",
                headers={"x-original-url": "http://localhost/api/events"},
                cookies={self.app.frigate_config.auth.cookie_name: encoded_jwt},
            )

        self.assertEqual(response.status_code, 401)
        self.assertNotIn("remote-user", response.headers)

    def test_removed_role_never_passes_admin_checks(self):
        """The removed role must not satisfy admin-only dependencies."""
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/users",
                headers={
                    "remote-user": "legacy_owner",
                    "remote-role": LEGACY_OWNER_ROLE,
                },
            )

        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
