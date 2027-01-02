"""Action log check of commands and exports with the real programs.

Starts the API, the dispatcher, the WebSocket server, and the MQTT client of
this repository behind the nginx of the product image, together with a real
MQTT broker and real ffmpeg exports, then compares every action with what the
log file holds. Only the camera (ONVIF), the picture source, the restart, and
the language model are stand-ins. Not part of the unit test suite; run it only
in a throwaway container without any mounted video. The image has no MQTT
broker, so mount one, for example an unpacked Debian 12 mosquitto package:

    docker run --rm -v "$PWD":/workspace -w /workspace --shm-size 256m \
        -v /path/to/mosquitto-root:/mosquitto:ro \
        --entrypoint python3 <product image> \
        testing-scripts/action_log_commands_integration.py
"""

import datetime
import glob
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any

import action_log_nginx_integration as base
from action_log_nginx_integration import (
    CONFIG_FILE,
    EXTERNAL_PORT,
    INTERNAL_PORT,
    MEDIA,
    REPO_ROOT,
    START,
    Server,
    send,
    sign_in,
)

BROKER_PORT = 1883
ONVIF_CALLS = "/tmp/onvif_calls"
RESTARTS = "/tmp/restarts"
SECRET = "Hunter2-top-secret"
RANGE = f"start/{START}/end/{START + 10}"
JSON = {"Content-Type": "application/json", "X-CSRF-TOKEN": "1"}


class Model:
    """Answers with the tool calls the last user message asks for."""

    supports_vision = True
    genai_config = SimpleNamespace(provider="ollama")

    def chat_with_tools(self, messages: list[dict], **_: Any) -> dict:
        last = messages[-1]
        calls = None
        if last["role"] == "user" and isinstance(last["content"], str):
            calls = [
                {"id": str(index), "name": name, "arguments": arguments}
                for index, (name, arguments) in enumerate(json.loads(last["content"]))
            ]
        return {
            "content": None if calls else "done",
            "tool_calls": calls,
            "finish_reason": "tool_calls" if calls else "stop",
        }


def run_app(folder: str, broken: bool) -> None:
    """Serve the parts of the program that carry out commands."""
    try:
        import frigate.version  # noqa: F401
    except ImportError:
        from types import ModuleType

        version = ModuleType("frigate.version")
        version.VERSION = "0.0-test"
        sys.modules["frigate.version"] = version

    import numpy as np
    import uvicorn
    import yaml
    from peewee import SqliteDatabase
    from peewee_migrate import Router
    from playhouse.sqliteq import SqliteQueueDatabase

    import frigate.comms.dispatcher as dispatcher_module
    from frigate.action_log import ActionLogUnavailable
    from frigate.action_log.service import ActionLogService
    from frigate.api.auth import hash_password
    from frigate.api.fastapi_app import create_fastapi_app
    from frigate.comms.dispatcher import Dispatcher
    from frigate.comms.inter_process import InterProcessCommunicator
    from frigate.comms.mqtt import MqttClient
    from frigate.comms.ws import WebSocketClient
    from frigate.config import FrigateConfig
    from frigate.config.camera.updater import CameraConfigUpdatePublisher
    from frigate.debug_replay import DebugReplayManager
    from frigate.jobs.export import reap_stale_exports
    from frigate.models import (
        Event,
        Export,
        ExportCase,
        Previews,
        Recordings,
        ReviewSegment,
        User,
    )

    db_path = f"{folder}/frigate.db"
    first_start = not os.path.exists(db_path)
    migrate_db = SqliteDatabase(db_path)
    Router(migrate_db, f"{REPO_ROOT}/migrations").run()
    migrate_db.close()
    db = SqliteQueueDatabase(db_path, pragmas={"journal_mode": "wal"})
    db.bind([Event, Export, ExportCase, Previews, Recordings, ReviewSegment, User])

    if first_start:
        users = (("boss", "admin"), ("bob", "only_cam1"), ("vera", "viewer"))
        for name, role in users:
            User.insert(
                username=name,
                role=role,
                password_hash=hash_password(f"pw-{name}"),
                # without it /auth asks an admin for a new password first
                password_changed_at=datetime.datetime.now()
                - datetime.timedelta(minutes=5),
            ).execute()
        for camera in ("front-door", "cam1"):
            Recordings.insert(
                id=f"r-{camera}",
                camera=camera,
                path=f"{MEDIA}/recordings/{base.HOUR}/{camera}/00.00.mp4",
                start_time=START,
                end_time=START + 10,
                duration=10,
                stream_type="main",
            ).execute()

    with open(CONFIG_FILE) as file:
        config = FrigateConfig(**yaml.safe_load(file))

    log = (
        ActionLogUnavailable("broken")
        if broken
        else ActionLogService(f"{folder}/log/action_log.db", f"{folder}/head").begin()
    )

    class Onvif:
        def handle_command(self, camera: str, command: Any, param: str) -> None:
            with open(ONVIF_CALLS, "a") as file:
                file.write(f"{camera} {command.value} {param}\n")

    def restart() -> None:
        with open(RESTARTS, "a") as file:
            file.write("restart\n")

    dispatcher_module.restart_frigate = restart

    internal = InterProcessCommunicator()
    mqtt, websocket = MqttClient(config), WebSocketClient(config)
    try:
        from frigate.action_log.commands import CommandLog
        from frigate.action_log.exports import close_unfinished_exports

        close_unfinished_exports(log)
        mqtt.command_log = websocket.command_log = CommandLog(log)
    except ImportError:
        # the first version of part 5
        from frigate.action_log.commands import set_log

        set_log(log)
        mqtt.action_log = websocket.action_log = log
    reap_stale_exports()

    updater = CameraConfigUpdatePublisher()
    dispatcher = Dispatcher(
        config, updater, Onvif(), {}, [mqtt, websocket, internal], None
    )
    dispatcher.start_communicators()

    class Frames:
        def get_camera_state(self, camera: str) -> Any:
            return SimpleNamespace(
                current_frame_lock=threading.Lock(),
                tracked_objects={},
                current_frame_time=time.time(),
            )

        def get_current_frame(self, camera: str, _: dict) -> Any:
            return np.zeros((90, 160, 3), np.uint8)

    app = create_fastapi_app(
        config,
        db,
        None,
        Frames(),
        None,
        None,
        None,
        None,
        updater,
        DebugReplayManager(),
        dispatcher,
        action_log=log,
    )
    app.genai_manager = SimpleNamespace(chat_client=Model())
    uvicorn.run(app, host="127.0.0.1", port=base.API_PORT, log_level="error")


