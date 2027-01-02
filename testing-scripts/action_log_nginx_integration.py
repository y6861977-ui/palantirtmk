"""Action log check of downloads and views with the complete nginx.conf.

Starts the API, go2rtc, and the nginx of the product image with the
configuration of this repository, both ports, and a real sign-in, then compares
every request with what the log file holds. Not part of the unit test suite: it needs the
vod module of the product's nginx and writes to /media/frigate, /config, and
/tmp, so run it only in a throwaway container without any mounted video:

    docker run --rm -v "$PWD":/workspace -w /workspace --shm-size 256m \
        --entrypoint python3 <product image> \
        testing-scripts/action_log_nginx_integration.py
"""

import datetime
import glob
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import ModuleType

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

MEDIA = "/media/frigate"
CONFIG_FILE = "/config/config.yml"
NGINX_SOURCE = f"{REPO_ROOT}/docker/main/rootfs/usr/local/nginx"
NGINX_CONF = "/tmp/nginx/conf"

API_PORT = 5001
GO2RTC_PORT = 1984
JSMPEG_PORT = 8082
RELAY_PORT = 8083
INTERNAL_PORT = 5000
EXTERNAL_PORT = 8971

CAMERAS = ("front-door", "front_door", "front-door-2", "cam1", "1-gate")
START = 1766952000
HOUR = "2025-12-28/20"
GO2RTC_CONFIG = {
    "api": {"listen": f"127.0.0.1:{GO2RTC_PORT}", "origin": "*"},
    "rtsp": {"listen": ""},
    "webrtc": {"listen": ""},
    "streams": {name: "rtsp://10.0.0.1:554/v" for name in CAMERAS},
}
CLIP = f"/api/front-door/start/{START}/end/{START + 10}/clip.mp4"
VOD = f"/vod/cam1/start/{START}/end/{START + 10}"
# this camera has recordings of two whole hours
ARCHIVE_CAMERA = "1-gate"
SEGMENTS_PER_HOUR = 360


def run_jsmpeg() -> None:
    """The websocket server of frigate/output/output.py, without cameras."""
    from wsgiref.simple_server import make_server

    from ws4py.server.wsgirefserver import (
        WebSocketWSGIHandler,
        WebSocketWSGIRequestHandler,
        WSGIServer,
    )
    from ws4py.server.wsgiutils import WebSocketWSGIApplication
    from ws4py.websocket import WebSocket

    WebSocketWSGIHandler.http_version = "1.1"
    server = make_server(
        "127.0.0.1",
        JSMPEG_PORT,
        server_class=WSGIServer,
        handler_class=WebSocketWSGIRequestHandler,
        app=WebSocketWSGIApplication(handler_cls=WebSocket),
    )
    server.initialize_websockets_manager()
    # the same process serves MSE and WebRTC in the product
    from frigate.output.stream_relay import serve_relay
    from frigate.stream_control import StreamRegistry

    serve_relay(f"http://127.0.0.1:{GO2RTC_PORT}", StreamRegistry(), RELAY_PORT)
    server.serve_forever()


def run_api(log_path: str, window: str) -> None:
    """Serve the API; an empty log path stands for a broken log.

    A window shortens the ten minutes after which a viewing group ends.
    """
    try:
        import frigate.version  # noqa: F401
    except ImportError:
        # written only by the image build
        version = ModuleType("frigate.version")
        version.VERSION = "0.0-test"
        sys.modules["frigate.version"] = version

    import numpy as np
    import uvicorn
    import yaml
    from peewee import SqliteDatabase
    from peewee_migrate import Router
    from playhouse.sqliteq import SqliteQueueDatabase

    from frigate.action_log import ActionLogUnavailable, views
    from frigate.action_log.service import ActionLogService
    from frigate.api.auth import hash_password
    from frigate.api.fastapi_app import create_fastapi_app
    from frigate.config import FrigateConfig
    from frigate.debug_replay import DebugReplayManager
    from frigate.models import (
        Event,
        Export,
        ExportCase,
        Recordings,
        ReviewSegment,
        User,
    )

    db_path = os.path.join(tempfile.mkdtemp(), "frigate.db")
    migrate_db = SqliteDatabase(db_path)
    Router(migrate_db, f"{REPO_ROOT}/migrations").run()
    migrate_db.close()
    db = SqliteQueueDatabase(db_path, pragmas={"journal_mode": "wal"})
    db.bind([Event, Export, ExportCase, Recordings, ReviewSegment, User])

    for name, role in (("boss", "admin"), ("bob", "only_cam1")):
        User.insert(
            username=name, role=role, password_hash=hash_password(f"pw-{name}"),
            password_changed_at=datetime.datetime.now() - datetime.timedelta(minutes=5),
        ).execute()
    # like init_auth: a generated password has no time of a change
    User.insert(
        username="admin", role="admin", password_hash=hash_password("pw-admin")
    ).execute()
    for camera in ("front-door", "cam1"):
        Recordings.insert(
            id=f"r-{camera}",
            camera=camera,
            path=f"{MEDIA}/recordings/{HOUR}/{camera}/00.00.mp4",
            start_time=START,
            end_time=START + 10,
            duration=10,
            stream_type="main",
        ).execute()
    for number in range(2 * SEGMENTS_PER_HOUR):
        Recordings.insert(
            id=f"r-archive-{number}",
            camera=ARCHIVE_CAMERA,
            path=f"{MEDIA}/recordings/archive/{number}.mp4",
            start_time=START + 10 * number,
            end_time=START + 10 * number + 10,
            duration=10,
            stream_type="main",
        ).execute()
    Event.insert(
        id="event1",
        label="person",
        camera="front-door",
        start_time=START + 1,
        end_time=START + 5,
        top_score=1,
        score=1,
        false_positive=False,
        zones=[],
        thumbnail="",
        region=[],
        box=[],
        area=1,
        has_clip=True,
        has_snapshot=True,
        ratio=1,
        plus_id="",
        data={},
    ).execute()
    ReviewSegment.insert(
        id="review1",
        camera="front-door",
        start_time=START + 1,
        end_time=START + 5,
        severity="alert",
        thumb_path="",
        data={},
    ).execute()
    ExportCase.insert(
        id="case1", name="case", description="", created_at=START, updated_at=START
    ).execute()
    Export.insert(
        id="export1",
        camera="front-door",
        name="export",
        date=START,
        video_path=f"{MEDIA}/exports/export1.mp4",
        thumb_path="",
        in_progress=False,
        export_case="case1",
    ).execute()

    class Frames:
        """Stands for the process that holds the newest picture."""

        def get_current_frame(self, camera: str, *_: object) -> np.ndarray:
            return np.zeros((72, 128, 3), np.uint8)

        def get_current_frame_time(self, camera: str) -> float:
            return time.time()

        def get_camera_states(self) -> dict:
            return {}

    with open(CONFIG_FILE) as file:
        config = FrigateConfig(**yaml.safe_load(file))
    app = create_fastapi_app(
        config,
        db,
        None,
        Frames(),
        None,
        None,
        None,
        None,
        None,
        DebugReplayManager(),
        action_log=(
            ActionLogService(log_path, f"{log_path}.head").begin()
            if log_path
            else ActionLogUnavailable("broken")
        ),
    )
    if window:
        views.SWEEP_SECONDS = 0.2
        app.state.action_log_grouping._window = float(window)
    uvicorn.run(app, host="127.0.0.1", port=API_PORT, log_level="error")


