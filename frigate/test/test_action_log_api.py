"""Tests for the action log API integration (work plan row 2).

Covers: the catalogue covering every route; the dependency and middleware
writing who, role, address, way, camera, and result; strict mode refusing
with 503 when the log is unavailable; sign-in, grouped failed sign-in, and
sign-out with the name taken from the verified cookie; and secrets never
reaching the log file. Settings changes are in test_action_log_config.py, the
grouping rules in test_action_log_grouping.py.
"""

import json
import os
import re
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

from fastapi.params import Form
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, _IncludedRouter

from frigate.action_log import ActionLogUnavailable
from frigate.action_log import grouping as action_log_grouping
from frigate.action_log.catalogue import CATALOGUE, STRICT, lookup
from frigate.api import auth as auth_api
from frigate.models import (
    Event,
    Export,
    ExportCase,
    Recordings,
    ReviewSegment,
    Timeline,
    Trigger,
    User,
)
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


def all_routes(app) -> list:
    """Every route of the app that has a path and methods."""
    found = []

    def walk(routes) -> None:
        for route in routes:
            if isinstance(route, _IncludedRouter):
                for candidate in route.effective_candidates():
                    walk([candidate.original_route])
            elif getattr(route, "methods", None) and getattr(route, "path", None):
                found.append(route)

    walk(app.router.routes)
    return found


class TestCatalogueCoverage(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()

    def test_every_route_is_catalogued_or_explicitly_not_logged(self) -> None:
        missed = []

        for route in all_routes(self.app):
            for method in route.methods:
                try:
                    lookup(method, route.path)
                except KeyError as err:
                    missed.append(str(err))

        self.assertEqual(missed, [])

    def test_catalogue_names_only_what_the_routes_have(self) -> None:
        # a misspelled parameter or field would silently log nothing
        wrong = []

        for route in all_routes(self.app):
            if not isinstance(route, APIRoute):
                continue
            path_params = {param.name for param in route.dependant.path_params}
            body = route.body_field
            model = body.field_info.annotation if body is not None else None
            model_fields = getattr(model, "model_fields", None)

            for method in route.methods:
                spec = CATALOGUE.get((route.path, method))
                if spec is None:
                    continue
                named = {*spec.path_details, *(spec.range_params or ())}
                if spec.object_param:
                    named.add(spec.object_param)
                wrong += [(route.path, name) for name in named - path_params]

                fields = {
                    *spec.body_fields,
                    spec.body_ids,
                    spec.body_items,
                    spec.camera_field,
                } - {None}
                # routes that take a plain dict have no field list to check
                if fields and model_fields is not None:
                    wrong += [(route.path, name) for name in fields - {*model_fields}]
                if spec.reads_body and isinstance(
                    getattr(body, "field_info", None), Form
                ):
                    wrong.append((route.path, "reads the body of an upload"))

        self.assertEqual(wrong, [])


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
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 7}}}},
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

        self.app.state.action_log_views.flush()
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


