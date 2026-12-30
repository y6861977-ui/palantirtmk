"""Check sign-in and the action log through a real nginx.

Runs the real API behind the nginx.conf of the product, not behind a copy, so
a mistake in that file fails here. Only the VOD directives are removed: they
need a module that a stock nginx does not have.

Checks that sign-in, sign-out, the first sign-in page, the internal port, and
sign-in by a proxy work, and that nobody can put another name into the log by
sending Remote-User. Needs Linux with nginx (with the auth_request and sub
modules) and the backend requirements, so it is not part of the unit tests.
Uses the ports 5000, 5001, and 8971 and writes to /usr/local/nginx, so run it
in a container from the repository root:

    apt-get install -y nginx-light
    python3 testing-scripts/action_log_nginx_login_test.py
"""

import datetime
import http.client
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

NGINX_SOURCE = REPO_ROOT / "docker/main/rootfs/usr/local/nginx/conf"
# the product loads its configuration from this folder
NGINX_CONF = Path("/tmp/nginx/conf")
# directives of the VOD module and its build options
VOD_DIRECTIVE = re.compile(r"^\s*(vod|vod_\w+|aio|secure_token\w*)\s[^{}]*;\s*$")

API_PORT = 5001
INTERNAL_PORT = 5000
EXTERNAL_PORT = 8971

PASSWORDS = {"admin": "correct horse 1", "bob": "battery staple 2"}
PROXY_SECRET = "proxy secret"
FORGED = {
    "Remote-User": "director",
    "Remote-Role": "admin",
    "X-Forwarded-For": "6.6.6.6",
    "X-Real-IP": "6.6.6.6",
}

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("action-log-nginx-login-check")