def start_broker() -> None:
    libraries = {
        os.path.dirname(name)
        for name in glob.glob("/mosquitto/**/*.so*", recursive=True)
    }
    with open("/tmp/mosquitto.conf", "w") as file:
        file.write(f"listener {BROKER_PORT} 127.0.0.1\nallow_anonymous true\n")
        file.write("user root\n")
    subprocess.Popen(
        ["/mosquitto/usr/sbin/mosquitto", "-c", "/tmp/mosquitto.conf"],
        env={**os.environ, "LD_LIBRARY_PATH": ":".join(sorted(libraries))},
        stderr=subprocess.DEVNULL,
    )


def prepare() -> None:
    base.write_files()
    with open(CONFIG_FILE) as file:
        config = json.load(file)
    config["mqtt"] = {"enabled": True, "host": "127.0.0.1", "port": BROKER_PORT}
    config["record"] = {"enabled": True, "export": {"max_concurrent": 1}}
    config["notifications"] = {"enabled": True, "email": "a@example.com"}
    config["profiles"] = {"night": {"friendly_name": "Night"}}
    for camera in config["cameras"].values():
        camera["zones"] = {"yard": {"coordinates": "0,0,1,0,1,1"}}
    with open(CONFIG_FILE, "w") as file:
        json.dump(config, file)
    base.write_nginx_conf()
    start_broker()


class App(Server):
    def __init__(self, broken: bool = False) -> None:
        self.folder = tempfile.mkdtemp()
        self.broken = broken
        self.log_path = f"{self.folder}/log/action_log.db"
        self.seen = 0
        self.processes = [
            self._api(),
            subprocess.Popen(
                ["nginx", "-e", "/tmp/nginx-error.log"]
                + ["-c", f"{base.NGINX_CONF}/nginx.conf"],
                stdout=subprocess.DEVNULL,
            ),
        ]
        for port in (base.API_PORT, INTERNAL_PORT, EXTERNAL_PORT, 5002):
            self._wait_for(port)
        time.sleep(1)

    def _api(self) -> subprocess.Popen:
        mode = "--broken" if self.broken else "--app"
        return subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), mode, self.folder],
            stderr=open(f"{self.folder}/api.err", "a"),
        )

    def kill_and_start_again(self) -> None:
        self.processes[0].send_signal(signal.SIGKILL)
        self.processes[0].wait()
        subprocess.run(["pkill", "-9", "ffmpeg"])
        self.processes[0] = self._api()
        self._wait_for(base.API_PORT)
        time.sleep(1)

    def wait_for(self, what: Any, seconds: float = 40) -> list[dict]:
        """New entries until `what` accepts the list, or the time is over."""
        found: list[dict] = []
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            found += self.new_entries()
            if what(found):
                break
        return found


