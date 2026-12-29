"""Real-nginx integration check for the action log downloads (part 3).

Runs the Frigate API and nginx together inside the action-log-nginx:test
image and checks the row-3 proof points against the live log file:

- a direct link without the UI is recorded;
- two full downloads give two entries;
- a Range resume adds no entry, a first Range not from zero does;
- when the log is broken the answer is 403 and no byte is sent.

Usage (inside the container, repo mounted at /workspace):

    python3 testing-scripts/action_log_nginx_integration.py

Not part of the unit test suite: it needs nginx and binds local ports.
"""

import http.client
import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("action-log-nginx-check")

MEDIA_ROOT = tempfile.mkdtemp(prefix="action_log_media_")
API_PORT = 15001
NGINX_PORT = 18080

NGINX_CONF = """
daemon off;
pid /tmp/nginx-test.pid;
error_log /tmp/nginx-test-error.log warn;
events {{}}
http {{
    access_log off;
    map $http_host $forwarded_host {{ default $http_host; }}
    # set only by the go2rtc stream locations in the real nginx.conf
    map $uri $go2rtc_stream_proxy {{ default ""; }}
    upstream frigate_api {{ server 127.0.0.1:{api_port}; }}

    server {{
        listen 127.0.0.1:{port};

        location /auth {{
            internal;
            proxy_pass http://127.0.0.1:{api_port}/auth;
            uninitialized_variable_warn off;
            proxy_pass_request_headers off;
            include /workspace/docker/main/rootfs/usr/local/nginx/conf/auth_location.conf;
            proxy_pass_request_body off;
            proxy_http_version 1.1;
            proxy_set_header Connection "";
        }}

        location /recordings/ {{
            auth_request /auth;
            auth_request_set $user $upstream_http_remote_user;
            proxy_set_header Remote-User $user;
            root {media_root_parent};
        }}
        location /exports/ {{
            auth_request /auth;
            auth_request_set $user $upstream_http_remote_user;
            proxy_set_header Remote-User $user;
            root {media_root_parent};
        }}
        location /clips/ {{
            auth_request /auth;
            auth_request_set $user $upstream_http_remote_user;
            proxy_set_header Remote-User $user;
            root {media_root_parent};
        }}
    }}
}}
"""

PASSWORD = "correct horse battery staple"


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


class ApiProcess:
    """Runs the FastAPI app under uvicorn in a child process."""

    SCRIPT = f"""
import sys
sys.path.insert(0, {REPO_ROOT!r})

import logging
import os
from unittest.mock import Mock, patch

from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.action_log import ActionLog, ActionLogUnavailable
from frigate.api.auth import hash_password
from frigate.api.fastapi_app import create_fastapi_app
from frigate.config import FrigateConfig
from frigate.debug_replay import DebugReplayManager
from frigate.models import Event, Recordings, ReviewSegment, User
from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS

log_path, broken = sys.argv[1], sys.argv[2] == "broken"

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

if broken:
    action_log = ActionLogUnavailable(reason="broken for the test")
else:
    action_log = ActionLog.open(log_path)

app = create_fastapi_app(
    config, db, None, None, None, None, None, None, None,
    DebugReplayManager(), enforce_default_admin=False,
    action_log=action_log,
)

import uvicorn
uvicorn.run(app, host="127.0.0.1", port={API_PORT}, log_level="error")
"""

    def __init__(self, action_log_path: str, broken: bool = False) -> None:
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                self.SCRIPT,
                action_log_path,
                "broken" if broken else "working",
            ],
            stdout=subprocess.DEVNULL,
            stderr=None,
        )

    def stop(self) -> None:
        self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def nginx_process() -> subprocess.Popen:
    conf = NGINX_CONF.format(
        port=NGINX_PORT,
        api_port=API_PORT,
        media_root_parent=MEDIA_ROOT,
    )
    conf_path = "/tmp/nginx-test.conf"
    with open(conf_path, "w") as f:
        f.write(conf)
    # auth_location.conf includes proxy_trusted_headers.conf relative to
    # this config's directory; point it at the real file
    include_link = "/tmp/proxy_trusted_headers.conf"
    if not os.path.exists(include_link):
        os.symlink(
            "/workspace/docker/main/rootfs/usr/local/nginx/conf/proxy_trusted_headers.conf",
            include_link,
        )
    proc = subprocess.Popen(
        [
            "nginx",
            # relative includes in the real auth_location.conf resolve
            # against the prefix
            "-p",
            "/workspace/docker/main/rootfs/usr/local/nginx/conf/",
            "-c",
            conf_path,
        ],
        stdout=subprocess.DEVNULL,
        stderr=None,
    )
    wait_for_port(NGINX_PORT, proc)
    return proc


def nginx_get(path: str, cookie: str, range_header: str | None = None):
    headers = {"Cookie": cookie}
    if range_header:
        headers["Range"] = range_header
    if "X-Forwarded-For" not in headers:
        headers["X-Forwarded-For"] = "1.2.3.4"  # spoof attempt
    conn = http.client.HTTPConnection("127.0.0.1", NGINX_PORT, timeout=10)
    conn.request("GET", path, headers=headers)
    response = conn.getresponse()
    body = response.read()
    status = response.status
    conn.close()
    return status, body


