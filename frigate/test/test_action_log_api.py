"""Tests for the action log API integration (work plan row 2).

Covers: the catalogue covering every route; the dependency and middleware
writing who, role, address, way, camera, and result; strict mode refusing
with 503 when the log is unavailable; sign-in, grouped failed sign-in, and
sign-out with the name taken from the verified cookie; the database.path
refusal; and secrets never reaching the log file.
"""

import json
import sqlite3
import unittest
from unittest.mock import Mock

from fastapi.routing import _IncludedRouter

from frigate.action_log import ActionLogUnavailable
from frigate.action_log.catalogue import lookup
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import (
    AuthTestClient,
    BaseTestHttp,
)

ADMIN = {"remote-user": "admin", "remote-role": "admin"}
VIEWER = {"remote-user": "viewer", "remote-role": "viewer"}


def read_entries(action_log) -> list[dict]:
    """Read all entries of a log through a read-only connection."""
    conn = sqlite3.connect(f"file:{action_log._db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT actor_kind, actor, role, ip, via, action, phase, result, camera,"
        " object_id, request_id, details FROM action_log ORDER BY seq"
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


class TestCatalogueCoverage(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()

    def test_every_route_is_catalogued_or_explicitly_not_logged(self) -> None:
        missed = []

        def walk(routes) -> None:
            for route in routes:
                if isinstance(route, _IncludedRouter):
                    for candidate in route.effective_candidates():
                        walk([candidate.original_route])
                    continue
                methods = getattr(route, "methods", None)
                path = getattr(route, "path", None)
                if not methods or not path:
                    continue
                for method in methods:
                    try:
                        lookup(method, path)
                    except KeyError as err:
                        missed.append(str(err))

        walk(self.app.router.routes)
        self.assertEqual(missed, [])


class TestDependencyAndMiddleware(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app, raise_server_exceptions=False)
        self.action_log = self.app.action_log

    def test_config_set_writes_start_finish_and_camera_change(self) -> None:
        response = self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "skip_save": True,
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 5}}}},
            },
        )

        self.assertEqual(response.status_code, 200)
        entries = read_entries(self.action_log)

        starts = [e for e in entries if e["action"] == "config.change"]
        self.assertEqual([e["phase"] for e in starts], ["start", "finish"])
        self.assertTrue(all(e["result"] == "ok" for e in starts))
        self.assertEqual(starts[0]["request_id"], starts[1]["request_id"])
        self.assertEqual(starts[0]["actor"], "admin")
        self.assertEqual(starts[0]["role"], "admin")
        self.assertEqual(starts[0]["via"], "web")

        camera_changes = [e for e in entries if e["action"] == "camera.change"]
        self.assertEqual(len(camera_changes), 1)
        self.assertEqual(camera_changes[0]["camera"], "front_door")
        self.assertIn(
            "cameras.front_door.detect.fps",
            json.loads(camera_changes[0]["details"])["fields"],
        )

    def test_strict_route_refused_when_log_unavailable(self) -> None:
        self.app.action_log = ActionLogUnavailable()

        response = self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "skip_save": True,
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 3}}}},
            },
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.app.frigate_config.cameras["front_door"].detect.fps, 5)
        self.assertEqual(read_entries(self.action_log), [])

    def test_viewing_still_works_when_log_unavailable(self) -> None:
        self.app.action_log = ActionLogUnavailable()

        response = self.client.get("/config")

        self.assertEqual(response.status_code, 200)

    def test_mild_route_still_runs_when_log_unavailable(self) -> None:
        self.app.action_log = ActionLogUnavailable()

        response = self.client.get("/front_door/latest.jpg")

        self.assertIn(response.status_code, (200, 404, 500))

    def test_viewing_is_grouped(self) -> None:
        # a handled 400 keeps the response in the middleware, and grouping
        # still collapses the requests into one entry
        for _ in range(3):
            response = self.client.get("/preview/bogus/thumbnail.jpg")
            self.assertEqual(response.status_code, 400)

        entries = read_entries(self.action_log)
        views = [e for e in entries if e["action"] == "view.images"]
        self.assertEqual(len(views), 1)

    def test_probe_is_logged(self) -> None:
        self.client.get("/keyframe_analysis?camera=front_door")

        entries = read_entries(self.action_log)
        probes = [e for e in entries if e["action"] == "camera.probe"]
        self.assertEqual(len(probes), 1)

    def test_no_log_route_stays_silent(self) -> None:
        response = self.client.get("/labels")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(read_entries(self.action_log), [])


class TestAccessDenied(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app(enforce_default_admin=True)
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

    def test_denied_request_is_grouped(self) -> None:
        for _ in range(3):
            response = self.client.get("/users", headers=VIEWER)
            self.assertEqual(response.status_code, 403)

        entries = read_entries(self.action_log)
        denials = [e for e in entries if e["action"] == "access.denied"]
        self.assertEqual(len(denials), 1)
        self.assertEqual(denials[0]["result"], "denied")
        self.assertEqual(denials[0]["actor"], "viewer")

    def test_admin_request_writes_no_denial(self) -> None:
        response = self.client.get("/users")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read_entries(self.action_log), [])


