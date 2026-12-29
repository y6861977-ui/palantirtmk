"""Tests for server-side sign-out and the absolute session lifetime."""

import os
import time
from unittest.mock import MagicMock, Mock, patch

from joserfc import jwt

from frigate.api.auth import create_encoded_jwt
from frigate.api.fastapi_app import create_fastapi_app
from frigate.config import FrigateConfig
from frigate.config.camera.updater import CameraConfigUpdatePublisher
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import RevokedToken, User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

PASSWORD = "correct-horse-battery"
SESSION_MAX = 2592000  # the default absolute maximum, 30 days


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestAuthSessions(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[RevokedToken, User])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "auth": {"enabled": True},
            "networking": {"listen": {"internal": 5000, "external": 8971}},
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
        RevokedToken.delete().execute()
        User.delete().execute()
        User.insert(
            username="admin",
            role="admin",
            password_hash="x",
            notification_tokens=[],
        ).execute()

    def tearDown(self):
        RevokedToken.delete().execute()
        User.delete().execute()
        super().tearDown()

    def _create_app(self):
        mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()
        return create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            mock_publisher,
            None,
            enforce_default_admin=False,
        )

    def _token(self, app, sid=None, session_start=None, exp_in=3600):
        return create_encoded_jwt(
            "admin",
            "admin",
            int(time.time()) + exp_in,
            app.jwt_token,
            sid=sid,
            session_start=session_start,
        )

    def _auth(self, client, token, source="cookie"):
        headers = {"x-server-port": "8971"}
        if source == "bearer":
            headers["authorization"] = f"Bearer {token}"
        else:
            client.cookies.set("frigate_token", token)
        resp = client.get("/auth", headers=headers)
        client.cookies.clear()
        return resp

    def test_valid_session_is_accepted(self):
        app = self._create_app()
        with AuthTestClient(app) as client:
            self.assertEqual(self._auth(client, self._token(app)).status_code, 202)

    def test_logout_revokes_the_session(self):
        app = self._create_app()
        token = self._token(app)
        with AuthTestClient(app) as client:
            self.assertEqual(self._auth(client, token).status_code, 202)
            client.cookies.set("frigate_token", token)
            self.assertEqual(
                client.get("/logout", follow_redirects=False).status_code, 303
            )
            client.cookies.clear()
            self.assertEqual(self._auth(client, token).status_code, 401)

    def test_logout_leaves_other_devices_signed_in(self):
        app = self._create_app()
        phone = self._token(app, sid="1111")
        laptop = self._token(app, sid="2222")
        with AuthTestClient(app) as client:
            client.cookies.set("frigate_token", phone)
            client.get("/logout", follow_redirects=False)
            client.cookies.clear()
            # the phone's session is gone, the laptop's different sid is not
            self.assertEqual(self._auth(client, phone).status_code, 401)
            self.assertEqual(self._auth(client, laptop).status_code, 202)

    def test_legacy_token_without_session_id_is_grandfathered(self):
        # A token issued before sid/sst were added stays valid until its own
        # exp, but when the cookie refreshes it is upgraded to a tracked
        # session carrying a fresh sid/sst.
        app = self._create_app()
        raw = jwt.encode(
            {"alg": "HS256"},
            {
                "sub": "admin",
                "role": "admin",
                "exp": int(time.time()) + 60,  # inside the refresh window
                "iat": int(time.time()),
            },
            app.jwt_token,
        )
        with AuthTestClient(app) as client:
            # accepted as a bearer token (no refresh happens for bearer)
            self.assertEqual(self._auth(client, raw).status_code, 202)
            # as a near-expiry cookie it is accepted and upgraded with a sid
            client.cookies.set("frigate_token", raw)
            resp = client.get("/auth", headers={"x-server-port": "8971"})
            self.assertEqual(resp.status_code, 202)
            set_cookie = resp.headers.get("set-cookie", "")
            self.assertIn("frigate_token=", set_cookie)
            new_token = set_cookie.split("frigate_token=", 1)[1].split(";", 1)[0]
            claims = jwt.decode(new_token, app.jwt_token).claims
            self.assertIn("sid", claims)
            self.assertIn("sst", claims)

    def test_session_past_absolute_max_is_rejected(self):
        app = self._create_app()
        # exp is still in the future, but the session started longer ago than
        # the absolute maximum, so it must be refused
        old = self._token(app, session_start=int(time.time()) - SESSION_MAX - 100)
        fresh = self._token(app, session_start=int(time.time()) - 100)
        with AuthTestClient(app) as client:
            self.assertEqual(self._auth(client, old).status_code, 401)
            self.assertEqual(self._auth(client, fresh).status_code, 202)

    def test_refresh_never_exceeds_absolute_deadline(self):
        app = self._create_app()
        now = int(time.time())
        session_start = now - SESSION_MAX + 600  # 10 minutes of absolute life left
        # expiring within the refresh window so /auth issues a new cookie
        token = create_encoded_jwt(
            "admin",
            "admin",
            now + 60,
            app.jwt_token,
            sid="abcd",
            session_start=session_start,
        )
        with AuthTestClient(app) as client:
            client.cookies.set("frigate_token", token)
            resp = client.get("/auth", headers={"x-server-port": "8971"})
            self.assertEqual(resp.status_code, 202)
            set_cookie = resp.headers.get("set-cookie", "")
            self.assertIn("frigate_token=", set_cookie)
            new_token = set_cookie.split("frigate_token=", 1)[1].split(";", 1)[0]
            claims = jwt.decode(new_token, app.jwt_token).claims
            # refreshed expiry is capped at the absolute deadline, not now + full
            self.assertLessEqual(claims["exp"], session_start + SESSION_MAX)
            self.assertEqual(claims["sid"], "abcd")

    def test_revocation_survives_restart(self):
        app = self._create_app()
        token = self._token(app)
        with AuthTestClient(app) as client:
            client.cookies.set("frigate_token", token)
            client.get("/logout", follow_redirects=False)
            client.cookies.clear()

        # a fresh app (as after a restart) loads the revoked session from the db
        app2 = self._create_app()
        self.assertEqual(len(app2.revoked_sessions), 1)
        with AuthTestClient(app2) as client:
            self.assertEqual(self._auth(client, token).status_code, 401)