def write_files() -> None:
    if any(files for _, _, files in os.walk(MEDIA)):
        sys.exit(f"{MEDIA} is not empty, use a container without mounted video")

    os.makedirs("/tmp/cache", exist_ok=True)
    video = "/tmp/video.mp4"
    ffmpeg = glob.glob("/usr/lib/ffmpeg/*/bin/ffmpeg")[0]
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-f", "lavfi"]
        + ["-i", "testsrc=size=320x240:rate=10:duration=10", "-c:v", "libx264"]
        + ["-g", "10", "-pix_fmt", "yuv420p", video],
        check=True,
    )
    picture = "/tmp/picture.webp"
    with open(picture, "wb") as file:
        file.write(b"PICTURE" * 100)

    paths = {"/exports/export1.mp4": video}
    for camera in CAMERAS:
        paths[f"/clips/{camera}-{START}.123456-abc123.mp4"] = video
        paths[f"/clips/previews/{camera}/{START}.0-{START + 3600}.0.mp4"] = video
        paths[f"/clips/thumbs/{camera}/{START}.1-abc.webp"] = picture
        paths[f"/clips/review/thumb-{camera}-{START}.1-abc.webp"] = picture
        for second in range(20):
            paths[f"/recordings/{HOUR}/{camera}/00.{second:02}.mp4"] = video
    for path, source in paths.items():
        os.makedirs(os.path.dirname(MEDIA + path), exist_ok=True)
        shutil.copy(source, MEDIA + path)

    os.makedirs(f"{MEDIA}/recordings/archive", exist_ok=True)
    for number in range(2 * SEGMENTS_PER_HOUR):
        os.link(
            f"{MEDIA}/exports/export1.mp4", f"{MEDIA}/recordings/archive/{number}.mp4"
        )

    os.makedirs("/tmp/stream/cam1", exist_ok=True)
    with open("/tmp/stream/cam1/index.m3u8", "w") as file:
        file.write("#EXTM3U\n")

    cameras = {
        name: {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/v", "roles": ["detect"]}]
            },
            "detect": {"height": 720, "width": 1280, "fps": 5},
        }
        for name in CAMERAS
    }
    config = {
        "mqtt": {"enabled": False},
        "tls": {"enabled": False},
        "auth": {"failed_login_rate_limit": None, "roles": {"only_cam1": ["cam1"]}},
        "cameras": cameras,
    }
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w") as file:
        # JSON is YAML too
        json.dump(config, file)


def write_nginx_conf() -> None:
    """Do what the nginx run script of the image does at every start."""
    shutil.rmtree("/tmp/nginx", ignore_errors=True)
    shutil.copytree("/usr/local/nginx/conf", NGINX_CONF)
    shutil.copytree(f"{NGINX_SOURCE}/conf", NGINX_CONF, dirs_exist_ok=True)
    os.makedirs("/dev/shm/nginx_cache", exist_ok=True)

    settings = subprocess.run(
        ["python3", f"{NGINX_SOURCE}/get_nginx_settings.py"],
        check=True,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": REPO_ROOT},
    ).stdout
    for template in ("base_path", "listen", "security_headers"):
        out = "security_headers.conf" if template == "security_headers" else f"{template}.conf"
        subprocess.run(
            ["tempio", "-template", f"{NGINX_SOURCE}/templates/{template}.gotmpl"]
            + ["-out", f"{NGINX_CONF}/{out}"],
            input=settings,
            check=True,
        )


