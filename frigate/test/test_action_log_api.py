"""Tests for the action log API integration (work plan row 2).

Covers: the catalogue covering every route; the dependency and middleware
writing who, role, address, way, camera, and result; strict mode refusing
with 503 when the log is unavailable; sign-in, grouped failed sign-in, and
sign-out with the name taken from the verified cookie; the database.path
refusal; and secrets never reaching the log file.
"""

import json
import os
import sqlite3
import unittest
from unittest.mock import Mock, patch

from fastapi.routing import _IncludedRouter

from frigate.action_log import ActionLogUnavailable
from frigate.action_log.catalogue import lookup
from frigate.const import CACHE_DIR
from frigate.models import Event, Recordings, ReviewSegment, Timeline, User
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
        " object_id, request_id, details, range_start, range_end"
        " FROM action_log ORDER BY seq"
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
        # a successful view opens one group: three requests, one start entry
        os.makedirs(os.path.join(CACHE_DIR, "preview_frames"), exist_ok=True)
        for _ in range(3):
            response = self.client.get("/preview/front_door/start/1/end/2/frames")
            self.assertEqual(response.status_code, 200)

        entries = read_entries(self.action_log)
        views = [e for e in entries if e["action"] == "view.images"]
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["phase"], "start")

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

        # entries can still live in the -wal, so scan every file of the log
        content = b""
        for suffix in ("", "-wal", "-shm"):
            path = self.action_log._db_path + suffix
            if os.path.exists(path):
                with open(path, "rb") as log_file:
                    content += log_file.read()

        # sanity: the log really contains the login events being scanned
        self.assertIn(b"auth.login_failed", content)

        self.assertNotIn(self.PASSWORD.encode(), content)
        self.assertNotIn(b"wrong password", content)
        self.assertNotIn(b"typed_password_as_name", content)
        self.assertNotIn(b"second guess", content)