def count(path: str) -> int:
    try:
        with open(path) as file:
            return len(file.readlines())
    except FileNotFoundError:
        return 0


def short(entries: list[dict]) -> list[tuple]:
    return [
        (
            entry["action"],
            entry["phase"],
            entry["result"],
            entry["actor_kind"],
            entry["actor"],
            entry["via"],
            entry["camera"],
        )
        for entry in entries
    ]


def details(entry: dict) -> dict:
    return json.loads(entry["details"] or "{}")


def finishes(number: int) -> Any:
    return lambda found: sum(e["phase"] == "finish" for e in found) >= number


class Case(unittest.TestCase):
    BROKEN = False
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = App(cls.BROKEN)
        cls.addClassCleanup(cls.app.stop)
        cls.people = {name: sign_in(name) for name in ("boss", "bob", "vera")}

    def setUp(self) -> None:
        if not self.BROKEN:
            self.app.new_entries()

    def post(
        self, who: str | None, path: str, body: Any = None, method: str = "POST"
    ) -> tuple[int, Any]:
        answer = send(
            f"/api{path}",
            {**JSON, **(self.people[who] if who else {})},
            method=method,
            port=EXTERNAL_PORT if who else INTERNAL_PORT,
            body=json.dumps(body or {}).encode(),
        )
        text = answer.body
        if answer.headers.get("transfer-encoding") == "chunked":
            text = b"".join(text.split(b"\r\n")[1::2])
        try:
            return answer.status, json.loads(text)
        except ValueError:
            return answer.status, text

    def websocket(
        self,
        who: str | None,
        *messages: Any,
        address: str = "127.0.0.1",
        **headers: str,
    ) -> None:
        from websockets.sync.client import connect

        port = EXTERNAL_PORT if who else INTERNAL_PORT
        extra = {**(self.people[who] if who else {}), **headers}
        with connect(
            f"ws://{address}:{port}/ws", additional_headers=extra, max_size=None
        ) as connection:
            for message in messages:
                if isinstance(message, tuple):
                    message = {"topic": message[0], "payload": message[1]}
                if not isinstance(message, str):
                    message = json.dumps(message)
                connection.send(message)
            time.sleep(0.6)

    def mqtt(self, *messages: tuple[str, Any]) -> None:
        import paho.mqtt.client as paho

        client = paho.Client(paho.CallbackAPIVersion.VERSION2)
        client.connect("127.0.0.1", BROKER_PORT)
        client.loop_start()
        for topic, payload in messages:
            client.publish(f"frigate/{topic}", payload, qos=1).wait_for_publish(5)
        time.sleep(0.6)
        client.loop_stop()
        client.disconnect()

    def chat(self, who: str | None, *calls: tuple[str, dict]) -> tuple[int, Any]:
        """Ask for tool calls and approve those that need it."""
        body: dict = {"messages": [{"role": "user", "content": json.dumps(calls)}]}
        status, answer = self.post(who, "/chat/completion", body)
        if status == 200 and answer["finish_reason"] == "approval_required":
            self.assertEqual(self.app.new_entries() if not self.BROKEN else [], [])
            decisions = {
                call["id"]: "approve" for call in answer["message"]["tool_calls"]
            }
            body = {"messages": answer["messages"], "tool_decisions": decisions}
            status, answer = self.post(who, "/chat/completion", body)
        return status, answer

    def export(self, who: str | None, camera: str = "cam1", **body: Any) -> str:
        custom = "/custom" if "ffmpeg_output_args" in body else ""
        status, answer = self.post(who, f"/export{custom}/{camera}/{RANGE}", body)
        self.assertEqual(status, 202, answer)
        return str(answer["export_id"])