class Server:
    """The API and nginx together, with or without a working log."""

    def __init__(self, working_log: bool, window: str = "") -> None:
        folder = tempfile.mkdtemp()
        self.log_path = f"{folder}/log/action_log.db" if working_log else ""
        self.processes = [
            subprocess.Popen(
                [sys.executable, __file__, "--api", self.log_path, window]
            ),
            subprocess.Popen([sys.executable, __file__, "--jsmpeg"]),
            subprocess.Popen(
                ["/usr/local/go2rtc/bin/go2rtc", "-c", json.dumps(GO2RTC_CONFIG)],
                stdout=subprocess.DEVNULL,
            ),
            subprocess.Popen(
                [
                    "nginx",
                    "-e",
                    "/tmp/nginx-error.log",
                    "-c",
                    f"{NGINX_CONF}/nginx.conf",
                ],
                stdout=subprocess.DEVNULL,
            ),
        ]
        for port in (
            API_PORT,
            JSMPEG_PORT,
            RELAY_PORT,
            GO2RTC_PORT,
            INTERNAL_PORT,
            EXTERNAL_PORT,
        ):
            self._wait_for(port)
        self.seen = 0

    def _wait_for(self, port: int) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if any(process.poll() is not None for process in self.processes):
                break
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError(f"Nothing listens on port {port}")

    def stop(self) -> None:
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()

    def new_entries(self, expected: int = 0) -> list[dict]:
        """Entries since the last call, without the sign-ins.

        Waits up to 10 s until the expected number is stored, then a short time
        more, so that an entry too many is seen as well.
        """
        entries: list[dict] = []
        deadline = time.monotonic() + 10
        while True:
            # a finish entry follows the answer, and so does the entry of a view
            enough = len(entries) >= expected or time.monotonic() > deadline
            time.sleep(0.3 if enough else 0.05)
            entries += self._read_entries()
            if enough:
                return entries

    def _read_entries(self) -> list[dict]:
        conn = sqlite3.connect(f"file:{self.log_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM action_log WHERE seq > ? ORDER BY seq", (self.seen,)
        ).fetchall()
        conn.close()
        if rows:
            self.seen = rows[-1]["seq"]
        return [dict(row) for row in rows if not row["action"].startswith("auth.")]


class Answer:
    def __init__(self, raw: bytes) -> None:
        head, _, self.body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin1").split("\r\n")
        self.status = int(lines[0].split()[1])
        self.headers = {
            name.lower(): value
            for name, _, value in (line.partition(": ") for line in lines[1:])
        }
        self.session = next(
            (
                line.partition(": ")[2].split(";")[0]
                for line in lines[1:]
                if line.lower().startswith("set-cookie: frigate_token=")
            ),
            "",
        )

    def lines(self) -> list[str]:
        body, text = self.body, b""
        if self.headers.get("transfer-encoding") == "chunked":
            while body:
                size, _, body = body.partition(b"\r\n")
                length = int(size, 16)
                text, body = text + body[:length], body[length + 2 :]
        else:
            text = body
        return text.decode("latin1").splitlines()

    @property
    def has_file(self) -> bool:
        return any(mark in self.body for mark in (b"ftyp", b"moov", b"PK\x03", b"PIC"))


def send(
    target: str,
    headers: dict[str, str] | None = None,
    *,
    port: int = EXTERNAL_PORT,
    method: str = "GET",
    address: str = "127.0.0.1",
    body: bytes = b"",
) -> Answer:
    """Send the target exactly as given: HTTP libraries would clean it."""
    lines = {"Host": "cctv.local", "Connection": "close", **(headers or {})}
    if body:
        lines["Content-Length"] = str(len(body))
    head = f"{method} {target} HTTP/1.1\r\n" + "".join(
        f"{name}: {value}\r\n" for name, value in lines.items()
    )
    with socket.create_connection((address, port), 60) as connection:
        connection.sendall(head.encode("latin1") + b"\r\n" + body)
        raw = b""
        while chunk := connection.recv(1 << 20):
            raw += chunk
    return Answer(raw)


def open_websocket(
    target: str, headers: dict[str, str] | None = None, port: int = EXTERNAL_PORT
) -> int:
    """Shake hands like a browser; return the status, 101 when it worked."""
    lines = {
        "Host": "cctv.local",
        "Origin": "http://cctv.local",
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        **(headers or {}),
    }
    head = f"GET {target} HTTP/1.1\r\n" + "".join(
        f"{name}: {value}\r\n" for name, value in lines.items()
    )
    with socket.create_connection(("127.0.0.1", port), 20) as connection:
        connection.sendall(head.encode() + b"\r\n")
        return int(connection.recv(1000).split()[1])


def sign_in(name: str, password: str = "") -> dict[str, str]:
    answer = send(
        "/api/login",
        {"Content-Type": "application/json", "X-CSRF-TOKEN": "1"},
        method="POST",
        body=json.dumps({"user": name, "password": password or f"pw-{name}"}).encode(),
    )
    assert answer.status == 200, answer.status
    # the answer sets a cookie for the known device too
    return {"Cookie": answer.session}


