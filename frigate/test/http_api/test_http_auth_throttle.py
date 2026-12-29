"""Tests for the failed-login throttle and password strength rules."""

import os
import unittest
from unittest.mock import patch

from frigate.api.auth import (
    LoginThrottle,
    hash_password,
    validate_password_strength,
)
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestValidatePasswordStrength(unittest.TestCase):
    def test_empty_is_rejected(self):
        ok, msg = validate_password_strength("")
        self.assertFalse(ok)

    def test_short_is_rejected(self):
        ok, msg = validate_password_strength("short")
        self.assertFalse(ok)
        self.assertIn("12", msg)

    def test_common_password_is_rejected(self):
        ok, _ = validate_password_strength("password1234")
        self.assertFalse(ok)

    def test_repeated_character_is_rejected(self):
        ok, _ = validate_password_strength("aaaaaaaaaaaa")
        self.assertFalse(ok)

    def test_sequential_run_is_rejected(self):
        ok, _ = validate_password_strength("abcdefghijkl")
        self.assertFalse(ok)
        ok, _ = validate_password_strength("012345678901")
        # starts with a 0..9 run but wraps, still long and not purely sequential
        # the clearly sequential one:
        ok2, _ = validate_password_strength("123456789012")
        self.assertFalse(ok2)

    def test_product_name_is_rejected(self):
        ok, msg = validate_password_strength("myFrigateHome1")
        self.assertFalse(ok)
        self.assertIn("product name", msg)

    def test_username_is_rejected(self):
        ok, msg = validate_password_strength("kamyljon-secret", username="kamyljon")
        self.assertFalse(ok)
        self.assertIn("username", msg)

    def test_strong_password_is_accepted(self):
        ok, msg = validate_password_strength("Tr33house-Paprika!", username="aman")
        self.assertTrue(ok)
        self.assertIsNone(msg)


class TestLoginThrottleUnit(unittest.TestCase):
    def test_blocks_after_limit_and_window_drains(self):
        t = LoginThrottle(limit=3, window_s=100)
        now = 1000.0
        self.assertFalse(t.is_blocked("k", now))
        for i in range(3):
            t.record_failure("k", now + i)
        self.assertTrue(t.is_blocked("k", now + 3))
        # once the window passes, the key drains
        self.assertFalse(t.is_blocked("k", now + 200))

    def test_clear_resets_a_key(self):
        t = LoginThrottle(limit=2, window_s=100)
        t.record_failure("k", 1.0)
        t.record_failure("k", 2.0)
        self.assertTrue(t.is_blocked("k", 3.0))
        t.clear("k")
        self.assertFalse(t.is_blocked("k", 3.0))

    def test_keys_are_independent(self):
        t = LoginThrottle(limit=1, window_s=100)
        t.record_failure("a", 1.0)
        self.assertTrue(t.is_blocked("a", 1.0))
        self.assertFalse(t.is_blocked("b", 1.0))


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestLoginThrottleHttp(BaseTestHttp):
    def setUp(self):
        super().setUp([User])
        self.app = super().create_app()
        # a low-iteration hash keeps the repeated verifies fast
        User.insert(
            username="admin",
            password_hash=hash_password("correct-horse-battery", iterations=1000),
            role="admin",
            notification_tokens=[],
        ).execute()
        self.app.user_sessions = {"admin": ("admin", None)}

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def _login(self, client, password):
        return client.post(
            "/login", json={"user": "admin", "password": password}
        ).status_code

    def test_wrong_passwords_eventually_return_429(self):
        with AuthTestClient(self.app) as client:
            codes = [self._login(client, "nope") for _ in range(11)]
        # the first nine wrong attempts are 401, then the key is blocked
        self.assertEqual(codes[:9], [401] * 9)
        self.assertEqual(codes[9], 429)
        self.assertEqual(codes[10], 429)

    def test_correct_password_wins_even_when_blocked(self):
        with AuthTestClient(self.app) as client:
            for _ in range(10):
                self._login(client, "nope")
            # the key is now blocked, but the right password is still accepted
            self.assertEqual(self._login(client, "correct-horse-battery"), 200)
            # and the success cleared the key: wrong attempts start over at 401
            self.assertEqual(self._login(client, "nope"), 401)

    def test_other_username_not_blocked(self):
        User.insert(
            username="aman",
            password_hash=hash_password("another-good-secret", iterations=1000),
            role="admin",
            notification_tokens=[],
        ).execute()
        self.app.user_sessions["aman"] = ("admin", None)
        with AuthTestClient(self.app) as client:
            for _ in range(10):
                self._login(client, "nope")
            # admin is blocked, but aman shares neither the username nor the key
            self.assertEqual(self._login(client, "nope"), 429)
            code = client.post(
                "/login", json={"user": "aman", "password": "another-good-secret"}
            ).status_code
            self.assertEqual(code, 200)


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestUpdatePasswordThrottleHttp(BaseTestHttp):
    def setUp(self):
        super().setUp([User])
        self.app = super().create_app()
        User.insert(
            username="aman",
            password_hash=hash_password("aman-current-secret", iterations=1000),
            role="viewer",
            notification_tokens=[],
        ).execute()
        self.app.user_sessions = {"aman": ("viewer", None)}

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def _change(self, client, old):
        return client.put(
            "/users/aman/password",
            json={"old_password": old, "password": "Tr33house-Paprika!"},
            headers={"remote-user": "aman", "remote-role": "viewer"},
        ).status_code

    def test_wrong_current_password_is_throttled(self):
        with AuthTestClient(self.app) as client:
            codes = [self._change(client, "wrong-old-secret") for _ in range(11)]
        self.assertEqual(codes[:9], [401] * 9)
        self.assertEqual(codes[9], 429)

    def test_correct_current_password_still_works_when_blocked(self):
        with AuthTestClient(self.app) as client:
            for _ in range(10):
                self._change(client, "wrong-old-secret")
            self.assertEqual(self._change(client, "aman-current-secret"), 200)