class TestExports(Case):
    def assert_pair(self, entries: list[dict], export_id: str, result: str) -> None:
        pair = [entry for entry in entries if entry["request_id"] == export_id]
        self.assertEqual(
            [(e["phase"], e["result"]) for e in pair],
            [("start", "ok"), ("finish", result)],
            entries,
        )
        for entry in pair:
            self.assertEqual(entry["object_id"], export_id)
            self.assertEqual(entry["range_start"], START * 1000)
            self.assertEqual(entry["range_end"], (START + 10) * 1000)

    def test_success(self) -> None:
        export_id = self.export("bob", name="My film")
        entries = self.app.wait_for(finishes(1))
        self.assert_pair(entries, export_id, "ok")
        self.assertEqual(
            short(entries),
            [
                ("export.create", "start", "ok", "user", "bob", "web", "cam1"),
                ("export.create", "finish", "ok", "user", "bob", "web", "cam1"),
            ],
        )
        self.assertEqual(details(entries[0])["name"], "My film")
        self.assertTrue(glob.glob(f"{MEDIA}/exports/My film*.mp4"))

    def test_ffmpeg_failure(self) -> None:
        export_id = self.export("boss", ffmpeg_output_args="-c:v nosuchcodec")
        self.assert_pair(self.app.wait_for(finishes(1)), export_id, "error")

    def slow(self) -> str:
        export_id = self.export(
            "boss",
            ffmpeg_output_args="-c:v libx264 -preset veryslow -vf scale=1920:1080",
        )
        time.sleep(1)
        return export_id

    def test_cancelled_with_its_case(self) -> None:
        _, case = self.post("boss", "/cases", {"name": "burglary"})
        self.app.new_entries()
        running = self.slow()
        waiting = self.export("boss", "front-door", export_case_id=case["id"])
        status, _ = self.post(
            "boss", f"/cases/{case['id']}?delete_exports=true", method="DELETE"
        )
        self.assertEqual(status, 200)
        entries = self.app.wait_for(finishes(3))
        self.assert_pair(entries, running, "ok")
        self.assert_pair(entries, waiting, "error")
        cancelled = [e for e in entries if e["request_id"] == waiting][1]
        self.assertTrue(details(cancelled)["cancelled"])

    def test_interrupted_by_a_restart(self) -> None:
        running = self.slow()
        waiting = self.export("bob")
        self.app.kill_and_start_again()
        entries = self.app.new_entries()
        self.assert_pair(entries, running, "error")
        self.assert_pair(entries, waiting, "error")
        finish = [e for e in entries if e["request_id"] == waiting][1]
        self.assertEqual((finish["actor"], finish["camera"]), ("bob", "cam1"))
        self.assertTrue(details(finish)["interrupted"])
        self.app.kill_and_start_again()
        self.assertEqual(self.app.new_entries(), [])

    def test_batch_with_a_failing_item(self) -> None:
        body = {
            "items": [
                {"camera": "cam1", "start_time": START, "end_time": START + 10},
                {"camera": "cam1", "start_time": 1000, "end_time": 1010},
                {"camera": "front-door", "start_time": START, "end_time": START + 10},
            ],
            "new_case_name": "Case A",
        }
        status, answer = self.post("boss", "/exports/batch", body)
        self.assertEqual(status, 202, answer)
        entries = self.app.wait_for(finishes(2))
        for export_id in answer["export_ids"]:
            self.assert_pair(entries, export_id, "ok")
        rest = [e for e in entries if e["request_id"] not in answer["export_ids"]]
        self.assertEqual(
            short(rest),
            [("export.create", "single", "error", "user", "boss", "web", "cam1")],
        )
        self.assertEqual(rest[0]["range_start"], 1000000)

    def test_refused(self) -> None:
        status, _ = self.post("bob", f"/export/front-door/{RANGE}")
        self.assertEqual(status, 403)
        items = [{"camera": "front-door", "start_time": START, "end_time": START + 10}]
        body = {"items": items, "new_case_name": "Case B"}
        self.assertEqual(self.post("bob", "/exports/batch", body)[0], 403)
        self.assertEqual(self.post("boss", "/export/cam1/start/1/end/2")[0], 400)
        self.assertEqual(
            [entry[:5] for entry in short(self.app.new_entries())],
            [
                ("export.create", "single", "denied", "user", "bob"),
                ("export.create", "single", "denied", "user", "bob"),
                ("export.create", "single", "error", "user", "boss"),
            ],
        )

    def test_internal_port(self) -> None:
        export_id = self.export(None)
        entries = self.app.wait_for(finishes(1))
        self.assert_pair(entries, export_id, "ok")
        self.assertEqual(short(entries)[0][3:5], ("internal_port", None))