class NginxTestCase(unittest.TestCase):
    WORKING_LOG = True
    WINDOW = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = Server(cls.WORKING_LOG, cls.WINDOW)
        cls.addClassCleanup(cls.server.stop)
        cls.boss = sign_in("boss")
        cls.bob = sign_in("bob")
        cls.export_count = 0

    def new_export(self) -> str:
        """A file nobody asked for yet, so tests do not share a group."""
        type(self).export_count += 1
        name = f"/exports/{type(self).__name__}{self.export_count}.mp4"
        shutil.copy("/tmp/video.mp4", MEDIA + name)
        return name

    def play(self, camera: str, start: int, end: int) -> tuple[int, int]:
        """Play a range like the browser; return the segments and requests."""
        base = f"/vod/{camera}/start/{start}/end/{end}"
        master = send(f"{base}/master.m3u8", self.boss)
        self.assertEqual(master.status, 200)
        requests = 1
        playlists = [x for x in master.lines() if x and not x.startswith("#")]
        segments = 0
        for playlist in playlists:
            answer = send(f"{base}/{playlist.split('/')[-1]}", self.boss)
            self.assertEqual(answer.status, 200)
            requests += 1
            for line in answer.lines():
                if line and not line.startswith("#"):
                    segment = send(f"{base}/{line.split('/')[-1]}", self.boss)
                    self.assertEqual(segment.status, 200)
                    self.assertIn(b"moof", segment.body)
                    segments += 1
        return segments, requests + segments