class TestConfigDatabasePathRefusal(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

    def test_config_set_refuses_query_string_path_to_log(self) -> None:
        response = self.client.put(
            "/config/set?database.path=/config/action_log/action_log.db"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("action log", response.json()["detail"])

    def test_config_set_refuses_body_path_to_log(self) -> None:
        response = self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "skip_save": True,
                "config_data": {
                    "database": {"path": "/config/action_log/action_log.db"}
                },
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("action log", response.json()["detail"])

        entries = read_entries(self.action_log)
        denials = [e for e in entries if e["result"] == "denied"]
        self.assertEqual(len(denials), 1)

    def test_config_set_allows_other_database_path(self) -> None:
        response = self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "skip_save": True,
                "config_data": {"database": {"path": "/config/custom.db"}},
            },
        )

        self.assertNotEqual(response.status_code, 400)
        if response.status_code == 200:
            entries = read_entries(self.action_log)
            ok = [e for e in entries if e["action"] == "config.change"]
            self.assertTrue(all(e["result"] == "ok" for e in ok))

    def test_config_save_refuses_path_to_log(self) -> None:
        response = self.client.post(
            "/config/save",
            params={"save_option": "save"},
            content="database:\n  path: /config/action_log/action_log.db\n",
            headers={"content-type": "text/plain"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("action log", response.json()["message"])

        entries = read_entries(self.action_log)
        self.assertEqual([e["result"] for e in entries], ["ok", "denied"])


class TestAuthLogging(BaseTestHttp):
    PASSWORD = "correct horse battery staple"

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
        }
        self.app = super().create_app()

        from frigate.api.auth import hash_password
        from frigate.models import User

        User.insert(
            {
                User.username: "admin",
                User.role: "admin",
                User.password_hash: hash_password(self.PASSWORD),
            }
        ).execute()

        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

    def login(self, user: str, password: str):
        return self.client.post("/login", json={"user": user, "password": password})

    def test_successful_login_is_logged(self) -> None:
        response = self.login("admin", self.PASSWORD)
        self.assertEqual(response.status_code, 200)

        entries = read_entries(self.action_log)
        logins = [e for e in entries if e["action"] == "auth.login"]
        self.assertEqual(len(logins), 1)
        self.assertEqual(logins[0]["actor"], "admin")
        self.assertEqual(logins[0]["role"], "admin")
        self.assertEqual(logins[0]["result"], "ok")

    def test_failed_logins_are_grouped(self) -> None:
        for _ in range(7):
            response = self.login("admin", "wrong password")
            self.assertEqual(response.status_code, 401)

        entries = read_entries(self.action_log)
        failures = [e for e in entries if e["action"] == "auth.login_failed"]
        # five individual entries, then one summary with the count
        self.assertEqual(len(failures), 6)

        individuals = [f for f in failures if "attempts" not in f["details"]]
        summaries = [f for f in failures if "attempts" in f["details"]]
        self.assertEqual(len(individuals), 5)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(json.loads(summaries[0]["details"])["attempts"], 6)
        self.assertTrue(all(f["actor"] == "admin" for f in failures))
        self.assertTrue(all(f["result"] == "denied" for f in failures))

    def test_unknown_username_is_not_stored(self) -> None:
        response = self.login("not_a_user", "whatever")
        self.assertEqual(response.status_code, 401)

        entries = read_entries(self.action_log)
        failures = [e for e in entries if e["action"] == "auth.login_failed"]
        self.assertEqual(len(failures), 1)
        self.assertIsNone(failures[0]["actor"])

    def test_logout_uses_verified_cookie_not_header(self) -> None:
        self.assertEqual(self.login("admin", self.PASSWORD).status_code, 200)

        spoofed = {**ADMIN, "remote-user": "mallory"}
        response = self.client.get("/logout", headers=spoofed, follow_redirects=False)
        self.assertEqual(response.status_code, 303)

        entries = read_entries(self.action_log)
        logouts = [e for e in entries if e["action"] == "auth.logout"]
        self.assertEqual(len(logouts), 1)
        self.assertEqual(logouts[0]["actor"], "admin")

    def test_logout_without_cookie_is_denied_and_nameless(self) -> None:
        response = self.client.get("/logout", follow_redirects=False)
        self.assertEqual(response.status_code, 303)

        entries = read_entries(self.action_log)
        logouts = [e for e in entries if e["action"] == "auth.logout"]
        self.assertEqual(len(logouts), 1)
        self.assertIsNone(logouts[0]["actor"])
        self.assertEqual(logouts[0]["result"], "denied")

    def test_user_name_length_is_limited(self) -> None:
        # M4: without a limit, two names that differ after character 100
        # become the same person in the log
        self.app.config_publisher = Mock()

        long_name = "a" * 101
        response = self.client.post(
            "/users",
            json={
                "username": long_name,
                "password": "a very long passphrase",
                "role": "viewer",
            },
        )
        self.assertEqual(response.status_code, 400)

        ok = self.client.post(
            "/users",
            json={
                "username": "a" * 100,
                "password": "a very long passphrase",
                "role": "viewer",
            },
        )
        self.assertEqual(ok.status_code, 200)

    def test_passwords_and_unknown_names_are_not_in_the_log_file(self) -> None:
        self.login("admin", self.PASSWORD)
        self.login("admin", "wrong password")
        self.login("typed_password_as_name", "second guess")

        with open(self.action_log._db_path, "rb") as log_file:
            content = log_file.read()

        self.assertNotIn(self.PASSWORD.encode(), content)
        self.assertNotIn(b"wrong password", content)
        self.assertNotIn(b"typed_password_as_name", content)
        self.assertNotIn(b"second guess", content)


if __name__ == "__main__":
    unittest.main()
