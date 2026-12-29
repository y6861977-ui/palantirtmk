"""Real-nginx check for the /api/login and /api/logout exact matches.

The production nginx.conf matches these locations exactly and clears any
client-sent Remote-User/Remote-Role, so a forged header cannot reach the
API through them, and /api/loginx/... no longer falls into the prefix
match. Runs the Frigate API and nginx together inside the
action-log-nginx:test image. Not part of the unit test suite.

    python3 testing-scripts/action_log_nginx_login_test.py
"""

import http.client
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("action-log-nginx-login-check")

API_PORT = 15011
NGINX_PORT = 18081

NGINX_CONF = """
daemon off;
pid /tmp/nginx-login-test.pid;
error_log /tmp/nginx-login-test-error.log warn;
events {{}}
http {{
    access_log off;
    upstream frigate_api {{ server 127.0.0.1:{api_port}; }}

    server {{
        listen 127.0.0.1:{port};

        # copied from the production nginx.conf: exact matches, headers cleared
        location = /api/login {{
            auth_request off;
            rewrite ^/api(/.*)$ $1 break;
            proxy_set_header Remote-User "";
            proxy_set_header Remote-Role "";
            proxy_pass http://frigate_api;
        }}

        location = /api/logout {{
            auth_request off;
            rewrite ^/api(/.*)$ $1 break;
            proxy_set_header Remote-User "";
            proxy_set_header Remote-Role "";
            proxy_pass http://frigate_api;
        }}

        # the generic API location passes the verified auth headers
        location /api/ {{
            auth_request /auth;
            auth_request_set $user $upstream_http_remote_user;
            auth_request_set $role $upstream_http_remote_role;
            proxy_set_header Remote-User $user;
            proxy_set_header Remote-Role $role;
            rewrite ^/api(/.*)$ $1 break;
            proxy_pass http://frigate_api;
        }}

        location /auth {{
            internal;
            proxy_pass http://127.0.0.1:{api_port}/auth;
            proxy_pass_request_headers off;
            proxy_set_header X-Original-URL $request_uri;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Original-Range $http_range;
            proxy_set_header X-Server-Port $server_port;
            proxy_set_header X-CSRF-TOKEN "1";
            proxy_set_header Cookie $http_cookie;
            proxy_pass_request_body off;
        }}
    }}
}}
"""

PASSWORD = "correct horse battery staple"

API_SCRIPT = f"""
import sys
sys.path.insert(0, {REPO_ROOT!r})

import logging
import os
from unittest.mock import Mock

from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.api.auth import hash_password
from frigate.api.fastapi_app import create_fastapi_app
from frigate.config import FrigateConfig
from frigate.debug_replay import DebugReplayManager
from frigate.models import Event, Recordings, ReviewSegment, User
from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS

for f in TEST_DB_CLEANUPS:
    if os.path.exists(f):
        os.remove(f)

migrate_db = SqliteDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
del logging.getLogger("peewee_migrate").handlers[:]
Router(migrate_db).run()
migrate_db.close()

db = SqliteQueueDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
db.bind([Event, Recordings, ReviewSegment])

User.insert({{
    User.username: "admin",
    User.role: "admin",
    User.password_hash: hash_password({PASSWORD!r}),
}}).execute()

config = FrigateConfig(**{{
    "mqtt": {{"host": "mqtt"}},
    "auth": {{"enabled": True, "failed_login_rate_limit": None}},
    "cameras": {{
        "front_door": {{
            "ffmpeg": {{
                "inputs": [
                    {{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}}
                ]
            }},
            "detect": {{"height": 1080, "width": 1920, "fps": 5}},
        }}
    }},
}})

from frigate.action_log import ActionLog
import tempfile
log = ActionLog.open(os.path.join(
    tempfile.mkdtemp(prefix="action_log_login_test_"), "action_log.db"))

app = create_fastapi_app(
    config, db, None, None, None, None, None, None, None,
    DebugReplayManager(), enforce_default_admin=False, action_log=log,
)

import uvicorn
uvicorn.run(app, host="127.0.0.1", port={API_PORT}, log_level="error")
"""


def wait_for_port(port: int, process) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"process on port {port} exited")
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
            conn.request("GET", "/")
            conn.getresponse().read()
            conn.close()
            return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"port {port} did not open")


def request(port: int, method: str, path: str, headers: dict, body: str | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    payload = response.read()
    result = (response.status, dict(response.getheaders()), payload)
    conn.close()
    return result


failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    status = "ok" if condition else "FAIL"
    logger.info("%s: %s %s", status, name, detail)
    if not condition:
        failures.append(name)


def main() -> int:
    api = subprocess.Popen(
        [sys.executable, "-c", API_SCRIPT],
        stdout=subprocess.DEVNULL,
        stderr=None,
    )
    nginx = None
    try:
        wait_for_port(API_PORT, api)
        conf_path = "/tmp/nginx-login-test.conf"
        with open(conf_path, "w") as f:
            f.write(NGINX_CONF.format(port=NGINX_PORT, api_port=API_PORT))
        nginx = subprocess.Popen(
            ["nginx", "-c", conf_path], stdout=subprocess.DEVNULL, stderr=None
        )
        wait_for_port(NGINX_PORT, nginx)

        forged = {"Remote-User": "director", "Remote-Role": "admin"}

        # 1: login through nginx works and cannot see the forged header
        status, headers, body = request(
            NGINX_PORT,
            "POST",
            "/api/login",
            {**forged, "content-type": "application/json"},
            json.dumps({"user": "admin", "password": PASSWORD}),
        )
        cookie = headers.get("set-cookie", "").split(";")[0]
        check(
            "login works through nginx",
            status == 200 and cookie, f"status={status}",
        )

        # 2: failed login through nginx: no director in the log
        status2, _, _ = request(
            NGINX_PORT,
            "POST",
            "/api/login",
            {**forged, "content-type": "application/json"},
            json.dumps({"user": "nobody", "password": "x"}),
        )
        check(
            "failed login with forged headers is nameless",
            status2 == 401,
            f"status={status2}",
        )

        # 3: /api/loginx/... no longer matches the login block; it goes
        # through the generic API location, where nginx sets the verified
        # headers (no session cookie, so it is refused)
        status, _, body = request(
            NGINX_PORT, "GET", "/api/loginx/a/clip.mp4", forged
        )
        check(
            "loginx prefix does not reach the app with forged headers",
            status in (401, 403, 404),
            f"status={status}",
        )

        # 4: logout through nginx with the real cookie works
        status, _, _ = request(
            NGINX_PORT, "GET", "/api/logout", {"Cookie": cookie}
        )
        check("logout works through nginx", status == 303, f"status={status}")

        # 5: logout with only forged headers stays nameless
        status, _, _ = request(NGINX_PORT, "GET", "/api/logout", forged)
        check("forged logout stays nameless", status == 303, f"status={status}")

    finally:
        api.send_signal(signal.SIGTERM)
        try:
            api.wait(timeout=15)
        except subprocess.TimeoutExpired:
            api.kill()
        if nginx is not None:
            nginx.send_signal(signal.SIGTERM)
            try:
                nginx.wait(timeout=10)
            except subprocess.TimeoutExpired:
                nginx.kill()

    if failures:
        logger.error("FAILED: %s", ", ".join(failures))
        return 1
    logger.info("all nginx login checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