class TestWorkingLog(NginxTestCase):
    def setUp(self) -> None:
        self.server.new_entries()

    def assert_entries(self, count: int, message: str) -> list[dict]:
        entries = self.server.new_entries(count)
        self.assertEqual(len(entries), count, f"{message}: {entries}")
        return entries

    def test_every_spelling_of_a_path_is_recorded(self) -> None:
        name = self.new_export()
        size = os.path.getsize(MEDIA + name)
        for target in (
            name,
            f"/{name}",
            f"//{name}",
            name.replace("/exports/", "/exports//"),
            name.replace("/exports/", "/%2Fexports/"),
            name.replace("/exports/", "/exports%2F"),
            name.replace("/exports/", "/%65xports/"),
            f"http://cctv.local{name}",
            f"http://other/{name}",
            f"{name}?token=SECRET",
        ):
            for port in (EXTERNAL_PORT, INTERNAL_PORT):
                answer = send(target, self.boss, port=port)
                self.assertEqual((answer.status, len(answer.body)), (200, size))
                (entry,) = self.assert_entries(1, f"{target} on {port}")
                self.assertEqual(entry["action"], "download.export")
                self.assertNotIn("SECRET", str(entry))

        for target in (f"/.{name}", f"/x/..{name}", f"/x/%2e%2e{name}"):
            self.assertEqual(send(target, self.boss).status, 403, target)
            self.assert_entries(target == f"/.{name}", "one refusal")
            self.assertEqual(send(target, port=INTERNAL_PORT).status, 200, target)
            self.assert_entries(1, target)

    def test_ranges(self) -> None:
        name = self.new_export()
        size = os.path.getsize(MEDIA + name)
        first = send(name, self.boss)
        self.assert_entries(1, "whole file")
        send(name, self.boss)
        self.assert_entries(1, "whole file again")

        etag = first.headers["etag"]
        date = first.headers["last-modified"]
        for headers in (
            {"Range": "bytes=500-"},
            {"Range": "bytes=500-", "If-Range": etag},
            {"Range": "bytes=500-", "If-Range": date},
        ):
            answer = send(name, {**self.boss, **headers})
            self.assertEqual((answer.status, len(answer.body)), (206, size - 500))
            self.assert_entries(0, f"later part {headers}")

        for headers in (
            {"Range": "bytes=1-,0-"},
            {"Range": "bytes=1-,1-"},
            {"Range": "bytes=1-1,0-"},
            {"Range": "bytes = 1-"},
            {"Range": "bytes=1-", "If-Range": '"other"'},
            {"Range": "bytes=1-", "If-Range": "Wed, 01 Jan 2020 00:00:00 GMT"},
        ):
            answer = send(name, {**self.boss, **headers})
            self.assertEqual((answer.status, len(answer.body)), (200, size), headers)
            self.assert_entries(1, f"whole file through {headers}")

    def test_parts_only_and_one_byte_first(self) -> None:
        name = self.new_export()
        send(name, {**self.boss, "Range": "bytes=1-500"})
        (entry,) = self.assert_entries(1, "first part")
        self.assertEqual(
            json.loads(entry["details"]), {"byte_start": 1, "byte_end": 500}
        )
        send(name, {**self.boss, "Range": "bytes=501-"})
        self.assert_entries(0, "second part")

        name = self.new_export()
        send(name, {**self.boss, "Range": "bytes=0-0"})
        (entry,) = self.assert_entries(1, "one byte")
        self.assertEqual(json.loads(entry["details"]), {"byte_start": 0, "byte_end": 0})

    def test_the_internal_port_keeps_addresses_apart(self) -> None:
        name = self.new_export()
        own_address = socket.gethostbyname(socket.gethostname())
        self.assertNotEqual(own_address, "127.0.0.1")
        send(name, port=INTERNAL_PORT)
        send(name, {"Range": "bytes=1-"}, port=INTERNAL_PORT, address=own_address)

        entries = self.assert_entries(2, "two addresses")
        self.assertEqual([e["ip"] for e in entries], ["127.0.0.1", own_address])
        for entry in entries:
            self.assertEqual(entry["actor_kind"], "internal_port")
            self.assertIsNone(entry["actor"])

    def test_head_is_not_a_download(self) -> None:
        name = self.new_export()
        self.assertEqual(send(name, self.boss, method="HEAD").status, 200)
        for target in (CLIP, "/api/cases/case1/download"):
            answer = send(target, self.boss, method="HEAD")
            self.assertEqual((answer.status, answer.body), (200, b""), target)
            self.assertNotIn("content-length", answer.headers)
        self.assert_entries(0, "HEAD")
        send(name, {**self.boss, "Range": "bytes=1-"})
        self.assert_entries(1, "download after HEAD")

    def test_cameras_and_archive_hours(self) -> None:
        for camera in CAMERAS:
            for second in range(20):
                path = f"/recordings/{HOUR}/{camera}/00.{second:02}.mp4"
                self.assertEqual(send(path, self.boss).status, 200)
            (entry,) = self.assert_entries(1, "one hour of one camera")
            self.assertEqual(entry["action"], "download.recording")
            self.assertEqual(entry["camera"], camera)
            self.assertEqual(entry["object_id"], f"{HOUR}/{camera}/00.00.mp4")
            self.assertEqual(entry["range_start"], START * 1000)

            send(f"/clips/{camera}-{START}.123456-abc123.mp4", self.boss)
            (entry,) = self.assert_entries(1, "clip")
            self.assertEqual(
                (entry["action"], entry["camera"]), ("download.clip", camera)
            )

    def test_pictures_and_previews_are_grouped_by_camera(self) -> None:
        for camera in ("cam1", "front-door-2"):
            for _ in range(3):
                for path in (
                    f"/clips/previews/{camera}/{START}.0-{START + 3600}.0.mp4",
                    f"/clips/thumbs/{camera}/{START}.1-abc.webp",
                    f"/clips/review/thumb-{camera}-{START}.1-abc.webp",
                ):
                    self.assertEqual(send(path, self.boss).status, 200, path)
            (entry,) = self.assert_entries(1, "pictures of one camera")
            self.assertEqual(
                (entry["action"], entry["camera"], entry["object_id"]),
                ("view.images", camera, None),
            )

    def test_folders(self) -> None:
        self.assertEqual(send("/exports/", self.boss).status, 200)
        self.assertEqual(send(f"/recordings/{HOUR}/", self.boss).status, 200)
        self.assertEqual(send(f"/recordings/{HOUR}", self.boss).status, 301)
        entries = self.assert_entries(2, "folders")
        self.assertEqual([e["action"] for e in entries], ["view.files"] * 2)

    def test_a_flagged_picture_is_a_download_each_time(self) -> None:
        clip = f"/clips/thumbs/front_door/{START}.1-abc.webp"
        event = "/api/events/event1/thumbnail.jpg"
        for target, count in ((clip, 1), (event, 2)):
            send(target, self.boss)
            self.server.new_entries()
            for flag in ("download=true", "download=1"):
                for _ in range(2):
                    send(f"{target}?{flag}", self.boss)
                    entries = self.assert_entries(count, target)
                    self.assertEqual(entries[0]["action"], "download.image")
            send(target, self.boss)
            self.assert_entries(0, "the view has its entry already")

    def test_an_hour_of_archive(self) -> None:
        segments, _ = self.play(ARCHIVE_CAMERA, START, START + 3600)
        self.assertEqual(segments, SEGMENTS_PER_HOUR)
        (entry,) = self.assert_entries(1, "360 segments")
        self.assertEqual(
            (entry["action"], entry["phase"], entry["result"], entry["camera"]),
            ("view.archive", "start", "ok", ARCHIVE_CAMERA),
        )
        hour_ms = (START * 1000, (START + 3600) * 1000)
        self.assertEqual((entry["range_start"], entry["range_end"]), hour_ms)

        # inside the hour, also through the address with the date
        for target in (
            f"/vod/{ARCHIVE_CAMERA}/start/{START + 60}/end/{START + 70}",
            f"/vod/2025-12/28/20/{ARCHIVE_CAMERA}/UTC",
        ):
            answer = send(f"{target}/master.m3u8", self.boss)
            self.assertEqual(answer.status, 200, target)
            self.assert_entries(0, target)
        for target, first_hour in (
            (f"/vod/2025-12/28/21/{ARCHIVE_CAMERA}/UTC", 1),
            # one o'clock in Ashgabat is eight in the evening in UTC
            (f"/vod/2025-12/29/1/{ARCHIVE_CAMERA}/Asia,Ashgabat", None),
            (f"/vod/{ARCHIVE_CAMERA}/start/{START + 3600}/end/{START + 7200}", None),
        ):
            answer = send(f"{target}/master.m3u8", self.boss)
            self.assertEqual(answer.status, 200, target)
            entries = self.assert_entries(first_hour is not None, target)
            if entries:
                self.assertEqual(entries[0]["range_start"], hour_ms[1])
                self.assertEqual(entries[0]["range_end"], hour_ms[1] + 3_600_000)

        # an event belongs to the hour it is in
        send("/vod/event/event1/master.m3u8", port=INTERNAL_PORT)
        (entry,) = self.assert_entries(1, "event")
        self.assertEqual(entry["camera"], "front-door")
        self.assertEqual((entry["range_start"], entry["range_end"]), hour_ms)

    def test_every_kind_of_live_video(self) -> None:
        for port, headers, actor in (
            (EXTERNAL_PORT, self.boss, "boss"),
            (INTERNAL_PORT, {}, None),
        ):
            for _ in range(3):
                for target in (
                    "/live/mse/api/ws?src=cam1",
                    "/live/webrtc/api/ws?src=cam1",
                    "/live/jsmpeg/cam1",
                ):
                    self.assertEqual(open_websocket(target, headers, port), 101, target)
                for target in ("/stream/cam1/index.m3u8", "/api/cam1/latest.jpg"):
                    answer = send(target, headers, port=port)
                    self.assertEqual(answer.status, 200, target)
            entries = self.assert_entries(5, f"live video on {port}")
            self.assertEqual(
                [json.loads(entry["details"])["kind"] for entry in entries],
                ["mse", "webrtc", "jsmpeg", "hls", "latest"],
            )
            for entry in entries:
                self.assertEqual(
                    (entry["action"], entry["phase"], entry["camera"], entry["actor"]),
                    ("view.live", "single", "cam1", actor),
                )

        # Home Assistant: the same kind, another way
        send("/api/go2rtc/webrtc?src=cam1", self.boss, method="POST", body=b"x")
        self.assert_entries(0, "webrtc again")

        for target in (
            "/live/mse/api/ws?src=front-door",
            "/live/webrtc/api/ws?src=front-door",
            "/live/jsmpeg/front-door",
        ):
            for _ in range(2):
                open_websocket(target, self.bob)
            (entry,) = self.assert_entries(1, target)
            self.assertEqual(
                (entry["action"], entry["result"], entry["actor"], entry["camera"]),
                ("access.denied", "denied", "bob", "front-door"),
            )

    def test_a_refused_archive(self) -> None:
        for _ in range(3):
            answer = send(
                f"/vod/front-door/start/{START}/end/{START + 10}/master.m3u8", self.bob
            )
            self.assertNotEqual(answer.status, 200)
        (entry,) = self.assert_entries(1, "archive of a foreign camera")
        self.assertEqual(
            (entry["action"], entry["actor"], entry["camera"]),
            ("access.denied", "bob", "front-door"),
        )

    def test_a_locked_log_holds_up_no_view(self) -> None:
        blocker = sqlite3.connect(self.server.log_path, isolation_level=None)
        blocker.execute("BEGIN IMMEDIATE")
        for target in (
            f"/vod/front-door/start/{START}/end/{START + 9}/master.m3u8",
            f"/clips/thumbs/1-gate/{START}.1-abc.webp",
            "/api/front_door/latest.jpg",
        ):
            started = time.monotonic()
            self.assertEqual(send(target, self.boss).status, 200, target)
            self.assertLess(time.monotonic() - started, 1, target)
        started = time.monotonic()
        self.assertEqual(open_websocket("/live/jsmpeg/1-gate", self.boss), 101)
        self.assertLess(time.monotonic() - started, 1)
        blocker.execute("ROLLBACK")
        blocker.close()
        time.sleep(1)
        cameras = {entry["camera"] for entry in self.server.new_entries()}
        self.assertLessEqual({"front_door", "1-gate"}, cameras)

    def test_a_missing_file_is_not_handed_out(self) -> None:
        self.assertEqual(send("/exports/gone.mp4", self.boss).status, 404)
        (entry,) = self.assert_entries(1, "missing file")
        self.assertEqual(entry["result"], "error")

    def test_forged_headers_change_nothing(self) -> None:
        forged = {
            "X-Forwarded-For": "6.6.6.6",
            "X-Real-IP": "6.6.6.6",
            "X-Original-Range": "bytes=5-",
            "X-Original-If-Range": '"x"',
            "X-Original-URL": "/nothing",
            "X-Original-Method": "HEAD",
            "X-Server-Port": str(INTERNAL_PORT),
            "Remote-User": "forged",
            "Remote-Role": "viewer",
        }
        name = self.new_export()
        for target, count in ((name, 1), (CLIP, 2)):
            send(target, {**self.boss, **forged})
            for entry in self.assert_entries(count, target):
                self.assertEqual(
                    (entry["actor"], entry["role"], entry["ip"]),
                    ("boss", "admin", "127.0.0.1"),
                )
        self.assertEqual(send(name, forged).status, 401)
        (entry,) = self.assert_entries(1, "no session")
        self.assertEqual(
            (entry["action"], entry["actor_kind"], entry["actor"], entry["ip"]),
            ("access.denied", "unknown", None, "127.0.0.1"),
        )

    def test_api_downloads(self) -> None:
        for target, action, object_id in (
            (CLIP, "download.clip", None),
            ("/api/events/event1/clip.mp4", "download.clip", "event1"),
            ("/api/review/review1/clip.mp4", "download.clip", "review1"),
            ("/api/cases/case1/download", "download.case", "case1"),
        ):
            for port, kind, actor in (
                (EXTERNAL_PORT, "user", "boss"),
                (INTERNAL_PORT, "internal_port", None),
            ):
                headers = self.boss if port == EXTERNAL_PORT else {}
                answer = send(f"{target}?token=SECRET", headers, port=port)
                self.assertEqual(answer.status, 200, target)
                self.assertTrue(answer.has_file, target)

                start, finish = self.assert_entries(2, target)
                self.assertEqual(start["request_id"], finish["request_id"])
                self.assertEqual((start["phase"], start["result"]), ("start", "ok"))
                self.assertEqual(
                    (finish["phase"], finish["result"]), ("finish", "issued")
                )
                for entry in (start, finish):
                    self.assertEqual(entry["action"], action)
                    self.assertEqual(entry["object_id"], object_id)
                    self.assertEqual(entry["actor_kind"], kind)
                    self.assertEqual(entry["actor"], actor)
                    self.assertEqual(entry["ip"], "127.0.0.1")
                    self.assertNotIn("SECRET", str(entry))
                    if object_id in ("event1", "review1"):
                        self.assertEqual(finish["range_start"], (START + 1) * 1000)
                        self.assertEqual(finish["range_end"], (START + 5) * 1000)
                    if action == "download.clip":
                        self.assertEqual(entry["camera"], "front-door")

    def test_refusals(self) -> None:
        clip = f"/clips/front-door-{START}.123456-abc123.mp4"
        for target, camera in (
            (f"/recordings/{HOUR}/front-door/00.00.mp4", "front-door"),
            (f"//recordings/{HOUR}/front-door-2/00.00.mp4", "front-door-2"),
            ("/exports/export1.mp4", "front-door"),
            (clip, "front-door"),
            (CLIP, "front-door"),
            ("/api/events/event1/clip.mp4", "front-door"),
            ("/api/review/review1/clip.mp4", "front-door"),
        ):
            answer = send(target, self.bob)
            self.assertEqual(answer.status, 403, target)
            self.assertFalse(answer.has_file, target)
            entries = self.server.new_entries()
            self.assertTrue(entries, target)
            self.assertEqual(entries[-1]["result"], "denied", target)
            for entry in entries:
                self.assertEqual(entry["actor"], "bob", target)
                self.assertEqual(entry["camera"], camera, target)

        send(f"/recordings/{HOUR}/front-door/00.01.mp4", self.bob)
        self.assert_entries(0, "second refusal for the same camera")