class TestChat(Case):
    def export_call(self, camera: str) -> tuple[str, dict]:
        return (
            "create_export",
            {
                "camera": camera,
                "start_time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(START)),
                "end_time": time.strftime(
                    "%Y-%m-%dT%H:%M:%S", time.localtime(START + 10)
                ),
                "name": "From chat",
                "user": "director",
            },
        )

    def test_approved_export(self) -> None:
        status, answer = self.chat("boss", self.export_call("cam1"))
        self.assertEqual(status, 200, answer)
        entries = self.app.wait_for(finishes(1))
        self.assertEqual(
            short(entries),
            [
                ("export.create", phase, "ok", "user", "boss", "ai_chat", "cam1")
                for phase in ("start", "finish")
            ],
        )

    def test_only_administrators_may_ask(self) -> None:
        for who in ("bob", "vera"):
            status, _ = self.chat(who, self.export_call("cam1"))
            self.assertEqual(status, 403)
            body = {"tool_name": "search_objects", "arguments": {}}
            self.assertEqual(self.post(who, "/chat/execute", body)[0], 403)
            self.assertEqual(
                short(self.app.new_entries()),
                [("access.denied", "single", "denied", "user", who, "web", None)] * 2,
            )

    def test_camera_command(self) -> None:
        call = (
            "set_camera_state",
            {"camera": "cam1", "feature": "detect", "value": "OFF"},
        )
        expected = ("camera.command", "single", "ok", "user", "boss", "ai_chat", "cam1")
        self.chat("boss", call)
        (entry,) = self.app.new_entries()
        self.assertEqual(short([entry]), [expected])
        self.assertEqual(details(entry), {"function": "detect", "value": "OFF"})

        body = {"tool_name": call[0], "arguments": {**call[1], "value": "ON"}}
        self.assertEqual(self.post("boss", "/chat/execute", body)[0], 200)
        (entry,) = self.app.new_entries()
        self.assertEqual(short([entry]), [expected])
        self.assertEqual(details(entry)["value"], "ON")

    def test_every_camera_at_once(self) -> None:
        call = (
            "set_camera_state",
            {"camera": "*", "feature": "snapshots", "value": "OFF"},
        )
        self.chat("boss", call)
        cameras = {entry["camera"] for entry in self.app.new_entries()}
        self.assertEqual(cameras, set(base.CAMERAS))

    def test_questions_and_searches_are_no_changes(self) -> None:
        self.chat("boss", ("search_objects", {}))
        body = {"tool_name": "search_objects", "arguments": {}}
        self.assertEqual(self.post("boss", "/chat/execute", body)[0], 200)
        self.assertEqual(short(self.app.new_entries()), [])

    def test_live_picture(self) -> None:
        self.chat("boss", ("get_live_context", {"camera": "cam1"}))
        time.sleep(0.5)
        (entry,) = self.app.new_entries()
        self.assertEqual(
            short([entry])[0][0:1] + short([entry])[0][2:],
            ("view.live", "ok", "user", "boss", "ai_chat", "cam1"),
        )
        self.assertEqual(details(entry)["provider"], "ollama")

    def test_watch(self) -> None:
        condition = f"until {SECRET}"
        self.chat(
            "boss", ("start_camera_watch", {"camera": "cam1", "condition": condition})
        )
        start = self.app.new_entries()
        self.chat("boss", ("stop_camera_watch", {}))
        stop = self.app.new_entries()
        time.sleep(1)
        body = {"camera": "cam1", "condition": condition, "max_duration_minutes": 5}
        status, answer = self.post("boss", "/vlm/monitor", body)
        self.assertEqual(status, 201, answer)
        web_start = self.app.new_entries()
        self.assertEqual(self.post("bob", "/vlm/monitor", method="DELETE")[0], 403)
        denied = self.app.new_entries()
        self.assertEqual(self.post("boss", "/vlm/monitor", method="DELETE")[0], 200)
        web_stop = self.app.new_entries()

        for entries, operation, who, via in (
            (start, "start", "boss", "ai_chat"),
            (stop, "stop", "boss", "ai_chat"),
            (web_start, "start", "boss", "web"),
            (web_stop, "stop", "boss", "web"),
        ):
            self.assertTrue(entries, (operation, who))
            first = entries[0]
            self.assertEqual(
                (first["action"], first["result"], first["actor"], first["via"]),
                ("ai.watch", "ok", who, via),
            )
            self.assertEqual(details(first).get("operation"), operation)
            self.assertNotIn(SECRET, str(entries))
        self.assertEqual(start[0]["camera"], "cam1")
        self.assertEqual(web_start[0]["camera"], "cam1")
        self.assertEqual(denied[-1]["result"], "denied")


