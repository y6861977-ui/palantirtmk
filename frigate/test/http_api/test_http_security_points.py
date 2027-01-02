"""Tests for the repaired security points: constant-time proxy secret and the
forced change of the first, generated admin password."""

import os
import re
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from peewee import SqliteDatabase
from peewee_migrate import Router

from frigate.action_log.service import LOCK_WAIT_SECONDS
from frigate.action_log.storage import BUSY_TIMEOUT_SECONDS
from frigate.api.auth import hash_password, load_user_sessions
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import User
from frigate.test.const import TEST_DB
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

CAMERA = {
    "mqtt": {"enabled": False},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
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
        self.app.user_sessions = load_user_sessions()
        self.admin = AuthTestClient(self.app)
        self.admin.cookies.set("frigate_token", self._token("admin"))

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def _token(self, user):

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

    def _change_own(self, body):
        return self.admin.put(
            "/users/admin/password",
            json=body,
            headers={"remote-user": "admin", "remote-role": "admin"},
        )

    def _profile(self, user="admin", role="admin"):
        return self.admin.get(
            "/profile", headers={"remote-user": user, "remote-role": role}
        ).json()

    def test_own_password_change_is_allowed_and_lifts_the_block(self):
        r = self._change_own(
            {"password": "brand-new-secret-9", "old_password": "generated-pw-1"}
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 202)
        self.assertIs(self._profile()["password_change_required"], False)

    def test_the_first_change_needs_the_old_password(self):
        # an open page must not be enough to choose the password
        for old, status in ((None, 400), ("", 400), ("not-the-old-one", 401)):
            with self.subTest(old=old):
                r = self._change_own(
                    {"password": "brand-new-secret-9", "old_password": old}
                )
                self.assertEqual(r.status_code, status, r.text)
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 403)

    def test_the_generated_password_cannot_be_kept(self):
        r = self._change_own(
            {"password": "generated-pw-1", "old_password": "generated-pw-1"}
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["reason"], "same_as_current")
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 403)

    def test_later_changes_of_an_admin_work_as_before(self):
        # the settings page and the setup wizard send no old password
        User.update(password_changed_at=datetime.now()).execute()
        self.app.user_sessions = load_user_sessions()
        r = self._change_own({"password": "brand-new-secret-9"})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_profile_says_that_a_change_is_required_and_nothing_else(self):
        self.assertEqual(self._auth(self.admin, "/api/profile").status_code, 202)
        self.assertEqual(
            self._profile(),
            {
                "username": "admin",
                "role": "admin",
                "allowed_cameras": [],
                "full_camera_access": False,
                "password_change_required": True,
            },
        )
        self.assertIs(
            self._profile("aman", "viewer")["password_change_required"], False
        )

    def test_the_internal_port_and_a_proxy_are_never_blocked(self):
        r = self.admin.get(
            "/auth",
            headers={
                "x-server-port": str(self.app.auth_internal_port),
                "x-original-url": "/api/config",
            },
        )
        self.assertEqual(r.status_code, 202)
        self.assertIs(
            self._profile("anonymous", "admin")["password_change_required"], False
        )
        # the proxy knows who it is; the password of Frigate plays no part
        self.app.frigate_config.auth.enabled = False
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 202)
        self.assertIs(self._profile()["password_change_required"], False)

    def test_an_admin_created_by_an_admin_is_not_asked(self):
        with patch.object(self.app, "config_publisher", create=True):
            r = self.admin.post(
                "/users",
                json={
                    "username": "second",
                    "password": "brand-new-secret-9",
                    "role": "admin",
                },
                headers={"remote-user": "admin", "remote-role": "admin"},
            )
        self.assertEqual(r.status_code, 200, r.text)
        client = AuthTestClient(self.app)
        client.cookies.set("frigate_token", self._token("second"))
        self.assertEqual(self._auth(client, "/api/config").status_code, 202)

    def test_only_the_start_of_a_path_makes_it_a_part_of_the_interface(self):
        for base in ("", "/base"):
            with patch.dict(os.environ, {"FRIGATE_BASE_PATH": base}):
                for url in (
                    "/api/assets/latest.jpg",
                    "/api/locales/latest.jpg",
                    "/api/assets/recordings",
                    "/live/jsmpeg/assets/x",
                    "/assets/../api/config",
                    "/assets/%2e%2e/api/config",
                    "//api/config?x=/assets/",
                    "/api/events/favicon.ico",
                    "/clips/x.webmanifest",
                    "/api/users/aman/password",
                    "/api/profile/more",
                    "/baseline/assets/x",
                ):
                    with self.subTest(url=base + url):
                        r = self._auth(self.admin, base + url)
                        self.assertEqual(r.status_code, 403)
                        self.assertEqual(
                            r.headers["x-password-change-required"], "true"
                        )
                for url in ("/", "/assets/index.js", "/locales/ru/common.json"):
                    with self.subTest(url=base + url):
                        self.assertEqual(
                            self._auth(self.admin, base + url).status_code, 202
                        )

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

    def test_data_and_streaming_paths_are_not_the_interface(self):
        # only the interface itself and the auth routes may pass; video,
        # streams and the events websocket have no /api/ prefix but are data
        for url in (
            "/ws",
            "/live/jsmpeg/cam1",
            "/live/mse/api/ws?src=front_door",
            "/vod/front_door/start/1/end/2",
            "/clips/front_door.mp4",
            "/recordings/2025-12/28/20/front_door/",
            "/stream/front_door/index.m3u8",
        ):
            with self.subTest(url=url):
                self.assertEqual(self._auth(self.admin, url).status_code, 403, url)

    def test_static_assets_and_manifests_pass(self):
        for url in (
            "/",
            "/index.html",
            "/assets/index-abc.js",
            "/locales/ru/common.json",
            "/manifest.webmanifest",
            "/favicon.ico",
        ):
            with self.subTest(url=url):
                self.assertEqual(self._auth(self.admin, url).status_code, 202, url)

    def test_base_path_deployments_keep_the_same_rules(self):
        with patch.dict(os.environ, {"FRIGATE_BASE_PATH": "/base"}):
            for url, expected in (
                ("/base/", 202),
                ("/base/assets/index.js", 202),
                ("/base/api/config", 403),
                ("/base/live/mse/api/ws?src=front_door", 403),
                ("/base/recordings/x/", 403),
                ("/base/api/login", 202),
            ):
                with self.subTest(url=url):
                    self.assertEqual(
                        self._auth(self.admin, url).status_code, expected, url
                    )

    def test_reset_admin_password_also_requires_the_change(self):
        from types import SimpleNamespace

        from frigate.app import FrigateApp
        from frigate.config import FrigateConfig

        config = FrigateConfig(
            **{
                **self.minimal_config,
                "auth": {"enabled": True, "reset_admin_password": True},
            }
        )
        FrigateApp.init_auth(SimpleNamespace(config=config))

        self.assertIsNone(User.get_by_id("admin").password_changed_at)
        # the next start applies the migrations again; the rule must survive it
        self._migrate_again()
        self.assertIsNone(User.get_by_id("admin").password_changed_at)
        self.app.user_sessions = load_user_sessions()
        self.assertEqual(self._auth(self.admin, "/api/config").status_code, 403)
        self.assertEqual(self._auth(self.admin, "/").status_code, 202)

    def _migrate_again(self):
        db = SqliteDatabase(TEST_DB)
        Router(db).run()
        db.close()

    def _token_aman(self):
        from frigate.api.auth import create_encoded_jwt

        return create_encoded_jwt(
            "aman",
            "viewer",
            int(time.time()) + 3600,
            self.app.jwt_token,
        )


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestUpdateOfAnExistingInstallation(unittest.TestCase):
    """People and programs that work today must go on working after an update."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = SqliteDatabase(f"{folder.name}/old.db")
        self.addCleanup(self.db.close)
        names = Router(self.db).todo
        self.rule = next(n for n in names if n.endswith("passwords_of_existing_users"))
        Router(self.db).run(names[names.index(self.rule) - 1])

    def _add(self, name, password_hash, changed_at=None):
        self.db.execute_sql(
            "INSERT INTO user (username, role, password_hash, "
            "notification_tokens, password_changed_at) VALUES (?, 'admin', ?, '[]', ?)",
            (name, password_hash, changed_at),
        )

    def test_only_a_password_generated_from_now_on_has_no_time(self):
        self._add("admin", "hash")
        self._add("later", "hash", "2026-05-01 10:00:00")
        self._add("marker", "")
        Router(self.db).run()
        self._add("generated", "hash")
        Router(self.db).run()

        with self.db.bind_ctx([User]):
            sessions = load_user_sessions()
        times = {name: changed_at for name, (_, changed_at) in sessions.items()}
        # in the past, so open sessions stay signed in
        self.assertLess(times["admin"], time.time() - 10 * 365 * 86400)
        self.assertEqual(times["later"], int(datetime(2026, 5, 1, 10).timestamp()))
        # auth was off: the next start with auth generates a password
        self.assertIsNone(times["marker"])
        self.assertIsNone(times["generated"])


class TestNginxTimeouts(unittest.TestCase):
    def test_nginx_waits_longer_than_the_action_log(self):
        """Else a locked log ends as an error page and not as a refusal."""
        conf = Path("docker/main/rootfs/usr/local/nginx/conf")
        text = (conf / "auth_location.conf").read_text()
        seconds = int(re.search(r"proxy_read_timeout (\d+)s;", text)[1])
        # the turn among the writers, then the lock of the file
        longest = BUSY_TIMEOUT_SECONDS + LOCK_WAIT_SECONDS
        self.assertGreaterEqual(seconds, 3 * longest)