class TestFirstPassword(NginxTestCase):
    """The generated password opens nothing but the screen that changes it."""

    def change(self, session: dict[str, str], body: dict[str, str]) -> Answer:
        return send(
            "/api/users/admin/password",
            {**session, "Content-Type": "application/json", "X-CSRF-TOKEN": "1"},
            method="PUT",
            body=json.dumps(body).encode(),
        )

    def test_everything_waits_for_the_new_password(self) -> None:
        session = sign_in("admin")
        for target in (
            "/api/config",
            "/api/assets/latest.jpg",
            "/api/locales/latest.jpg",
            "/assets/../api/config",
            "/assets/%2e%2e/api/config",
            f"/recordings/{HOUR}/cam1/00.00.mp4",
            "/exports/export1.mp4",
            f"{VOD}/master.m3u8",
        ):
            answer = send(target, session)
            self.assertEqual(answer.status, 403, target)
            self.assertEqual(
                answer.headers.get("x-password-change-required"), "true", target
            )
            self.assertFalse(answer.has_file, target)
        for target in ("/ws", "/live/jsmpeg/cam1", "/live/mse/api/ws?src=cam1"):
            self.assertEqual(open_websocket(target, session), 403, target)

        # the document of the interface needs no session at all
        self.assertEqual(send("/", session).status, 200)
        profile = send("/api/profile", session)
        self.assertEqual(profile.status, 200)
        content = json.loads("".join(profile.lines()))
        self.assertIs(content["password_change_required"], True)
        self.assertEqual(content["allowed_cameras"], [])

        password = "sunny-Harbor-92-lamp"
        for body, status in (
            ({"password": password}, 400),
            ({"password": password, "old_password": "wrong"}, 401),
            ({"password": "pw-admin", "old_password": "pw-admin"}, 400),
            ({"password": "password1234", "old_password": "pw-admin"}, 400),
        ):
            self.assertEqual(self.change(session, body).status, status, body)
        self.assertEqual(send("/api/config", session).status, 403)

        answer = self.change(
            session, {"password": password, "old_password": "pw-admin"}
        )
        self.assertEqual(answer.status, 200)
        # the answer carries the session that goes on
        session = {"Cookie": answer.session}
        self.assertEqual(send("/api/config", session).status, 200)
        # the interface asks again at once; nginx keeps answers for 5 s
        profile = send("/api/profile", {**session, "X-CACHE-BYPASS": "1"})
        content = json.loads("".join(profile.lines()))
        self.assertIs(content["password_change_required"], False)
        self.assertEqual(
            send("/api/config", sign_in("admin", password)).status, 200
        )