def login_cookie() -> str:
    conn = http.client.HTTPConnection("127.0.0.1", API_PORT, timeout=10)
    body = json.dumps({"user": "admin", "password": PASSWORD})
    conn.request(
        "POST",
        "/login",
        body=body,
        headers={"Content-Type": "application/json"},
    )
    response = conn.getresponse()
    response.read()
    conn.close()
    cookie = response.getheader("set-cookie")
    assert response.status == 200 and cookie, f"login failed: {response.status}"
    return cookie.split(";")[0]


def read_entries(db_path: str) -> list[tuple]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = conn.execute(
        "SELECT action, actor, camera, object_id, ip FROM action_log ORDER BY seq"
    ).fetchall()
    conn.close()
    return rows


failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    status = "ok" if condition else "FAIL"
    logger.info("%s: %s %s", status, name, detail)
    if not condition:
        failures.append(name)


def main() -> int:
    # media files nginx can serve
    os.makedirs(os.path.join(MEDIA_ROOT, "recordings", "front_door"))
    os.makedirs(os.path.join(MEDIA_ROOT, "exports"))
    os.makedirs(os.path.join(MEDIA_ROOT, "clips"))
    for path in (
        "recordings/front_door/segment.mp4",
        "recordings/front_door/segment2.mp4",
        "exports/export.mp4",
        "clips/front_door-1766952000-person.mp4",
        "clips/front_door-1766952000-person.jpg",
    ):
        with open(os.path.join(MEDIA_ROOT, path), "wb") as f:
            f.write(b"\x00" * 2048)
    # nginx workers run unprivileged and must read the files
    for root, dirs, files in os.walk(MEDIA_ROOT):
        os.chmod(root, 0o755)
        for name in files:
            os.chmod(os.path.join(root, name), 0o644)

    log_dir = tempfile.mkdtemp(prefix="action_log_db_")
    log_path = os.path.join(log_dir, "action_log.db")

    api = ApiProcess(log_path)
    nginx = None
    try:
        wait_for_port(API_PORT, api.proc)
        nginx = nginx_process()
        cookie = login_cookie()

        # 1: a direct link without the UI is recorded
        status, body = nginx_get("/recordings/front_door/segment.mp4", cookie)
        check("direct link served", status == 200 and len(body) == 2048, str(status))
        entries = read_entries(log_path)
        recording = [e for e in entries if e[0] == "download.recording"]
        check("direct link recorded", len(recording) == 1, repr(entries))
        if recording:
            check(
                "camera and actor and peer ip",
                recording[0][1] == "admin"
                and recording[0][2] == "front_door"
                and recording[0][4] != "1.2.3.4",
                repr(recording[0]),
            )

        # 2: two full downloads give two entries
        nginx_get("/recordings/front_door/segment.mp4", cookie)
        entries = read_entries(log_path)
        check(
            "two full downloads, two entries",
            len([e for e in entries if e[0] == "download.recording"]) == 2,
            repr(entries),
        )

        # 3: a Range resume adds no entry
        nginx_get("/recordings/front_door/segment.mp4", cookie, "bytes=1000-")
        entries = read_entries(log_path)
        check(
            "range resume adds nothing",
            len([e for e in entries if e[0] == "download.recording"]) == 2,
            repr(entries),
        )

        # 4: a first request with a Range not from zero is recorded; use a
        # file never downloaded before, then resume it to prove the
        # continuation window now applies
        nginx_get("/recordings/front_door/segment2.mp4", cookie, "bytes=42-100")
        nginx_get("/recordings/front_door/segment2.mp4", cookie, "bytes=200-")
        entries = read_entries(log_path)
        check(
            "first range not from zero recorded, then resume quiet",
            len([e for e in entries if e[0] == "download.recording"]) == 3,
            repr(entries),
        )

        # 5: exports through nginx are recorded
        nginx_get("/exports/export.mp4", cookie)
        entries = read_entries(log_path)
        check(
            "export recorded",
            len([e for e in entries if e[0] == "download.export"]) == 1,
            repr(entries),
        )
    finally:
        api.stop()
        if nginx is not None:
            nginx.send_signal(signal.SIGTERM)
            try:
                nginx.wait(timeout=10)
            except subprocess.TimeoutExpired:
                nginx.kill()

    # 6: with the log broken the answer is 403 and no byte is sent
    broken_api = ApiProcess(log_path, broken=True)
    nginx = None
    try:
        wait_for_port(API_PORT, broken_api.proc)
        nginx = nginx_process()
        cookie = login_cookie()
        status, body = nginx_get("/recordings/front_door/segment.mp4", cookie)
        check(
            "broken log refuses with 403 and no file bytes",
            status == 403 and body != bytes(2048) and len(body) < 2048,
            f"status={status} bytes={len(body)}",
        )
        status, body = nginx_get("/clips/front_door-1766952000-person.jpg", cookie)
        check(
            "broken log still serves mild clip image views",
            status == 200 and len(body) == 2048,
            f"status={status}",
        )
    finally:
        broken_api.stop()
        if nginx is not None:
            nginx.send_signal(signal.SIGTERM)
            try:
                nginx.wait(timeout=10)
            except subprocess.TimeoutExpired:
                nginx.kill()
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)
        shutil.rmtree(log_dir, ignore_errors=True)

    if failures:
        logger.error("FAILED: %s", ", ".join(failures))
        return 1
    logger.info("all nginx integration checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