SWITCHES = (
    "audio",
    "audio_transcription",
    "detect",
    "enabled",
    "improve_contrast",
    "ptz_autotracker",
    "motion",
    "notifications",
    "recordings",
    "snapshots",
    "birdseye",
    "review_alerts",
    "review_detections",
    "object_descriptions",
    "review_descriptions",
)


class TestWebSocket(Case):
    def test_every_switch(self) -> None:
        for switch in SWITCHES:
            for value in ("OFF", "ON"):
                with self.subTest(switch=switch, value=value):
                    self.websocket("boss", (f"cam1/{switch}/set", value))
                    (entry,) = self.app.new_entries()
                    self.assertEqual(
                        short([entry]),
                        [
                            ("camera.command", "single", "ok", "user", "boss")
                            + ("ws", "cam1")
                        ],
                    )
                    self.assertEqual(
                        details(entry), {"function": switch, "value": value}
                    )

    def test_commands_without_a_camera(self) -> None:
        self.websocket("boss", ("notifications/set", "OFF"), ("profile/set", "none"))
        entries = self.app.new_entries()
        self.assertEqual(
            [(e["action"], e["camera"], details(e)) for e in entries],
            [
                ("camera.command", None, {"function": "notifications", "value": "OFF"}),
                ("camera.command", None, {"function": "profile", "value": "none"}),
            ],
        )

    def test_numbers_zones_and_suspension(self) -> None:
        self.websocket(
            "boss",
            ("cam1/motion_threshold/set", 40),
            ("cam1/zone/yard/set", "ON"),
            ("cam1/notifications/suspend", "15"),
        )
        self.assertEqual(
            [details(entry) for entry in self.app.new_entries()],
            [
                {"function": "motion_threshold", "value": 40},
                {"function": "zone", "sub_command": "yard", "value": "ON"},
                {"function": "notifications", "suspend_minutes": 15},
            ],
        )

    def test_address_of_the_person(self) -> None:
        # not the loopback address, which nginx itself has for the server
        own_address = socket.gethostbyname(socket.gethostname())
        self.assertNotEqual(own_address, "127.0.0.1")
        self.websocket(
            "boss",
            ("cam1/detect/set", "ON"),
            address=own_address,
            **{"X-Forwarded-For": "203.0.113.7"},
        )
        (entry,) = self.app.new_entries()
        # no trusted proxy is configured, so the forged part does not count
        self.assertEqual(entry["ip"], own_address)

    def test_internal_port_and_forged_names(self) -> None:
        self.websocket(
            None,
            ("cam1/detect/set", "ON"),
            **{"Remote-User": "director", "Remote-Role": "admin"},
        )
        self.websocket(
            "boss",
            {
                "topic": "cam1/detect/set",
                "payload": "ON",
                "user": "director",
                "remote-user": "director",
            },
            **{"Remote-User": "director"},
        )
        entries = short(self.app.new_entries())
        self.assertEqual(
            [entry[3:5] for entry in entries],
            [("internal_port", None), ("user", "boss")],
        )

    def test_refused_commands(self) -> None:
        self.websocket("vera", ("cam1/detect/set", "OFF"), ("restart", ""))
        self.websocket("bob", ("front-door/ptz", "MOVE_LEFT"))
        self.websocket("vera", ("insert_preview", {"id": SECRET}))
        entries = self.app.new_entries()
        self.assertEqual(
            [entry[:7] for entry in short(entries)],
            [
                ("camera.command", "single", "denied", "user", "vera", "ws", "cam1"),
                ("system.restart", "single", "denied", "user", "vera", "ws", None),
                ("camera.command", "single", "denied", "user", "bob", "ws")
                + ("front-door",),
                ("access.denied", "single", "denied", "user", "vera", "ws", None),
            ],
        )
        self.assertNotIn(SECRET, str(entries))

    def test_ptz_is_grouped(self) -> None:
        before = count(ONVIF_CALLS)
        moves = ["MOVE_LEFT", "STOP", "ZOOM_IN", "STOP", "preset_1"] * 6
        self.websocket("bob", *[("cam1/ptz", move) for move in moves])
        self.assertEqual(count(ONVIF_CALLS) - before, 30)
        (entry,) = self.app.new_entries()
        self.assertEqual(
            (entry["action"], entry["actor"], entry["camera"]),
            ("camera.command", "bob", "cam1"),
        )
        self.assertEqual(details(entry), {"function": "ptz", "value": "MOVE_LEFT"})

    def test_state_requests_and_internal_messages(self) -> None:
        from frigate.comms.inter_process import InterProcessRequestor
        from frigate.const import UPDATE_JOB_STATE

        states = ("onConnect", "modelState", "jobState", "birdseyeLayout")
        states += ("embeddingsReindexProgress", "audioTranscriptionState")
        self.websocket("vera", *[(state, "") for state in states])
        requestor = InterProcessRequestor()
        requestor.send_data(UPDATE_JOB_STATE, {"job_type": "x", "status": "running"})
        requestor.send_data("cam1/detect/set", "ON")
        requestor.stop()
        self.assertEqual(self.app.new_entries(), [])

    def test_api_command_is_written_once(self) -> None:
        body = {"value": "OFF"}
        status, _ = self.post("boss", "/camera/cam1/set/snapshots", body, "PUT")
        self.assertEqual(status, 200)
        self.assertEqual(
            [entry[:2] + entry[5:6] for entry in short(self.app.new_entries())],
            [("camera.command", "start", "web"), ("camera.command", "finish", "web")],
        )

    def test_odd_messages(self) -> None:
        self.websocket(
            "boss",
            ("cam1/detect/set", SECRET),
            ("cam1/ptz", f"preset_{SECRET}"),
            (f"{SECRET}/detect/set", "ON"),
            ("cam1/detect/set", {"password": SECRET}),
            ("cam1/detect/set", "x" * 5_000_000),
            ("y" * 100_000 + "/detect/set", "ON"),
            ("cam1/detect/set", 10**400),
            ("cam1/motion_threshold/set", float("inf")),
            ("cam1/ptz", 5),
            ("cam1/ptz", None),
            ("cam1/ptz", "preset"),
            ("cam1/notifications/suspend", "9" * 300),
            ("cam1/birdseye_modes/set", 7),
            ("profile/set", SECRET),
            ("profile/set", 7),
            ("\ud800/detect/set", "ON"),
            (None, None),
            (["cam1/detect/set"], "ON"),
            ("cam1/xset", "ON"),
            ("cam1/detect/reset", "OFF"),
            ("cam1/nothing/set", "ON"),
            ("cam1/zone/unknown/set", "ON"),
            "not json",
            "[1, 2]",
        )
        entries = self.app.new_entries()
        self.assertNotIn(SECRET, str(entries))
        self.assertLess(max(len(str(entry)) for entry in entries), 2000)
        # the server is still there for everybody
        self.websocket("boss", ("cam1/detect/set", "ON"))
        self.assertEqual(len(self.app.new_entries()), 1, "the server died")
        for entry in entries:
            self.assertEqual(entry["action"], "camera.command")

    def test_restart(self) -> None:
        before = count(RESTARTS)
        self.websocket("boss", ("restart", ""))
        self.assertEqual(count(RESTARTS) - before, 1)
        self.assertEqual(
            short(self.app.new_entries()),
            [("system.restart", "single", "ok", "user", "boss", "ws", None)],
        )