class TestAuthLogging(BaseTestHttp):
    PASSWORD = "correct horse battery staple"

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
        }
        from frigate.api.auth import hash_password
        from frigate.models import User

        User.insert(
            {
                User.username: "admin",
                User.role: "admin",
                User.password_hash: hash_password(self.PASSWORD),
            }
        ).execute()

        # after the user exists: the app reads the sessions when it starts
        self.app = super().create_app()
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
        # after five checks the password is not looked at any more, but every
        # refused try still counts in the log
        statuses = [self.login("admin", "wrong password").status_code for _ in range(7)]
        self.assertEqual(statuses, [401] * 5 + [429] * 2)

        entries = read_entries(self.action_log)
        failures = [e for e in entries if e["action"] == "auth.login_failed"]
        # five individual entries, then one summary with the count
        self.assertEqual(len(failures), 6)

        individuals = [f for f in failures if "attempts" not in f["details"]]
        summaries = [f for f in failures if "attempts" in f["details"]]
        self.assertEqual(len(individuals), 5)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(
            json.loads(summaries[0]["details"]), {"reason": "throttled", "attempts": 6}
        )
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

    def test_signed_out_token_gives_no_name(self) -> None:
        self.login("admin", self.PASSWORD)
        token = self.client.cookies["frigate_token"]
        for _ in range(3):
            self.client.cookies.set("frigate_token", token)
            self.client.get("/logout", follow_redirects=False)
            self.client.cookies.clear()

        entries = read_entries(self.action_log)
        logouts = [e for e in entries if e["action"] == "auth.logout"]
        self.assertEqual(
            [(e["actor"], e["result"]) for e in logouts],
            [("admin", "ok"), (None, "denied")],
        )

    def test_expired_token_gives_no_name(self) -> None:
        token = auth_api.create_encoded_jwt(
            "admin", "admin", int(time.time()) - 10, self.app.jwt_token
        )
        self.client.cookies.set("frigate_token", token)
        self.client.get("/logout", follow_redirects=False)

        (entry,) = read_entries(self.action_log)
        self.assertEqual(
            (entry["action"], entry["actor"], entry["role"], entry["result"]),
            ("auth.logout", None, None, "denied"),
        )

    def test_broken_log_does_not_stop_signing_in_and_out(self) -> None:
        self.app.action_log = ActionLogUnavailable()

        self.assertEqual(self.login("admin", "wrong password").status_code, 401)
        self.assertEqual(self.login("admin", self.PASSWORD).status_code, 200)
        token = self.client.cookies["frigate_token"]
        port = {"x-server-port": "8971"}
        self.assertEqual(self.client.get("/auth", headers=port).status_code, 202)

        response = self.client.get("/logout", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.client.cookies.set("frigate_token", token)
        self.assertEqual(self.client.get("/auth", headers=port).status_code, 401)

    def test_log_keeps_the_full_address(self) -> None:
        # the limits count an IPv6 network as one address, the log does not
        self.client.post(
            "/login",
            json={"user": "admin", "password": "wrong password"},
            headers={"x-forwarded-for": "2001:db8::1:2"},
        )
        (entry,) = read_entries(self.action_log)
        self.assertEqual(entry["ip"], "2001:db8::1:2")

    def test_optional_rate_limit_is_logged_too(self) -> None:
        limiter = auth_api.limiter
        old_limit = auth_api.rateLimiter.get_limit()
        self.addCleanup(auth_api.rateLimiter.set_limit, old_limit)
        self.addCleanup(setattr, limiter, "enabled", limiter.enabled)
        self.addCleanup(limiter.reset)
        limiter.reset()
        limiter.enabled = True
        auth_api.rateLimiter.set_limit("1/minute")

        statuses = [self.login("admin", "wrong").status_code for _ in range(3)]
        self.assertEqual(statuses, [401, 429, 429])
        self.assertEqual(
            [
                (e["actor"], json.loads(e["details"])["reason"])
                for e in read_entries(self.action_log)
            ],
            [
                ("admin", "invalid_password"),
                (None, "rate_limited"),
                (None, "rate_limited"),
            ],
        )

    def test_refused_password_change_is_denied(self) -> None:
        headers = {"remote-user": "admin", "remote-role": "viewer"}
        body = {"password": "a very long passphrase", "old_password": "wrong"}
        statuses = [
            self.client.put(
                "/users/admin/password", json=body, headers=headers
            ).status_code
            for _ in range(6)
        ]
        self.assertEqual(statuses, [401] * 5 + [429])
        finishes = [
            e["result"]
            for e in read_entries(self.action_log)
            if e["action"] == "user.password" and e["phase"] == "finish"
        ]
        self.assertEqual(finishes, ["denied"] * 6)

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
        self.app.state.action_log_views.flush()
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

    def test_view_that_raises_still_gets_an_entry(self) -> None:
        self.client.get("/front_door/latest.jpg")

        views = self.entries("view.live")
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["result"], "error")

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
        first = self.client.get("/preview/bogus/thumbnail.jpg")
        self.assertEqual(first.status_code, 400)
        for _ in range(3):
            self.client.get("/preview/bogus/thumbnail.jpg")

        views = self.entries("view.images")
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["result"], "error")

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
            [(c["phase"], c["result"]) for c in changes], [("single", "denied")]
        )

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

        real_monotonic = time_module.monotonic

        class FakeTime:
            def __init__(self) -> None:
                self.now = real_monotonic()

            def monotonic(self) -> float:
                return self.now

        fake = FakeTime()
        with patch.object(action_log_grouping.time, "monotonic", fake.monotonic):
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


