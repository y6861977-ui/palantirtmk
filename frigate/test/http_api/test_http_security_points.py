"""Tests for the repaired security points: constant-time proxy secret and the
forced change of the first, generated admin password."""

import os
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock, Mock, patch

from frigate.api.auth import hash_password
from frigate.config.camera.updater import CameraConfigUpdatePublisher
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

CAMERA = {
    "mqtt": {"enabled": False},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [
                    {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                ]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
    },
}


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestProxySecretComparison(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[User])
        self.minimal_config["proxy"] = {
            "auth_secret": "proxy-secret-value-1",
        }
        self.minimal_config["auth"] = {"enabled": False}
        self.app = super().create_app()

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def _auth(self, headers=None):
        return AuthTestClient(self.app).get(
            "/auth", headers={"x-server-port": "8971", **(headers or {})}
        )

    def test_right_secret_is_accepted(self):
        r = self._auth({"x-proxy-secret": "proxy-secret-value-1"})
        self.assertEqual(r.status_code, 202)

    def test_wrong_secret_is_refused(self):
        r = self._auth({"x-proxy-secret": "proxy-secret-value-2"})
        self.assertEqual(r.status_code, 401)

    def test_missing_secret_is_refused_without_a_crash(self):
        r = self._auth()
        self.assertEqual(r.status_code, 401)

    def test_non_ascii_values_do_not_raise(self):
        from frigate.api.auth import _secrets_match

        self.assertTrue(_secrets_match("sécret-секрет", "sécret-секрет"))
        self.assertFalse(_secrets_match("sécret-секрет", "sécret-секрет-2"))
        self.assertFalse(_secrets_match("", "sécret-секрет"))


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestInitialPasswordEnforcement(BaseTestHttp):
    """The generated admin password must be changed before anything else."""

    def setUp(self):
        super().setUp(models=[User])
        self.minimal_config["auth"] = {"enabled": True}
        self.app = super().create_app()
        User.insert(
            username="admin",
            role="admin",
            password_hash=hash_password("generated-pw-1", iterations=1000),
            notification_tokens=[],
        ).execute()
        User.insert(
            username="aman",
            role="viewer",
            password_hash=hash_password("aman-secret-1", iterations=1000),
            password_changed_at=datetime.now() - timedelta(minutes=5),
            notification_tokens=[],
        ).execute()
        # the app snapshot happens in create_app; rebuild it with the users
        from frigate.api.auth import load_user_sessions

        self.app.user_sessions = load_user_sessions()
        self.admin = AuthTestClient(self.app)
        self.admin.cookies.set("frigate_token", self._token("admin"))

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def _token(self, user):
        from joserfc import jwt

        from frigate.api.auth import create_encoded_jwt

        return create_encoded_jwt(
            user,
            "admin",
            int(time.time()) + 3600,
            self.app.jwt_token,
        )

    def _auth(self, client, url):
        return client.get(
            "/auth", headers={"x-server-port": "8971", "x-original-url": url}
        )

    def test_api_is_refused_until_the_password_is_changed(self):
        r = self._auth(self.admin, "/api/config")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.headers.get("x-password-change-required"), "true")

    def test_the_interface_itself_still_loads(self):
        self.assertEqual(self._auth(self.admin, "/").status_code, 202)
        self.assertEqual(self._auth(self.admin, "/assets/index.js").status_code, 202)

    def test_sign_in_and_out_still_work(self):
        self.assertEqual(self._auth(self.admin, "/api/login").status_code, 202)
        self.assertEqual(self._auth(self.admin, "/api/logout").status_code, 202)

    def test_own_password_change_is_allowed_and_lifts_the_block(self):
        r = self.admin.put(
            "/users/admin/password",
            json={"password": "brand-new-secret-9"},
            headers={"remote-user": "admin", "remote-role": "admin"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 202)

    def test_a_password_change_for_someone_else_does_not_lift_it(self):
        r = self.admin.put(
            "/users/aman/password",
            json={"password": "other-secret-99"},
            headers={"remote-user": "admin", "remote-role": "admin"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 403)

    def test_users_with_a_changed_password_are_unaffected(self):
        aman = AuthTestClient(self.app)
        aman.cookies.set("frigate_token", self._token_aman())
        r = self._auth(aman, "/api/config")
        self.assertEqual(r.status_code, 202)

    def _token_aman(self):
        from frigate.api.auth import create_encoded_jwt

        return create_encoded_jwt(
            "aman",
            "viewer",
            int(time.time()) + 3600,
            self.app.jwt_token,
        )
