"""Tests for user creation."""

from unittest.mock import MagicMock, patch

from peewee import OperationalError

from frigate.api.auth import hash_password, verify_password
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

PASSWORD = "a-valid-password-123"


class TestCreateUser(BaseTestHttp):
    def setUp(self):
        super().setUp([User])
        self.app = super().create_app()
        self.app.config_publisher = MagicMock()

    def _create(self, username: str):
        with AuthTestClient(self.app) as client:
            return client.post(
                "/users",
                json={"username": username, "password": PASSWORD, "role": "viewer"},
            )

    def test_rejects_dot_only_usernames(self):
        # browsers resolve these as URL path segments, so the per-user
        # endpoints can never be reached for them
        for username in (".", "..", "..."):
            assert self._create(username).status_code == 400
            assert User.get_or_none(User.username == username) is None

    def test_accepts_username_containing_dots(self):
        assert self._create("john.doe_1").status_code == 200
        assert User.get_or_none(User.username == "john.doe_1") is not None


class TestDatabaseCannotBeWritten(BaseTestHttp):
    """A change of a user is stored or refused, never reported as done and lost."""

    def setUp(self):
        super().setUp([User])
        self.app = super().create_app()
        self.app.config_publisher = MagicMock()
        User.insert(
            username="bob",
            role="viewer",
            password_hash=hash_password(PASSWORD, iterations=1000),
            notification_tokens=[],
        ).execute()

    def test_refused_with_a_plain_message(self):
        real = self.db._execute
        errors = {
            "database or disk is full": "The disk is full, nothing was changed",
            "attempt to write a readonly database": "cannot be written",
        }
        new = "another-valid-secret-456"
        with AuthTestClient(self.app) as client:
            self.app.user_sessions = {"bob": ("viewer", None)}
            changes = (
                lambda: client.post(
                    "/users",
                    json={"username": "eve", "password": new, "role": "viewer"},
                ),
                lambda: client.put("/users/bob/password", json={"password": new}),
                lambda: client.put("/users/bob/role", json={"role": "admin"}),
                lambda: client.delete("/users/bob"),
            )
            for error, message in errors.items():

                def fail(sql, *args, **kwargs):
                    if sql.lower().startswith("select"):
                        return real(sql, *args, **kwargs)
                    raise OperationalError(error)

                with patch.object(self.db, "_execute", fail):
                    for change in changes:
                        answer = change()
                        self.assertEqual(answer.status_code, 503)
                        self.assertIn(message, answer.json()["detail"])
                        # no new cookie for a password that is not valid
                        self.assertNotIn("set-cookie", answer.headers)

            self.app.config_publisher.publisher.publish.assert_not_called()
            self.assertEqual(self.app.user_sessions, {"bob": ("viewer", None)})
            (user,) = User.select()
            self.assertEqual((user.username, user.role), ("bob", "viewer"))
            self.assertTrue(verify_password(PASSWORD, user.password_hash))

            # and works again afterwards
            for change in changes:
                self.assertEqual(change().status_code, 200)
            self.assertEqual([user.username for user in User.select()], ["eve"])
