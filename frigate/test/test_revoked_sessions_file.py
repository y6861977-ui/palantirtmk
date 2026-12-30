"""The file that keeps sign-outs when the disk is full."""

import errno
import os
import stat
import tempfile
import time
import unittest
from functools import partial
from unittest.mock import patch

from frigate.api.fastapi_app import create_fastapi_app
from frigate.api.revoked_sessions import SLOT_BYTES, RevokedSessionsFile
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.models import RevokedToken
from frigate.test.http_api.base_http_test import AuthTestClient
from frigate.test.http_api.test_http_auth_sessions import SessionTestCase

LATER = int(time.time()) + 86400


class TestFile(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "revoked")

    def file(self, slots: int = 4) -> RevokedSessionsFile:
        return RevokedSessionsFile(self.path, slots)

    def test_survives_a_restart_without_new_space(self) -> None:
        file = self.file()
        self.assertEqual(file.open(), {})
        before = os.stat(self.path)
        self.assertEqual(before.st_size, 4 * SLOT_BYTES)
        self.assertEqual(stat.S_IMODE(before.st_mode), 0o600)
        self.assertTrue(file.add("a", LATER))
        self.assertTrue(file.add("b", LATER))
        self.assertTrue(file.add("a", LATER + 5))
        self.assertEqual(self.file().open(), {"a": LATER + 5, "b": LATER})
        after = os.stat(self.path)
        self.assertEqual(
            (after.st_size, after.st_blocks), (before.st_size, before.st_blocks)
        )

    def test_old_ones_make_room(self) -> None:
        file = self.file()
        file.open()
        file.add("old", int(time.time()) - 1)
        for number in range(4):
            self.assertTrue(file.add(f"s{number}", LATER + number))
        self.assertEqual(set(self.file().open()), {"s0", "s1", "s2", "s3"})
        # full: the one that ends first goes
        file.add("s4", LATER + 9)
        self.assertEqual(set(self.file().open()), {"s1", "s2", "s3", "s4"})

    def test_damage_costs_one_slot(self) -> None:
        file = self.file()
        file.open()
        file.add("a", LATER)
        file.add("b", LATER)
        with open(self.path, "r+b") as raw:
            raw.seek(40)
            raw.write(b"XX")
        self.assertEqual(self.file().open(), {"b": LATER})

    def test_an_existing_file_is_secured_and_cut(self) -> None:
        file = self.file()
        file.open()
        file.add("a", LATER)
        os.chmod(self.path, 0o644)
        os.truncate(self.path, 1 << 30)
        self.assertEqual(self.file().open(), {"a": LATER})
        after = os.stat(self.path)
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o600)
        self.assertEqual(after.st_size, 4 * SLOT_BYTES)

    def test_a_file_that_cannot_be_secured_keeps_its_sign_outs(self) -> None:
        file = self.file()
        file.open()
        file.add("a", LATER)
        with patch("os.fchmod", side_effect=PermissionError):
            self.assertEqual(self.file().open(), {"a": LATER})

    def test_never_raises(self) -> None:
        os.symlink("/dev/null", self.path)
        file = self.file()
        self.assertEqual(file.open(), {})
        self.assertFalse(file.add("a", LATER))
        self.assertFalse(file.add("x" * 200, LATER))


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestSignOutOnAFullDisk(SessionTestCase):
    def test_stays_signed_out_after_a_restart(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "revoked")

        def app():
            file = RevokedSessionsFile(path)
            with patch(
                "frigate.test.http_api.test_http_auth_sessions.create_fastapi_app",
                partial(create_fastapi_app, revoked_sessions_file=file),
            ):
                return self._create_app()

        first = app()
        token = self._token(first)
        full = OSError(errno.ENOSPC, "No space left on device")
        with (
            AuthTestClient(first) as client,
            patch.object(RevokedToken, "insert", side_effect=full),
        ):
            self.assertEqual(self._auth(client, token).status_code, 202)
            client.cookies.set("frigate_token", token)
            client.get("/logout", follow_redirects=False)
            client.cookies.clear()
            self.assertEqual(self._auth(client, token).status_code, 401)
        self.assertEqual(RevokedToken.select().count(), 0)

        with AuthTestClient(app()) as client:
            self.assertEqual(self._auth(client, token).status_code, 401)
        # the database has it again
        self.assertEqual(RevokedToken.select().count(), 1)


if __name__ == "__main__":
    unittest.main()