def serve_api(mode: str, folder: str) -> None:
    """Run the API with a fresh database and log; the child process."""
    import uvicorn
    from peewee import SqliteDatabase
    from peewee_migrate import Router
    from playhouse.sqliteq import SqliteQueueDatabase
    from ruamel.yaml import YAML

    from frigate.action_log.service import ActionLogService
    from frigate.api.auth import hash_password
    from frigate.api.fastapi_app import create_fastapi_app
    from frigate.config import FrigateConfig
    from frigate.debug_replay import DebugReplayManager
    from frigate.models import (
        Event,
        Recordings,
        ReviewSegment,
        RevokedToken,
        Timeline,
        User,
    )

    db_path = os.path.join(folder, "frigate.db")
    migration_db = SqliteDatabase(db_path)
    Router(migration_db).run()
    migration_db.close()
    db = SqliteQueueDatabase(db_path)
    db.bind([Event, Recordings, ReviewSegment, RevokedToken, Timeline, User])
    for name, role in (("admin", "admin"), ("bob", "viewer")):
        User.insert(
            {
                User.username: name,
                User.role: role,
                User.password_hash: hash_password(PASSWORDS[name]),
                User.password_changed_at: datetime.datetime.now() - datetime.timedelta(minutes=5),
            }
        ).execute()

    settings = {
        "mqtt": {"enabled": False},
        "auth": {"enabled": mode == "native", "failed_login_rate_limit": None},
        "cameras": {
            "front_door": {
                "ffmpeg": {
                    "inputs": [{"path": "rtsp://10.0.0.1/video", "roles": ["detect"]}]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }
        },
    }
    if mode == "proxy":
        settings["proxy"] = {
            "header_map": {"user": "x-forwarded-user", "role": "x-forwarded-groups"},
            "auth_secret": PROXY_SECRET,
        }
    with open(os.environ["CONFIG_FILE"], "w") as config_file:
        YAML().dump(settings, config_file)

    app = create_fastapi_app(
        FrigateConfig(**settings),
        db,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        DebugReplayManager(),
        action_log=ActionLogService(
            os.path.join(folder, "action_log.db"), os.path.join(folder, "head")
        ).begin(),
    )
    uvicorn.run(app, host="127.0.0.1", port=API_PORT, log_level="error")


def write_nginx_conf() -> None:
    """Copy the product configuration to where the product loads it from."""
    shutil.rmtree(NGINX_CONF, ignore_errors=True)
    shutil.copytree(NGINX_SOURCE, NGINX_CONF)
    shutil.copy("/etc/nginx/mime.types", NGINX_CONF)
    for folder in ("/dev/shm/nginx_cache", "/usr/local/nginx/logs"):
        os.makedirs(folder, exist_ok=True)

    main_conf = NGINX_CONF / "nginx.conf"
    lines = main_conf.read_text().splitlines()
    main_conf.write_text(
        "\n".join(line for line in lines if not VOD_DIRECTIVE.match(line))
    )
    # the start script renders these from templates
    (NGINX_CONF / "listen.conf").write_text(
        f"listen {INTERNAL_PORT};\nlisten {EXTERNAL_PORT};\n"
    )
    (NGINX_CONF / "base_path.conf").write_text("")
    (NGINX_CONF / "security_headers.conf").write_text(
        'add_header X-Content-Type-Options "nosniff" always;\n'
        'add_header Referrer-Policy "strict-origin-when-cross-origin" always;\n'
        'add_header Content-Security-Policy-Report-Only "default-src \'self\'" always;\n'
        'add_header X-Frame-Options "SAMEORIGIN" always;\n'
        'add_header Content-Security-Policy "frame-ancestors \'self\'" always;\n'
    )


def request(
    port: int, method: str, path: str, headers: dict | None = None, body=None
) -> tuple[int, dict, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    headers = {"x-csrf-token": "1", **(headers or {})}
    if body is not None:
        headers["content-type"] = "application/json"
        body = json.dumps(body)
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    headers = dict(response.getheaders())
    # there can be several cookies, the session is one of them
    for value in response.headers.get_all("set-cookie", []):
        if value.startswith("frigate_token="):
            headers["session"] = value.split(";")[0]
    result = response.status, headers, response.read()
    connection.close()
    return result


def wait_for_port(port: int, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"the process for port {port} exited")
        try:
            request(port, "GET", "/api/version")
            return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"port {port} did not open")


class Checker:
    """Sends requests and compares the answer and the new log entries."""

    def __init__(self, folder: str) -> None:
        self.log_path = os.path.join(folder, "action_log.db")
        self.failures = 0

    def entries(self) -> list[tuple]:
        connection = sqlite3.connect(f"file:{self.log_path}?mode=ro", uri=True)
        rows = connection.execute(
            "SELECT action, result, actor, ip FROM action_log ORDER BY seq"
        ).fetchall()
        connection.close()
        return rows

    def check(
        self, name: str, args: tuple, status: int, *expected: tuple
    ) -> tuple[int, dict, bytes]:
        """Expect the status and exactly these (action, result, actor)."""
        before = len(self.entries())
        response = request(*args)
        # refusals of files are written in the background
        deadline = time.monotonic() + 5
        while (
            len(self.entries()) < before + len(expected) and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        written = self.entries()[before:]

        passed = (
            response[0] == status
            and [entry[:3] for entry in written] == list(expected)
            # the address is the real one, never the one the client sent
            and all(entry[3] == "127.0.0.1" for entry in written)
        )
        logger.info("%s: %s", "ok" if passed else "FAIL", name)
        if not passed:
            self.failures += 1
            logger.info("    status %s, entries %s", response[0], written)
        return response


def check_native(checker: Checker) -> None:
    check, port = checker.check, EXTERNAL_PORT
    wrong = {"user": "zz", "password": "x"}
    failed = ("auth.login_failed", "denied", None)

    check("no session", (port, "GET", "/api/config"), 401)
    check(
        "first sign-in page",
        (port, "GET", "/api/auth/first_time_login", FORGED),
        200,
    )
    for path in ("auth/first_time_login", "login", "loginx/a", "logout"):
        check(
            f"nothing below /api/{path} is open",
            (port, "GET", f"/api/{path}/clip.mp4", FORGED),
            401,
        )
    for path in ("/api/login", "//api//login", "/api/%6cogin"):
        check(
            f"failed sign-in at {path}",
            (port, "POST", path, FORGED, wrong),
            401,
            failed,
        )

    for user, role_status in (("admin", 200), ("bob", 403)):
        response = check(
            f"{user} signs in",
            (
                port,
                "POST",
                "/api/login",
                FORGED,
                {"user": user, "password": PASSWORDS[user]},
            ),
            200,
            ("auth.login", "ok", user),
        )
        session = {**FORGED, "Cookie": response[1]["session"]}
        profile = check(
            f"{user} is signed in", (port, "GET", "/api/profile", session), 200
        )
        if json.loads(profile[2]).get("username") != user:
            checker.failures += 1
            logger.info("FAIL: the profile belongs to %s", profile[2])
        check(
            f"{user} opens the raw settings",
            (port, "GET", "/api/config/raw", session),
            role_status,
            ("config.read", "ok", user)
            if role_status == 200
            else ("access.denied", "denied", user),
        )
        # the cache of nginx asks the API with GET, so HEAD signs out as well
        method = "HEAD" if user == "bob" else "GET"
        check(
            f"{user} signs out with {method}",
            (port, method, "/api/logout", session),
            303,
            ("auth.logout", "ok", user),
        )
        bearer = {"Authorization": f"Bearer {session['Cookie'].partition('=')[2]}"}
        for kind, copy in (("cookie", session), ("token", {**FORGED, **bearer})):
            for path in ("/api/profile", "/exports/a.mp4", "/recordings/a", "/ws"):
                # one nameless entry per address and kind of file
                is_first = user == "admin" and kind == "cookie"
                is_file = path.startswith(("/exports", "/recordings"))
                check(
                    f"the {kind} {user} signed out is refused at {path}",
                    (port, "GET", path, copy),
                    401,
                    *([("access.denied", "denied", None)] * (is_first and is_file)),
                )
        check(
            f"the internal port does not take the name {user} from it",
            (INTERNAL_PORT, "DELETE", "/api/events/e1", session),
            404,
            ("event.delete", "ok", None),
            ("event.delete", "error", None),
        )

    check(
        "sign-out with a session that has ended",
        (port, "GET", "/api/logout", session),
        303,
        ("auth.logout", "denied", None),
    )
    check(
        "more sign-outs without a session",
        (port, "GET", "/api/logout", FORGED),
        303,
    )
    check(
        "the internal port has no name",
        (INTERNAL_PORT, "DELETE", "/api/events/e1", FORGED),
        404,
        ("event.delete", "ok", None),
        ("event.delete", "error", None),
    )


def check_proxy(checker: Checker) -> None:
    carol = {
        "X-Proxy-Secret": PROXY_SECRET,
        "X-Forwarded-User": "carol",
        "X-Forwarded-Groups": "admin",
    }
    checker.check(
        "sign-in by a proxy",
        (EXTERNAL_PORT, "DELETE", "/api/events/e1", {**FORGED, **carol}),
        404,
        ("event.delete", "ok", "carol"),
        ("event.delete", "error", "carol"),
    )
    checker.check(
        "wrong proxy secret",
        (EXTERNAL_PORT, "GET", "/api/profile", {**carol, "X-Proxy-Secret": "no"}),
        401,
    )


def main() -> int:
    write_nginx_conf()
    failures = 0
    for mode, run_checks in (("native", check_native), ("proxy", check_proxy)):
        logger.info("== %s sign-in", mode)
        with tempfile.TemporaryDirectory() as folder:
            api = subprocess.Popen(
                [sys.executable, "-W", "ignore", __file__, mode, folder],
                env={**os.environ, "CONFIG_FILE": os.path.join(folder, "config.yml")},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            nginx = subprocess.Popen(
                ["nginx", "-c", str(NGINX_CONF / "nginx.conf")],
                stdout=subprocess.DEVNULL,
            )
            try:
                wait_for_port(API_PORT, api)
                wait_for_port(EXTERNAL_PORT, nginx)
                checker = Checker(folder)
                run_checks(checker)
                failures += checker.failures
            finally:
                for process in (nginx, api):
                    process.send_signal(signal.SIGTERM)
                    process.wait(timeout=30)

    logger.info("%s", f"{failures} checks FAILED" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) == 3:
        serve_api(*sys.argv[1:])
    else:
        sys.exit(main())
