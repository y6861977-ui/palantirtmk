"""An invented, healthy server with two cameras, and a switch for every fault.

Answers the addresses that site_check.py uses, in the form of the real program.
As a command it serves until it is stopped: fake_site.py PORT [FAULT...]
"""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

USER, PASSWORD = "admin", "invented-password"
SEGMENT_MB_PER_HOUR = 900.0


class World:
    """The state the server tells about; tests change its fields."""

    def __init__(self) -> None:
        now = time.time()
        self.faults: set[str] = set()
        self.role = "admin"
        # recorded times of each camera: two days without a hole
        self.spans: dict[str, list[tuple[float, float]]] = {
            "kassa": [(now - 2 * 86400, now + 86400)],
            "sklad": [(now - 2 * 86400, now + 86400)],
        }
        self.seen: list[str] = []
        self.unplayable: list[tuple[float, float]] = []
        # answers of another form, by a part of the address
        self.odd: dict[str, Any] = {}

    def has(self, fault: str) -> bool:
        """Is this fault switched on? They hit the camera "sklad" only."""
        return fault in self.faults

    def config(self) -> dict[str, Any]:
        """/api/config, reduced to what the tool reads."""
        cameras = {}
        for name in self.spans:
            bad = name == "sklad"
            inputs = [{"roles": ["record"]}, {"roles": ["detect"]}]
            if bad and self.has("one-stream"):
                inputs = [{"roles": ["record", "detect"]}]
            size = (1280, 720) if bad and self.has("wrong-size") else (640, 360)
            cameras[name] = {
                "enabled": not (bad and self.has("camera-off")),
                "friendly_name": "Касса <1>" if name == "kassa" else None,
                "ffmpeg": {"inputs": inputs},
                "detect": {"width": size[0], "height": size[1], "fps": 5},
                "record": {
                    "enabled": not (bad and self.has("record-off")),
                    "continuous": {
                        "days": 0 if bad and self.has("motion-only") else 14
                    },
                },
            }
        return {"cameras": cameras, "safe_mode": self.has("safe-mode")}

    def stats(self) -> dict[str, Any]:
        """/api/stats, reduced to what the tool reads."""
        cameras = {}
        for name in self.spans:
            bad = name == "sklad"
            cameras[name] = {
                "camera_fps": 2.0 if bad and self.has("few-frames") else 5.0,
                "skipped_pct": 30.0 if bad and self.has("skipped") else 0.0,
                "dropped_pct": 30.0 if bad and self.has("dropped") else 0.0,
                "record": {
                    "status": "error"
                    if bad and self.has("record-error")
                    else "recording"
                },
            }
        total = 300_000.0 if self.has("small-disk") else 1_900_000.0
        return {
            "cameras": cameras,
            "service": {
                "retention_unmet": self.has("retention"),
                "storage": {
                    "/media/frigate/recordings": {
                        "total": total,
                        "used": 90_000.0,
                        "free": total - 90_000.0,
                    },
                    "/dev/shm": {
                        "total": 64.0 if self.has("small-shm") else 512.0,
                        "min_shm": 130,
                    },
                },
            },
        }

    def probe(self, name: str) -> list[dict[str, Any]]:
        """/api/ffprobe of a camera."""
        bad = name == "sklad"

        def stream(width: int, height: int, fps: str) -> dict[str, Any]:
            video = {
                "codec_type": "video",
                "codec_name": "h264",
                "width": width,
                "height": height,
                "avg_frame_rate": fps,
            }
            return {"return_code": 0, "stderr": [], "stdout": {"streams": [video]}}

        main = stream(1920, 1080, "25/1")
        sub = stream(640, 360, "2/1" if bad and self.has("slow-stream") else "5/1")
        if bad and self.has("one-stream"):
            return [stream(640, 360, "5/1")]
        if bad and self.has("no-fps"):
            sub = stream(640, 360, "0/0")
        if bad and self.has("dead-stream"):
            sub = {"return_code": 1, "stderr": ["rtsp://*:*@camera"], "stdout": ""}
        return [main, sub]

    def clipped(self, name: str, after: float, before: float) -> list[dict[str, Any]]:
        """Spans as the real address cuts them."""
        return [
            {
                "start_time": max(begin, after),
                "end_time": min(end, before, time.time()),
                "streams": ["main"],
            }
            for begin, end in self.spans[name]
            if begin < min(before, time.time()) and end > after
        ]

    def summary(self, name: str) -> list[dict[str, Any]]:
        """Recorded seconds by day and hour, in UTC."""
        days: dict[str, dict[str, float]] = {}
        for begin, end in self.spans[name]:
            end = min(end, time.time())
            while begin < end:
                stop = min(end, (begin // 3600 + 1) * 3600)
                day, hour = time.strftime("%Y-%m-%d %H", time.gmtime(begin)).split()
                hours = days.setdefault(day, {})
                hours[hour] = hours.get(hour, 0) + stop - begin
                begin = stop
        return [
            {
                "day": day,
                "hours": [{"hour": h, "duration": d} for h, d in hours.items()],
            }
            for day, hours in days.items()
        ]

    def storage(self) -> dict[str, Any]:
        """/api/recordings/storage."""
        found = {}
        for name in self.spans:
            hours = (
                sum(
                    hour["duration"]
                    for day in self.summary(name)
                    for hour in day["hours"]
                )
                / 3600
            )
            usage = hours * SEGMENT_MB_PER_HOUR
            found[name] = {
                "usage": usage,
                "bandwidth": SEGMENT_MB_PER_HOUR,
                "streams": {"main": {"usage": usage, "bandwidth": SEGMENT_MB_PER_HOUR}},
            }
        return found

    def action_log(self) -> dict[str, Any]:
        """/api/action_log/status."""
        states = ("unavailable", "not_writing", "tampered", "losses", "check_error")
        state = next((s for s in states if self.has(f"log-{s}")), "ok")
        return {
            "state": state,
            "timezone": "UTC" if self.has("log-zone") else "Asia/Ashgabat",
            "lost_entries": 0,
            "head": {"seq": 120},
            "check": {"running": self.has("log-busy")},
        }


class Handler(BaseHTTPRequestHandler):
    """Routes of the invented server."""

    world: World

    def log_message(self, *_: Any) -> None:
        """Stay quiet."""

    def answer(self, body: Any, status: int = 200, cookie: str | None = None) -> None:
        """Send JSON or raw bytes."""
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        """Sign in."""
        self.world.seen.append(f"POST {self.path}")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/login" and body == {"user": USER, "password": PASSWORD}:
            self.answer({}, cookie="frigate_token=secret-token; HttpOnly")
        else:
            self.answer({"message": "Login failed"}, 401)

    def do_GET(self) -> None:
        """Everything else; needs the session."""
        world = self.world
        world.seen.append(f"GET {self.path}")
        if "frigate_token=secret-token" not in self.headers.get("Cookie", ""):
            return self.answer({}, 401)
        parts = urlsplit(self.path)
        path, query = unquote(parts.path), parse_qs(parts.query)
        words = path.strip("/").split("/")
        if path == "/api/profile":
            return self.answer({"username": USER, "role": world.role})
        for part, body in world.odd.items():
            if part in unquote(self.path):
                return self.answer(body)
        if path == "/api/config":
            return self.answer(world.config())
        if path == "/api/stats":
            return self.answer(world.stats())
        if path == "/api/ffprobe":
            return self.answer(world.probe(query["paths"][0].partition(":")[2]))
        if path == "/api/recordings/storage":
            return self.answer(world.storage())
        if path == "/api/action_log/status":
            return self.answer(world.action_log())
        if path.endswith("/recordings/coverage"):
            if world.has("no-coverage"):
                return self.answer({}, 500)
            after, before = float(query["after"][0]), float(query["before"][0])
            return self.answer({"spans": world.clipped(words[1], after, before)})
        if path.endswith("/recordings/summary"):
            return self.answer(world.summary(words[1]))
        if path.startswith("/vod/"):
            begin, end = float(words[3]), float(words[5])
            broken = world.has("archive-broken") and words[1] == "sklad"
            broken = broken or any(b < end and e > begin for b, e in world.unplayable)
            if broken or not world.clipped(words[1], begin, end):
                return self.answer({}, 404)
            if path.endswith("master.m3u8"):
                return self.answer(b"#EXTM3U\n#EXT-X-STREAM-INF:X\nindex-v1.m3u8\n")
            if path.endswith(".m3u8"):
                return self.answer(b"#EXTM3U\n#EXTINF:10,\nseg-1-v1.ts\n")
            return self.answer(b"v" * 5000)
        return self.answer({}, 404)


def serve(port: int = 0) -> tuple[ThreadingHTTPServer, World]:
    """Start the server in a thread; without TLS, the real one has it."""
    world = World()
    handler = type("Bound", (Handler,), {"world": world})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, world


if __name__ == "__main__":
    _, started = serve(int(sys.argv[1]))
    started.faults.update(sys.argv[2:])
    while True:
        time.sleep(60)