class TestMqtt(Case):
    def test_commands(self) -> None:
        self.mqtt(
            ("cam1/detect/set", "OFF"),
            ("cam1/zone/yard/set", "ON"),
            ("profile/set", "none"),
            ("notifications/set", "ON"),
            ("cam1/notifications/suspend", "15"),
        )
        entries = self.app.new_entries()
        self.assertEqual(
            {entry[:6] for entry in short(entries)},
            {("camera.command", "single", "ok", "mqtt", None, "mqtt")},
        )
        self.assertEqual(
            [(entry["camera"], details(entry)) for entry in entries],
            [
                ("cam1", {"function": "detect", "value": "OFF"}),
                ("cam1", {"function": "zone", "sub_command": "yard", "value": "ON"}),
                (None, {"function": "profile", "value": "none"}),
                (None, {"function": "notifications", "value": "ON"}),
                ("cam1", {"function": "notifications", "suspend_minutes": 15}),
            ],
        )

    def test_ptz_and_restart(self) -> None:
        before = count(ONVIF_CALLS), count(RESTARTS)
        self.mqtt(*[("cam1/ptz", "MOVE_UP"), ("cam1/ptz", "STOP")] * 10)
        self.mqtt(("restart", "restart"))
        after = count(ONVIF_CALLS), count(RESTARTS)
        self.assertEqual((after[0] - before[0], after[1] - before[1]), (20, 1))
        self.assertEqual(
            [entry[0] for entry in short(self.app.new_entries())],
            ["camera.command", "system.restart"],
        )

    def test_what_is_no_command(self) -> None:
        self.mqtt(
            ("onConnect", ""),
            ("cam1/detect/state", "ON"),
            ("stats", "{}"),
            ("events", "{}"),
        )
        self.assertEqual(self.app.new_entries(), [])

    def test_odd_messages(self) -> None:
        self.mqtt(
            ("cam1/detect/set", SECRET),
            (f"{SECRET}/detect/set", "ON"),
            # not cam1, whose group of movements another test counts
            ("cam2/ptz", SECRET),
            ("cam1/detect/set", "x" * 1_000_000),
            ("cam1/detect/set", b"\xff\xfe"),
            ("cam2/ptz", "preset"),
        )
        entries = self.app.new_entries()
        self.assertNotIn(SECRET, str(entries))
        self.mqtt(("cam1/detect/set", "ON"))
        self.assertEqual(len(self.app.new_entries()), 1)