class TestSlowClients(NginxTestCase):
    """Timeouts must not end what only takes long."""

    PAUSE = 25

    def test_a_paused_download_goes_on(self) -> None:
        name = f"/exports/paused{time.time_ns()}.mp4"
        size = 64 << 20
        with open(MEDIA + name, "wb") as file:
            file.truncate(size)
        self.addCleanup(os.remove, MEDIA + name)
        head = f"GET {name} HTTP/1.1\r\nHost: cctv.local\r\nConnection: close\r\n"
        head += f"Cookie: {self.boss['Cookie']}\r\n\r\n"
        with socket.socket() as connection:
            # a small window, so nginx soon waits for the reader
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 16)
            connection.settimeout(60)
            connection.connect(("127.0.0.1", EXTERNAL_PORT))
            connection.sendall(head.encode())
            received = connection.recv(1000)
            self.assertIn(b" 200 ", received)
            time.sleep(self.PAUSE)
            total = len(received) - received.index(b"\r\n\r\n") - 4
            while chunk := connection.recv(1 << 20):
                total += len(chunk)
        self.assertEqual(total, size)

    def test_an_upload_survives_a_gap_in_the_network(self) -> None:
        body = json.dumps({"password": "x" * 2000}).encode()
        head = "PUT /api/users/nobody/password HTTP/1.1\r\nHost: cctv.local\r\n"
        head += f"Cookie: {self.boss['Cookie']}\r\nX-CSRF-TOKEN: 1\r\n"
        head += "Content-Type: application/json\r\nConnection: close\r\n"
        head += f"Content-Length: {len(body)}\r\n\r\n"
        with socket.create_connection(("127.0.0.1", EXTERNAL_PORT), 60) as connection:
            connection.sendall(head.encode() + body[:500])
            time.sleep(self.PAUSE)
            connection.sendall(body[500:])
            # the API read all of it and does not know this user
            self.assertEqual(int(connection.recv(1000).split()[1]), 404)


