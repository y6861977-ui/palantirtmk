"""Sign-in and sign-out while the action log cannot be written."""

import os
import sqlite3
import tempfile
import time
from unittest.mock import patch

from frigate.action_log.service import ActionLogService
from frigate.api.auth import hash_password
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient
from frigate.test.http_api.test_http_auth_sessions import PASSWORD, SessionTestCase
from frigate.test.test_action_log_api import read_entries


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestSignInDuringAnOutage(SessionTestCase):
    def setUp(self) -> None:
        super().setUp()
        User.update(password_hash=hash_password(PASSWORD, iterations=1000)).execute()
        for module in ("service", "storage"):
            patcher = patch(f"frigate.action_log.{module}.BUSY_TIMEOUT_SECONDS", 0.3)
            patcher.start()
            self.addCleanup(patcher.stop)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = ActionLogService(f"{folder.name}/log/log.db", f"{folder.name}/head")
        self.addCleanup(self.log.close)
        self.log.begin()
        self.wait_for(
            lambda: self.log.available and not self.log.health().waiting_entries
        )
        self.lock = sqlite3.connect(
            f"{folder.name}/log/log.db", isolation_level=None, check_same_thread=False
        )
        self.addCleanup(self.lock.close)

    def wait_for(self, condition) -> None:
        deadline = time.monotonic() + 30
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def test_everything_works_and_is_recorded_later(self) -> None:
        app = self._create_app()
        app.action_log = self.log
        self.lock.execute("BEGIN IMMEDIATE")

        with AuthTestClient(app) as client:

            def login(password: str) -> int:
                body = {"user": "admin", "password": password}
                return client.post("/login", json=body).status_code

            self.assertEqual(login(PASSWORD), 200)
            token = client.cookies["frigate_token"]
            self.assertEqual(self._auth(client, token).status_code, 202)

            # sign-out ends the session at once, also a copy of the cookie
            client.cookies.set("frigate_token", token)
            answer = client.get("/logout", follow_redirects=False)
            self.assertEqual(answer.status_code, 303)
            client.cookies.clear()
            self.assertEqual(self._auth(client, token).status_code, 401)

            # the limit goes on, and needs no answer of the log
            started = time.monotonic()
            answers = [login("wrong") for _ in range(8)]
            self.assertEqual(answers, [401] * 5 + [429] * 3)
            self.assertLess(time.monotonic() - started, 3)
            self.wait_for(lambda: not self.log.writable)

            self.lock.execute("ROLLBACK")
            self.wait_for(lambda: self.log.writable)

        entries = [
            (entry["action"], entry["actor"], entry["result"])
            for entry in read_entries(self.log)
            if entry["action"].startswith("auth.")
        ]
        self.assertEqual(
            entries[:2],
            [("auth.login", "admin", "ok"), ("auth.logout", "admin", "ok")],
        )
        # five one by one, one summary, and the final count at the end
        self.assertEqual(entries[2:8], [("auth.login_failed", "admin", "denied")] * 6)

        # a restart keeps the sign-out
        with AuthTestClient(self._create_app()) as client:
            self.assertEqual(self._auth(client, token).status_code, 401)