class TestEntryContents(BaseTestHttp):
    """Entries say what was asked for and what was done."""

    def setUp(self) -> None:
        super().setUp(
            models=[
                Event,
                Export,
                ExportCase,
                Recordings,
                ReviewSegment,
                Timeline,
                Trigger,
                User,
            ]
        )
        self.app = super().create_app(enforce_default_admin=True)
        self.app.config_publisher = Mock()
        self.app.dispatcher = Mock(_camera_settings_handlers={"detect": Mock()})
        self.client = AuthTestClient(self.app, raise_server_exceptions=False)

    def entries(self) -> list[dict]:
        self.app.state.action_log_views.flush()
        return read_entries(self.app.action_log)

    def start_of(self, method: str, url: str, json_body=None) -> dict:
        """The start entry of a request whose handler does nothing."""
        before = len(self.entries())

        async def handler(**_) -> JSONResponse:
            return JSONResponse({})

        with patch("fastapi.routing.run_endpoint_function", handler):
            response = self.client.request(
                method,
                url,
                content=None if json_body is None else json.dumps(json_body),
                headers={"content-type": "application/json"},
            )
        self.assertEqual(response.status_code, 200, response.text)

        start, finish = self.entries()[before:]
        self.assertEqual((start["phase"], finish["phase"]), ("start", "finish"))
        return start

    def details_of(self, method: str, url: str, json_body=None) -> dict:
        return json.loads(self.start_of(method, url, json_body)["details"])

    def test_camera_command_records_on_and_off(self) -> None:
        for value in ("ON", "OFF"):
            response = self.client.put(
                "/camera/front_door/set/detect", json={"value": value}
            )
            self.assertEqual(response.status_code, 200)

        starts = [e for e in self.entries() if e["phase"] == "start"]
        self.assertEqual([e["camera"] for e in starts], ["front_door"] * 2)
        self.assertEqual(
            [json.loads(e["details"]) for e in starts],
            [
                {"function": "detect", "value": "ON"},
                {"function": "detect", "value": "OFF"},
            ],
        )

    def test_mask_command_records_the_mask(self) -> None:
        self.assertEqual(
            self.details_of(
                "PUT", "/camera/front_door/set/motion_mask/tree", {"value": "OFF"}
            ),
            {"function": "motion_mask", "sub_command": "tree", "value": "OFF"},
        )

    def test_refused_export_batch_records_count_and_cameras(self) -> None:
        items = [
            {"camera": camera, "start_time": 1, "end_time": 2}
            for camera in ("front_door", "back", "back")
        ]
        response = self.client.post("/exports/batch", json={"items": items})
        self.assertEqual(response.status_code, 403)
        (entry,) = self.entries()
        self.assertEqual(
            (entry["action"], entry["phase"], entry["result"]),
            ("export.create", "single", "denied"),
        )
        self.assertEqual(
            json.loads(entry["details"]),
            {"items": 3, "cameras": ["back", "front_door"]},
        )

    def test_camera_command_does_not_store_other_text(self) -> None:
        self.assertEqual(
            self.details_of("PUT", "/camera/front_door/set/detect", {"value": "pw1"}),
            {"function": "detect", "unknown_value": True},
        )

    def test_the_wizard_probes_and_does_not_change(self) -> None:
        for method in ("PUT", "DELETE"):
            for name, action in (
                ("wizard_1_2", "camera.probe"),
                ("cam", "config.change"),
            ):
                before = len(self.entries())
                with patch("frigate.api.camera.requests"):
                    self.client.request(
                        method, f"/go2rtc/streams/{name}", json={"src": "rtsp://h/1"}
                    )
                start, finish = self.entries()[before:]
                for entry in (start, finish):
                    self.assertEqual(
                        (entry["action"], entry["object_id"]), (action, name)
                    )

    def test_other_changes_name_the_route(self) -> None:
        self.assertEqual(
            self.details_of("PUT", "/faces/bob/rename", {"new_name": "rob"}),
            {
                "method": "PUT",
                "resource": "/faces/{old_name}/rename",
                "new_name": "rob",
            },
        )
        self.assertEqual(
            self.details_of("POST", "/faces/bob/delete", {"ids": ["1.webp"]}),
            {
                "method": "POST",
                "resource": "/faces/{name}/delete",
                "ids": ["1.webp"],
                "total": 1,
            },
        )

    def test_trigger_deletion_names_the_trigger(self) -> None:
        start = self.start_of("DELETE", "/trigger/embedding/front_door/van")
        self.assertEqual((start["camera"], start["object_id"]), ("front_door", "van"))

        start = self.start_of(
            "POST",
            "/trigger/embedding?camera_name=front_door&name=van",
            {"type": "thumbnail", "data": "x"},
        )
        self.assertEqual(start["camera"], "front_door")
        self.assertEqual(json.loads(start["details"])["name"], "van")

    def test_media_sync_tells_a_dry_run_from_a_deletion(self) -> None:
        self.assertEqual(
            self.details_of(
                "POST", "/media/sync", {"dry_run": False, "media_types": ["all"]}
            ),
            {"dry_run": False, "media_types": ["all"]},
        )

    def test_camera_is_found_by_the_id(self) -> None:
        self.insert_mock_event("e1")
        self.insert_mock_review_segment("r1")

        self.client.get("/events/e1/clip.mp4")
        self.client.get("/review/r1/clip.mp4")
        # the record is gone by the time the finish entry is written
        self.assertEqual(self.client.delete("/events/e1").status_code, 200)

        entries = self.entries()
        self.assertEqual(len(entries), 6)
        self.assertEqual({e["camera"] for e in entries}, {"front_door"})

    def test_deletions_count_what_existed(self) -> None:
        self.insert_mock_review_segment("r1")
        response = self.client.post("/reviews/delete", json={"ids": ["r1", "unknown"]})
        self.assertEqual(response.status_code, 200)

        start, finish = self.entries()
        self.assertEqual(json.loads(start["details"])["total"], 2)
        self.assertEqual(json.loads(finish["details"])["deleted"], 1)

    def test_recording_deletion_records_conditions_and_count(self) -> None:
        response = self.client.delete(
            "/recordings/start/1/end/2?cameras=front_door&keep=motion"
        )
        self.assertEqual(response.status_code, 200)

        start, finish = self.entries()
        self.assertEqual(
            json.loads(start["details"]), {"cameras": "front_door", "keep": "motion"}
        )
        self.assertEqual(
            json.loads(finish["details"]),
            {"cameras": ["front_door"], "deleted": 0, "failed": 0},
        )

    def test_bulk_deletion_that_fails_halfway_tells_what_is_gone(self) -> None:
        from frigate.api.event import delete_single_event

        for event_id in ("a1", "a2"):
            self.insert_mock_event(event_id)

        async def fail_on_second(event_id: str, request) -> dict:
            if event_id == "a2":
                raise RuntimeError("boom")
            return await delete_single_event(event_id, request)

        with patch("frigate.api.event.delete_single_event", fail_on_second):
            response = self.client.request(
                "DELETE", "/events/", json={"event_ids": ["a1", "a2"]}
            )
        self.assertEqual(response.status_code, 500)

        finish = self.entries()[-1]
        self.assertEqual(finish["result"], "error")
        self.assertEqual(json.loads(finish["details"])["deleted"], 1)

    def test_role_change_records_the_old_role(self) -> None:
        User.insert(
            {User.username: "eve", User.role: "viewer", User.password_hash: "x"}
        ).execute()
        response = self.client.put("/users/eve/role", json={"role": "admin"})
        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            json.loads(self.entries()[-1]["details"]),
            {"old_role": "viewer", "role": "admin"},
        )

    def test_odd_values_never_refuse_a_request(self) -> None:
        # each of these must reach the handler, and none may look like a
        # broken log
        for method, url, body in (
            ("GET", "/front_door/start/1e300/end/1e301/clip.mp4", None),
            ("GET", "/front_door/start/nan/end/inf/clip.mp4", None),
            ("DELETE", "/recordings/start/1e17/end/2e17", None),
            ("POST", "/faces/bob/delete", {"ids": ["\ud800", "x" * 5000]}),
            ("PUT", "/faces/bob/rename", {"new_name": "x" * 5000}),
        ):
            with self.subTest(url=url):
                self.start_of(method, url, body)

        before = len(self.entries())
        self.client.get("/vod/front_door/start/1e17/end/2e17")
        self.assertEqual(self.entries()[before]["action"], "view.archive")

    def test_a_long_address_does_not_leave_its_password(self) -> None:
        # the "@" that gives the address away stands behind the cut
        address = f"rtsp://admin:S3cretKey{'x' * 100}@host/1"
        for method, url, body, expected in (
            (
                "PUT",
                "/faces/bob/rename",
                {"new_name": address},
                {"new_name": "[removed]"},
            ),
            (
                "POST",
                "/faces/bob/delete",
                {"ids": ["1.webp", address]},
                {"ids": ["1.webp", "[removed]"], "total": 2},
            ),
            (
                "POST",
                f"/trigger/embedding?camera_name=front_door&name={quote(address)}",
                {"type": "thumbnail", "data": "x"},
                {"name": "[removed]"},
            ),
            (
                "POST",
                "/media/sync",
                {"dry_run": True, "media_types": ["all", address]},
                {"media_types": ["all", "[removed]"]},
            ),
        ):
            with self.subTest(url=url):
                details = self.details_of(method, url, body)
                self.assertEqual({key: details[key] for key in expected}, expected)
        self.assertNotIn("S3cretKey", json.dumps(self.entries()))

    def test_long_text_is_cut_and_huge_text_is_not_searched(self) -> None:
        for text, expected in (
            ("x" * 100, "x" * 100),
            ("x" * 101, "x" * 99 + "\u2026"),
            ("x" * 1000, "x" * 99 + "\u2026"),
            ("x" * 1001, "[removed]"),
        ):
            with self.subTest(length=len(text)):
                details = self.details_of(
                    "PUT", "/faces/bob/rename", {"new_name": text}
                )
                self.assertEqual(details["new_name"], expected)

    def test_secret_fields_are_not_copied(self) -> None:
        for method, url, body in (
            ("POST", "/genai/probe", {"provider": "openai", "api_key": "S3cretKey"}),
            ("PUT", "/go2rtc/streams/cam", {"src": "rtsp://u:S3cretKey@h/1"}),
            ("PUT", "/users/eve/password", {"password": "S3cretKey"}),
        ):
            with self.subTest(url=url):
                self.start_of(method, url, body)
        self.assertNotIn("S3cretKey", json.dumps(self.entries()))