class TestSlowAuth(NginxTestCase):
    """The check before a download may take long; nginx has to wait for it."""

    def test_a_busy_disk_delays_a_download_and_does_not_break_it(self) -> None:
        # an API that stands still is what nginx sees while the disk does
        api = self.server.processes[0]
        api.send_signal(signal.SIGSTOP)
        timer = threading.Timer(12, api.send_signal, (signal.SIGCONT,))
        timer.start()
        self.addCleanup(timer.join)
        answer = send(self.new_export(), self.boss)
        self.assertEqual(answer.status, 200)
        self.assertTrue(answer.has_file)

    def test_a_locked_log_refuses_instead_of_an_error_of_nginx(self) -> None:
        names = [self.new_export() for _ in range(6)]
        lock = sqlite3.connect(self.server.log_path, isolation_level=None)
        self.addCleanup(lock.close)
        lock.execute("BEGIN EXCLUSIVE")
        answers: list[tuple[int, float]] = []

        def download(name: str) -> None:
            start = time.monotonic()
            status = send(name, self.boss).status
            answers.append((status, time.monotonic() - start))

        threads = [threading.Thread(target=download, args=(name,)) for name in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        lock.execute("ROLLBACK")
        self.assertEqual({status for status, _ in answers}, {403}, answers)


class TestEndOfGroups(NginxTestCase):
    """A server of its own whose groups end after two seconds of silence."""

    WINDOW = "2"

    def finish_of(self, entries: list[dict], camera: str) -> dict:
        start, finish = (e for e in entries if e["camera"] == camera)
        self.assertEqual((start["phase"], finish["phase"]), ("start", "finish"))
        self.assertEqual(start["request_id"], finish["request_id"])
        self.assertEqual(start["range_start"], finish["range_start"])
        return json.loads(finish["details"])

    def test_the_sweep_and_the_shutdown_write_the_finish(self) -> None:
        self.server.new_entries()
        segments, requests = self.play(ARCHIVE_CAMERA, START, START + 3600)
        last = time.time() * 1000
        self.assertEqual(segments, SEGMENTS_PER_HOUR)
        for second in (0, 1, 2, 2):
            send(f"/recordings/{HOUR}/cam1/00.{second:02}.mp4", self.boss)
        time.sleep(4)

        # no further request came
        entries = self.server.new_entries()
        self.assertEqual(len(entries), 4, entries)
        details = self.finish_of(entries, ARCHIVE_CAMERA)
        # the playlists count too
        self.assertEqual(details["requests"], requests)
        self.assertLess(abs(details["last_request_ms"] - last), 2000)
        details = self.finish_of(entries, "cam1")
        self.assertEqual((details["files"], details["requests"]), (3, 4))

        self.assertEqual(send(f"{VOD}/master.m3u8", self.boss).status, 200)
        self.server.stop()
        details = self.finish_of(self.server.new_entries(), "cam1")
        self.assertEqual(details["requests"], 1)


class TestBrokenLog(NginxTestCase):
    WORKING_LOG = False

    def test_downloads_stop_without_a_single_byte(self) -> None:
        for path in (
            "/exports/export1.mp4",
            f"/recordings/{HOUR}/cam1/00.00.mp4",
            f"/clips/cam1-{START}.123456-abc123.mp4",
        ):
            for target in (path, f"/{path}"):
                for headers in ({}, {"Range": "bytes=5-"}):
                    answer = send(target, {**self.boss, **headers})
                    self.assertEqual(answer.status, 403, target)
                    self.assertFalse(answer.has_file, target)
            for target in (path, f"/.{path}"):
                answer = send(target, port=INTERNAL_PORT)
                self.assertEqual(answer.status, 403, target)
                self.assertFalse(answer.has_file, target)

        for target in (
            CLIP,
            "/api/events/event1/clip.mp4",
            "/api/review/review1/clip.mp4",
            "/api/cam1/person/clip.mp4",
            "/api/cases/case1/download",
        ):
            answer = send(target, self.boss)
            self.assertEqual(answer.status, 503, target)
            self.assertFalse(answer.has_file, target)

    def test_viewing_goes_on(self) -> None:
        for target in (
            f"{VOD}/master.m3u8",
            f"{VOD}/seg-1-v1.m4s",
            f"/clips/previews/cam1/{START}.0-{START + 3600}.0.mp4",
            f"/clips/thumbs/cam1/{START}.1-abc.webp",
            f"/api/cam1/recordings/{START + 1}/snapshot.jpg",
        ):
            answer = send(target, self.boss)
            self.assertEqual(answer.status, 200, target)
            self.assertTrue(answer.body, target)
        for target in ("/live/jsmpeg/cam1", "/live/mse/api/ws?src=cam1"):
            self.assertEqual(open_websocket(target, self.boss), 101, target)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--api"]:
        run_api(*sys.argv[2:4])
    elif sys.argv[1:2] == ["--jsmpeg"]:
        run_jsmpeg()
    else:
        write_files()
        write_nginx_conf()
        unittest.main(verbosity=2)