class TestBrokenLog(Case):
    BROKEN = True

    def test_exports_are_refused(self) -> None:
        files = len(glob.glob(f"{MEDIA}/exports/*"))
        self.assertEqual(self.post("boss", f"/export/cam1/{RANGE}")[0], 503)
        self.assertEqual(self.post("boss", f"/export/custom/cam1/{RANGE}")[0], 503)
        items = [{"camera": "cam1", "start_time": START, "end_time": START + 10}]
        body = {"items": items, "new_case_name": "orphan"}
        self.assertEqual(self.post("boss", "/exports/batch", body)[0], 503)
        cases = self.post("boss", "/cases", method="GET")[1]
        self.assertEqual(cases, [], "a refused batch created a case")
        TestChat.export_call(self, "cam1")  # type: ignore[arg-type]
        status, answer = self.chat("boss", TestChat.export_call(self, "cam1"))  # type: ignore[arg-type]
        self.assertEqual(status, 200)
        self.assertIn("unavailable", str(answer))
        time.sleep(2)
        self.assertEqual(len(glob.glob(f"{MEDIA}/exports/*")), files)

    def test_commands(self) -> None:
        before = count(ONVIF_CALLS)
        self.websocket("boss", ("cam1/ptz", "MOVE_UP"), ("cam1/ptz", "STOP"))
        self.assertEqual(count(ONVIF_CALLS), before)
        call = {"camera": "cam1", "feature": "detect", "value": "OFF"}
        body = {"tool_name": "set_camera_state", "arguments": call}
        self.assertEqual(self.post("boss", "/chat/execute", body)[0], 503)
        self.assertIn("unavailable", str(self.chat("boss", ("set_camera_state", call))))
        watch = {"camera": "cam1", "condition": "x"}
        self.assertEqual(self.post("boss", "/vlm/monitor", watch)[0], 503)
        self.assertIn(
            "unavailable", str(self.chat("boss", ("start_camera_watch", watch)))
        )
        # automation goes on
        self.mqtt(("cam1/ptz", "MOVE_UP"))
        self.assertEqual(count(ONVIF_CALLS), before + 1)

    def test_restart_and_viewing_go_on(self) -> None:
        before = count(RESTARTS)
        self.websocket("boss", ("restart", ""))
        self.assertEqual(count(RESTARTS), before + 1)
        status, answer = self.chat("boss", ("get_live_context", {"camera": "cam1"}))
        self.assertEqual(status, 200, answer)
        self.assertNotIn("unavailable", str(answer))
        body = {"tool_name": "search_objects", "arguments": {}}
        self.assertEqual(self.post("boss", "/chat/execute", body)[0], 200)
        target = f"/vod/cam1/{RANGE}/master.m3u8"
        self.assertEqual(send(target, self.people["vera"]).status, 200)


def nothing_secret_is_left() -> bool:
    """Look for the secret in the log files themselves, freed pages included."""
    clean = True
    for path in glob.glob("/tmp/*/log/action_log.db*"):
        with open(path, "rb") as file:
            if SECRET.encode() in file.read():
                print("SECRET FOUND IN", path)
                clean = False
    for path in glob.glob("/tmp/*/log/action_log.db"):
        conn = sqlite3.connect(path)
        print(path, conn.execute("SELECT count(*) FROM action_log").fetchone()[0])
        conn.close()
    return clean


if __name__ == "__main__":
    if sys.argv[1:2] in (["--app"], ["--broken"]):
        run_app(sys.argv[2], sys.argv[1] == "--broken")
    else:
        prepare()
        program = unittest.main(exit=False, verbosity=2)
        if not nothing_secret_is_left() or not program.result.wasSuccessful():
            for path in glob.glob("/tmp/*/api.err"):
                with open(path, errors="replace") as file:
                    print(path, file.read()[-6000:])
            sys.exit(1)