class TestReviewFindings(BaseTestHttp):
    """One test per must-fix point from the part 2 review."""

    PASSWORD = "correct horse battery staple"

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment, User, Timeline])
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
        }

        from frigate.api.auth import hash_password

        User.insert(
            {
                User.username: "admin",
                User.role: "admin",
                User.password_hash: hash_password(self.PASSWORD),
            }
        ).execute()

        self.app = super().create_app(enforce_default_admin=True)
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app, raise_server_exceptions=False)
        self.action_log = self.app.action_log

    def entries(self, action: str) -> list[dict]:
        return [e for e in read_entries(self.action_log) if e["action"] == action]

    def test_finish_written_when_handler_raises(self) -> None:
        self.insert_mock_event("e1")
        with patch(
            "frigate.api.event.delete_single_event",
            side_effect=RuntimeError("boom"),
        ):
            response = self.client.delete("/events/e1")
        self.assertEqual(response.status_code, 500)

        entries = self.entries("event.delete")
        self.assertEqual(
            [(e["phase"], e["result"]) for e in entries],
            [("start", "ok"), ("finish", "error")],
        )

    def test_view_that_raises_opens_no_group(self) -> None:
        # part 4: only views that actually answered open a group, so a
        # raising handler cannot swallow the views that follow
        self.client.get("/front_door/latest.jpg")

        views = self.entries("view.live")
        self.assertEqual(views, [])

    def test_address_from_last_forwarded_entry_and_garbage_rejected(self) -> None:
        self.client.get(
            "/keyframe_analysis?camera=x",
            headers={"x-forwarded-for": "6.6.6.6, 10.0.0.9"},
        )
        self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "skip_save": True,
                "config_data": {"ui": {"order": 1}},
            },
            headers={"x-forwarded-for": "totally-not-an-ip"},
        )

        probes = self.entries("camera.probe")
        changes = self.entries("config.change")
        self.assertEqual(probes[0]["ip"], "10.0.0.9")
        self.assertEqual(changes[0]["ip"], "testclient")
        self.assertEqual(changes[1]["ip"], "testclient")

    def test_forged_remote_user_on_login_not_a_denial(self) -> None:
        self.client.post(
            "/login",
            json={"user": "zz", "password": "x"},
            headers={"remote-user": "director", "remote-role": "admin"},
        )

        self.assertEqual(len(self.entries("auth.login_failed")), 1)
        self.assertEqual(self.entries("access.denied"), [])

    def test_error_view_does_not_swallow_success(self) -> None:
        # a failed view writes nothing and opens no group: the successful
        # view after it still gets its entry
        first = self.client.get("/preview/bogus/thumbnail.jpg")
        self.assertEqual(first.status_code, 400)
        os.makedirs(os.path.join(CACHE_DIR, "preview_frames"), exist_ok=True)
        for _ in range(3):
            response = self.client.get("/preview/front_door/start/1/end/2/frames")
            self.assertEqual(response.status_code, 200)

        views = self.entries("view.images")
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["result"], "ok")

    def test_denied_requests_carry_the_resource(self) -> None:
        viewer = {"remote-user": "bob", "remote-role": "viewer"}
        self.assertEqual(
            self.client.get("/logs/frigate", headers=viewer).status_code, 403
        )
        self.assertEqual(
            self.client.get("/config/raw", headers=viewer).status_code, 403
        )

        denials = self.entries("access.denied")
        resources = {json.loads(d["details"])["resource"] for d in denials}
        self.assertEqual(resources, {"/logs/{service}", "/config/raw"})

    def test_refused_strict_action_recorded_as_that_action(self) -> None:
        viewer = {"remote-user": "bob", "remote-role": "viewer"}
        response = self.client.delete("/cameras/front_door", headers=viewer)
        self.assertEqual(response.status_code, 403)

        changes = self.entries("camera.delete")
        self.assertEqual(
            [(c["phase"], c["result"]) for c in changes],
            [("start", "ok"), ("finish", "denied")],
        )

    def test_camera_change_only_when_applied(self) -> None:
        import tempfile

        import ruamel.yaml

        config_dir = tempfile.mkdtemp()
        config_path = os.path.join(config_dir, "config.yml")
        with open(config_path, "w") as config_file:
            ruamel.yaml.YAML().dump(self.minimal_config, config_file)

        from unittest.mock import patch as mock_patch

        file_patch = mock_patch(
            "frigate.api.app.find_config_file", return_value=config_path
        )
        file_patch.start()
        self.addCleanup(file_patch.stop)

        # an invalid value: no camera.change may claim success
        self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "config_data": {"cameras": {"front_door": {"detect": {"fps": "no"}}}},
            },
        )
        self.assertEqual(self.entries("camera.change"), [])

        # a query-parameter change that applies: camera.change with the result
        response = self.client.put(
            "/config/set?cameras.front_door.detect.fps=5",
            json={"requires_restart": 0},
        )
        self.assertEqual(response.status_code, 200)

        changes = self.entries("camera.change")
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["result"], "ok")
        self.assertIn(
            "cameras.front_door.detect.fps",
            json.loads(changes[0]["details"])["fields"],
        )

    def test_database_path_bypasses_refused(self) -> None:
        import urllib.parse

        literal = urllib.parse.quote("{'path': '/config/action_log/action_log.db'}")
        response = self.client.put(
            f"/config/set?database={literal}", json={"requires_restart": 0}
        )
        self.assertEqual(response.status_code, 400)

        response = self.client.put(
            "/config/set",
            json={
                "requires_restart": 0,
                "config_data": {
                    "database": {"path": "/config/action_log/action_log.db-wal"}
                },
            },
        )
        self.assertEqual(response.status_code, 400)

        response = self.client.post(
            "/config/save",
            params={"save_option": "save"},
            content="database:\n  path: /config/action_log/action_log.db\n",
            headers={"content-type": "text/plain"},
        )
        self.assertEqual(response.status_code, 400)

    def test_entries_say_what_was_done(self) -> None:
        response = self.client.post(
            "/users",
            json={"username": "eve", "password": "Sup3rS3cretPw!!", "role": "viewer"},
        )
        self.assertEqual(response.status_code, 200)

        created = self.entries("user.create")
        self.assertEqual(
            json.loads(created[0]["details"]), {"user": "eve", "role": "viewer"}
        )

        response = self.client.put("/users/eve/role", json={"role": "admin"})
        self.assertEqual(response.status_code, 200)
        role = self.entries("user.role")
        self.assertEqual(json.loads(role[0]["details"]), {"role": "admin"})

    def test_bulk_delete_records_ids_and_cameras(self) -> None:
        self.insert_mock_event("a1")
        self.insert_mock_event("a2")
        response = self.client.request(
            "DELETE", "/events/", json={"event_ids": ["a1", "a2"]}
        )
        self.assertEqual(response.status_code, 200)

        deletes = self.entries("event.delete")
        self.assertEqual(len(deletes), 2)
        start_details = json.loads(deletes[0]["details"])
        self.assertEqual(start_details["total"], 2)
        self.assertEqual(sorted(start_details["ids"]), ["a1", "a2"])
        finish_details = json.loads(deletes[1]["details"])
        self.assertEqual(finish_details["deleted"], 2)
        self.assertEqual(finish_details["cameras"], ["front_door"])

    def test_nameless_logouts_are_grouped(self) -> None:
        for _ in range(50):
            self.client.cookies.clear()
            self.client.get("/logout")

        logouts = self.entries("auth.logout")
        self.assertEqual(len(logouts), 1)
        self.assertEqual(logouts[0]["result"], "denied")

    def test_failed_login_summary_gets_the_final_count(self) -> None:
        import time as time_module

        from frigate.action_log import api as action_log_api

        real_monotonic = time_module.monotonic

        class FakeTime:
            def __init__(self) -> None:
                self.now = real_monotonic()

            def monotonic(self) -> float:
                return self.now

        fake = FakeTime()
        with patch.object(action_log_api.time, "monotonic", fake.monotonic):
            for _ in range(7):
                self.client.post("/login", json={"user": "zz", "password": "x"})
            # the window closes with the next failure
            fake.now += 700
            self.client.post("/login", json={"user": "zz", "password": "x"})

        failures = self.entries("auth.login_failed")
        summaries = [f for f in failures if "attempts" in (f["details"] or "")]
        self.assertEqual(len(summaries), 2)
        self.assertEqual(json.loads(summaries[0]["details"])["attempts"], 6)
        self.assertEqual(json.loads(summaries[1]["details"])["attempts"], 7)

    def test_raw_settings_open_recorded_without_contents(self) -> None:
        self.client.get("/config/raw")

        reads = self.entries("config.read")
        self.assertEqual(len(reads), 1)

        content = b""
        for suffix in ("", "-wal"):
            path = self.action_log._db_path + suffix
            if os.path.exists(path):
                with open(path, "rb") as log_file:
                    content += log_file.read()
        # the raw config contains the camera stream address; it must not
        # be copied into the log
        self.assertNotIn(b"rtsp://", content)

    def test_restart_recorded_before_the_call(self) -> None:
        with patch("frigate.api.app.restart_frigate"):
            response = self.client.post("/restart")
        self.assertEqual(response.status_code, 200)

        restarts = self.entries("system.restart")
        self.assertEqual(len(restarts), 1)
        self.assertEqual(restarts[0]["result"], "ok")


if __name__ == "__main__":
    unittest.main()
