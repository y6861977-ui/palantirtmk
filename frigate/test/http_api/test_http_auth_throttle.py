"""Tests for the login/password-change throttle and password strength rules."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from frigate.api.auth import (
    LOGIN_LIMIT_ADDR,
    LOGIN_LIMIT_PAIR,
    LOGIN_LIMIT_USER,
    LoginThrottle,
    _throttle_addr,
    hash_password,
    login_scopes,
    validate_password_strength,
    verify_password,
)
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

KNOWN_DEVICE_COOKIE = "frigate_token_known_device"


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
        ok2, _ = validate_password_strength("123456789012")
        self.assertFalse(ok2)

    def test_product_name_is_rejected(self):
        ok, msg = validate_password_strength("myFrigateHome1")
        self.assertFalse(ok)
        self.assertIn("product name", msg)

    def test_palantir_product_names_rejected(self):
        for candidate in ("myPalantirtmk99x", "a-palantirmk-vault"):
            ok, msg = validate_password_strength(candidate)
            self.assertFalse(ok, candidate)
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
    def _granted(self, attempts, seconds, step=1):
        """Checks a guesser gets when attempts(second) names each try's scopes."""
        throttle = LoginThrottle()
        return sum(
            throttle.reserve(attempts(second), second) is not None
            for second in range(0, seconds, step)
        )

    def test_checks_per_minute_and_hour_are_bounded(self):
        def same(_):
            return login_scopes("10.0.0.1", "admin", None)

        burst, refill = LOGIN_LIMIT_PAIR
        self.assertLessEqual(self._granted(same, 60), burst + refill)
        self.assertLessEqual(self._granted(same, 3600), burst + refill * 60)

    def test_changing_the_address_does_not_help(self):
        def moving(second):
            return login_scopes(f"10.0.{second // 250}.{second % 250}", "admin", None)

        burst, refill = LOGIN_LIMIT_USER
        self.assertLessEqual(self._granted(moving, 3600), burst + refill * 60)

    def test_changing_the_username_does_not_help(self):
        def spraying(second):
            return login_scopes("10.0.0.1", f"user{second}", None)

        burst, refill = LOGIN_LIMIT_ADDR
        self.assertLessEqual(self._granted(spraying, 3600), burst + refill * 60)

    def test_wait_stays_a_minute_after_hours_of_guessing(self):
        throttle = LoginThrottle()
        scopes = login_scopes("10.0.0.1", "admin", None)
        for second in range(6 * 3600):
            throttle.reserve(scopes, second)
        self.assertIsNone(throttle.reserve(scopes, 6 * 3600 - 1))
        self.assertIsNotNone(throttle.reserve(scopes, 6 * 3600 + 60))

    def test_one_guesser_does_not_use_up_the_name_for_other_addresses(self):
        throttle = LoginThrottle()
        for second in range(3600):
            throttle.reserve(login_scopes("10.0.0.1", "admin", None), second)
        self.assertIsNotNone(
            throttle.reserve(login_scopes("10.0.0.2", "admin", None), 3600)
        )

    def test_refused_attempt_takes_nothing(self):
        throttle = LoginThrottle()
        empty, other = ("a", "x", (1, 1)), ("b", "x", (1, 1))
        self.assertIsNotNone(throttle.reserve([empty], 0))
        self.assertIsNone(throttle.reserve([other, empty], 0))
        self.assertIsNotNone(throttle.reserve([other], 0))

    def test_own_login_does_not_reset_the_address(self):
        throttle = LoginThrottle()
        burst = LOGIN_LIMIT_ADDR[0]
        for i in range(burst - 1):
            throttle.reserve(login_scopes("10.0.0.1", f"user{i}", None), 0)
        charged = throttle.reserve(login_scopes("10.0.0.1", "own", None), 0)
        throttle.refund(charged)
        self.assertIsNotNone(throttle.reserve(login_scopes("10.0.0.1", "p", None), 0))
        self.assertIsNone(throttle.reserve(login_scopes("10.0.0.1", "q", None), 0))

    def test_full_table_still_limits_and_recovers(self):
        throttle = LoginThrottle(max_keys=10)
        limit = (1, 1)
        for i in range(10):
            self.assertIsNotNone(throttle.reserve([("addr", str(i), limit)], 0))
        # new keys now share a single bucket instead of going unlimited
        granted = [throttle.reserve([("addr", f"n{i}", limit)], 0) for i in range(50)]
        self.assertEqual(sum(g is not None for g in granted), 1)
        self.assertLessEqual(len(throttle._buckets), 11)
        # refilled buckets are dropped, so the table does not stay full
        self.assertIsNotNone(throttle.reserve([("addr", "late", limit)], 60))
        self.assertEqual(len(throttle._buckets), 1)

    def test_address_grouping(self):
        def addr(host):
            auth = SimpleNamespace(trusted_proxies=[])
            app = SimpleNamespace(frigate_config=SimpleNamespace(auth=auth))
            client = SimpleNamespace(host=host)
            return _throttle_addr(SimpleNamespace(client=client, headers={}, app=app))

        self.assertEqual(addr("2001:db8:1:2::1"), addr("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(addr("2001:db8:1:2::1"), addr("2001:db8:1:3::1"))
        self.assertEqual(addr("::ffff:192.0.2.1"), "192.0.2.1")
        self.assertNotEqual(addr("::ffff:192.0.2.1"), addr("::ffff:192.0.2.2"))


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
            codes = [self._login(client, "nope") for _ in range(7)]
        # the per-(address, user) cap is five a minute: five real refusals, then
        # the password is no longer even checked and the attempt is throttled
        self.assertEqual(codes[:5], [401] * 5)
        self.assertTrue(all(code == 429 for code in codes[5:]))

    def test_correct_password_is_refused_once_a_new_device_is_blocked(self):
        with AuthTestClient(self.app) as client:
            for _ in range(5):
                self._login(client, "nope")
            # over the limit: the correct password is not checked, so it too is
            # refused from this unknown device (this is the point of the fix)
            self.assertEqual(self._login(client, "correct-horse-battery"), 429)

    def test_correct_password_succeeds_when_not_blocked(self):
        with AuthTestClient(self.app) as client:
            self.assertEqual(self._login(client, "correct-horse-battery"), 200)

    def test_other_username_not_blocked_by_address_scope(self):
        User.insert(
            username="aman",
            password_hash=hash_password("another-good-secret", iterations=1000),
            role="admin",
            notification_tokens=[],
        ).execute()
        self.app.user_sessions["aman"] = ("admin", None)
        with AuthTestClient(self.app) as client:
            for _ in range(5):
                self._login(client, "nope")
            # admin is blocked on its own pair scope, but aman shares neither the
            # pair nor the user scope and the address scope is still well under
            self.assertEqual(self._login(client, "nope"), 429)
            code = client.post(
                "/login", json={"user": "aman", "password": "another-good-secret"}
            ).status_code
            self.assertEqual(code, 200)


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestKnownDeviceThrottle(BaseTestHttp):
    def setUp(self):
        super().setUp([User])
        self.app = super().create_app()
        self.password = "correct-horse-battery"
        User.insert(
            username="admin",
            password_hash=hash_password(self.password, iterations=1000),
            role="admin",
            notification_tokens=[],
        ).execute()
        self.app.user_sessions = {"admin": ("admin", None)}

    def tearDown(self):
        User.delete().execute()
        super().tearDown()

    def test_right_password_50th_try_refused_while_known_device_gets_in(self):
        with (
            AuthTestClient(self.app) as admin,
            AuthTestClient(self.app) as guesser,
        ):
            # the admin signs in once on their own browser and so earns a signed
            # known-device cookie (and that success clears the new-device scopes)
            first = admin.post(
                "/login", json={"user": "admin", "password": self.password}
            )
            self.assertEqual(first.status_code, 200)
            self.assertIsNotNone(admin.cookies.get(KNOWN_DEVICE_COOKIE))

            # a guesser on a brand-new device at the same address hammers away
            with patch(
                "frigate.api.auth.verify_password", side_effect=verify_password
            ) as check:
                for _ in range(49):
                    guesser.post("/login", json={"user": "admin", "password": "nope"})
            self.assertEqual(check.call_count, LOGIN_LIMIT_PAIR[0])

            # try number fifty, with the CORRECT password, is still refused from
            # the unknown device because it is over the limit
            fiftieth = guesser.post(
                "/login", json={"user": "admin", "password": self.password}
            )
            self.assertEqual(fiftieth.status_code, 429)

            # at the same moment the admin on the known device still gets in
            again = admin.post(
                "/login", json={"user": "admin", "password": self.password}
            )
            self.assertEqual(again.status_code, 200)

    def test_parallel_requests_do_not_slip_past(self):
        with (
            AuthTestClient(self.app) as client,
            patch(
                "frigate.api.auth.verify_password", side_effect=verify_password
            ) as check,
            ThreadPoolExecutor(20) as pool,
        ):
            codes = list(
                pool.map(
                    lambda _: (
                        client.post(
                            "/login", json={"user": "admin", "password": "nope"}
                        ).status_code
                    ),
                    range(40),
                )
            )
        self.assertEqual(check.call_count, LOGIN_LIMIT_PAIR[0])
        self.assertEqual(codes.count(429), 40 - LOGIN_LIMIT_PAIR[0])

    def test_known_device_cookie_alone_or_forged_gives_nothing(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/login", json={"user": "admin", "password": self.password}
            )
            cookies = response.headers.get_list("set-cookie")
            header = next(c for c in cookies if c.startswith(KNOWN_DEVICE_COOKIE))
            self.assertIn("httponly", header.lower())
            cookie = client.cookies.get(KNOWN_DEVICE_COOKIE).strip('"')
            user, device, sig = cookie.split(".")

            # it does not replace the password
            code = client.post(
                "/login", json={"user": "admin", "password": "nope"}
            ).status_code
            self.assertEqual(code, 401)

        for forged in (
            f"{user}.{'0' * 32}.{sig}",
            f"{user}.{device}.{'0' * 64}",
            f"{user}.{device}.\u00e9",
            "x.y.z",
            "...",
        ):
            self.app.login_throttle = LoginThrottle()
            with AuthTestClient(self.app) as client:
                headers = {"cookie": f"{KNOWN_DEVICE_COOKIE}={forged}".encode()}
                codes = [
                    client.post(
                        "/login",
                        json={"user": "admin", "password": "nope"},
                        headers=headers,
                    ).status_code
                    for _ in range(6)
                ]
            # still counted as a new device
            self.assertEqual(codes, [401] * 5 + [429], forged)

    def test_known_device_is_limited_too(self):
        with AuthTestClient(self.app) as client:
            client.post("/login", json={"user": "admin", "password": self.password})
            codes = [
                client.post(
                    "/login", json={"user": "admin", "password": "nope"}
                ).status_code
                for _ in range(11)
            ]
        self.assertEqual(codes, [401] * 10 + [429])

    def test_known_device_cookie_stops_working_after_password_change(self):
        with AuthTestClient(self.app) as admin:
            admin.post("/login", json={"user": "admin", "password": self.password})
            cookie = admin.cookies.get(KNOWN_DEVICE_COOKIE)
            self.assertIsNotNone(cookie)
            # the password changes, so the stored hash the cookie is bound to
            # changes and the cookie no longer selects the known-device scope
            User.update(
                password_hash=hash_password("a-brand-new-secret", iterations=1000)
            ).where(User.username == "admin").execute()

            # with the cookie no longer valid, this device is treated as new and
            # the per-(address, user) cap applies again
            codes = [
                admin.post(
                    "/login", json={"user": "admin", "password": "nope"}
                ).status_code
                for _ in range(7)
            ]
            self.assertEqual(codes[:5], [401] * 5)
            self.assertTrue(all(code == 429 for code in codes[5:]))


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestNoUserEnumeration(BaseTestHttp):
    def setUp(self):
        super().setUp([User])
        self.app = super().create_app()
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

    def test_same_reply_for_wrong_password_and_unknown_user(self):
        with AuthTestClient(self.app) as client:
            existing = client.post(
                "/login", json={"user": "admin", "password": "wrong-but-long"}
            )
            missing = client.post(
                "/login", json={"user": "ghost", "password": "wrong-but-long"}
            )
        self.assertEqual(existing.status_code, 401)
        self.assertEqual(missing.status_code, 401)
        # identical body, so the text does not reveal which usernames exist
        self.assertEqual(existing.json(), missing.json())

    def test_same_work_and_limit_for_wrong_password_and_unknown_user(self):
        results = {}
        for user in ("admin", "ghost"):
            self.app.login_throttle = LoginThrottle()
            with (
                AuthTestClient(self.app) as client,
                patch(
                    "frigate.api.auth.hash_password", side_effect=hash_password
                ) as hashed,
                patch("frigate.api.auth.failed_logins.record") as record,
            ):
                replies = [
                    client.post("/login", json={"user": user, "password": "nope"})
                    for _ in range(7)
                ]
            results[user] = (
                [(r.status_code, r.json()) for r in replies],
                hashed.call_count,
            )
            # refused tries are reported too, also when nothing was checked
            self.assertEqual(record.call_count, 7)
        self.assertEqual(results["admin"], results["ghost"])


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
            codes = [self._change(client, "wrong-old-secret") for _ in range(7)]
        self.assertEqual(codes[:5], [401] * 5)
        self.assertTrue(all(code == 429 for code in codes[5:]))

    def test_correct_current_password_refused_once_blocked(self):
        with AuthTestClient(self.app) as client:
            for _ in range(5):
                self._change(client, "wrong-old-secret")
            # over the limit, so the correct current password is not checked
            self.assertEqual(self._change(client, "aman-current-secret"), 429)

    def test_refused_changes_are_reported(self):
        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.auth.failed_logins.record") as record,
        ):
            for _ in range(7):
                self._change(client, "wrong-old-secret")
        self.assertEqual(record.call_count, 7)

    def test_change_keeps_the_browser_a_known_device(self):
        with AuthTestClient(self.app) as client:
            self.assertEqual(self._change(client, "aman-current-secret"), 200)
            for _ in range(6):
                self._change(client, "wrong-old-secret")
            # a new device would be out of tokens after five
            code = client.post(
                "/login", json={"user": "aman", "password": "Tr33house-Paprika!"}
            ).status_code
            self.assertEqual(code, 200)