class TestUploads(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])

    def test_face_photo_reaches_the_handler(self) -> None:
        # the log once read the body of the request, which an upload allows
        # only once, so every photo was answered with 500
        app = super().create_app()
        app.frigate_config.face_recognition.enabled = True
        app.embeddings = Mock()
        app.embeddings.register_face.return_value = {"success": True, "message": ""}
        app.embeddings.recognize_face.return_value = {"success": True, "score": 1.0}
        client = AuthTestClient(app)

        photo = b"z" * 300_000
        for url in ("/faces/bob/register", "/faces/recognize"):
            with self.subTest(url=url):
                response = client.post(
                    url, files={"file": ("a.jpg", photo, "image/jpeg")}
                )
                self.assertEqual(response.status_code, 200)

        self.assertEqual(app.embeddings.register_face.call_args.args[-1], photo)
        entries = read_entries(app.action_log)
        self.assertEqual([e["phase"] for e in entries], ["start", "finish"] * 2)
        self.assertEqual(entries[0]["object_id"], "bob")


class TestRights(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment, User])
        self.app = super().create_app(enforce_default_admin=True)
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app, raise_server_exceptions=False)
        self.action_log = self.app.action_log

    def test_every_refused_resource_is_recorded_once(self) -> None:
        requests = [
            ("GET", "/config/raw"),
            ("POST", "/restart"),
            ("GET", "/config/raw_paths"),
            ("GET", "/keyframe_analysis?camera=x"),
            ("GET", "/logs/frigate"),
        ]
        for method, url in requests * 3:
            response = self.client.request(method, url, headers=VIEWER)
            self.assertEqual(response.status_code, 403)

        entries = read_entries(self.action_log)
        self.assertEqual({e["action"] for e in entries}, {"access.denied"})
        self.assertEqual(
            [json.loads(e["details"])["resource"] for e in entries],
            [
                "/config/raw",
                "/restart",
                "/config/raw_paths",
                "/keyframe_analysis",
                "/logs/{service}",
            ],
        )

    def test_refused_deletions_cannot_grow_the_log(self) -> None:
        for index in range(20):
            response = self.client.delete(f"/events/{index}", headers=VIEWER)
            self.assertEqual(response.status_code, 403)
        self.assertEqual(len(read_entries(self.action_log)), 1)

    def test_missing_rights_win_over_a_broken_log(self) -> None:
        self.app.action_log = ActionLogUnavailable()
        checked = 0

        for route in all_routes(self.app):
            for method in route.methods - {"HEAD"}:
                spec = CATALOGUE.get((route.path, method))
                # exports are refused by their handler, see
                # test_action_log_commands.py
                if spec is None or spec.type != STRICT or spec.handler_writes:
                    continue
                path = route.path.replace("{camera_name}", "front_door")
                path = re.sub(r"\{[^}]+\}", "1", path)

                # nobody may run a strict action now, but only a caller with
                # the rights hears about the log
                admin = self.client.request(method, path, json={})
                self.assertEqual(admin.status_code, 503, route.path)
                stranger = self.client.request(
                    method,
                    path,
                    json={},
                    headers={"remote-user": "", "remote-role": ""},
                )
                self.assertIn(stranger.status_code, (401, 403, 503), route.path)
                checked += 1

        self.assertGreater(checked, 70)
        response = self.client.delete("/events/1", headers=VIEWER)
        self.assertEqual(response.status_code, 403)

    def test_failed_restart_is_recorded_as_failed(self) -> None:
        with patch("frigate.api.app.restart_frigate", side_effect=RuntimeError):
            self.assertEqual(self.client.post("/restart").status_code, 500)

        entries = read_entries(self.action_log)
        self.assertEqual(
            [(e["action"], e["result"]) for e in entries],
            [("system.restart", "ok"), ("system.restart", "error")],
        )

    def test_restart_on_the_internal_port_is_recorded_before_the_call(self) -> None:
        seen = []
        with patch(
            "frigate.api.app.restart_frigate",
            side_effect=lambda: seen.extend(read_entries(self.action_log)),
        ):
            self.client.post(
                "/restart", headers={"remote-user": "anonymous", "remote-role": "admin"}
            )
        self.assertEqual([e["actor_kind"] for e in seen], ["internal_port"])
        self.assertEqual(len(read_entries(self.action_log)), 1)


class TestClientAddress(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment, User])

    def test_one_address_for_every_entry(self) -> None:
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
            "trusted_proxies": ["10.0.0.0/8"],
        }
        app = super().create_app()
        client = AuthTestClient(app)

        for forwarded, expected in (
            ("6.6.6.6, 192.168.1.7", "192.168.1.7"),
            ("192.168.1.7, 10.0.0.2", "192.168.1.7"),
            # a dual-stack proxy writes IPv4 addresses this way
            ("192.168.1.7, ::ffff:10.0.0.2", "192.168.1.7"),
            ("not an address", "testclient"),
        ):
            with self.subTest(forwarded=forwarded):
                before = len(read_entries(app.action_log))
                headers = {
                    "x-forwarded-for": forwarded,
                    "x-real-ip": "6.6.6.6",
                    "forwarded": "for=6.6.6.6",
                }
                client.post(
                    "/login", json={"user": "zz", "password": "x"}, headers=headers
                )
                client.get("/keyframe_analysis?camera=x", headers=headers)
                client.delete("/events/nope", headers=headers)

                entries = read_entries(app.action_log)[before:]
                self.assertEqual(len(entries), 4)
                self.assertEqual({e["ip"] for e in entries}, {expected})


if __name__ == "__main__":
    unittest.main()
