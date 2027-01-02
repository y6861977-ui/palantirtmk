"""Tests for exports, the AI chat, WebSocket, and MQTT in the action log.

The same is checked with the real nginx, broker, WebSocket server, and ffmpeg
in testing-scripts/action_log_commands_integration.py.
"""

import json
import os
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

from frigate.action_log import (
    ActionLog,
    ActionLogUnavailable,
    ActionLogWriteError,
    NewActionLogEntry,
)
from frigate.action_log.commands import CommandLog
from frigate.action_log.exports import close_unfinished_exports
from frigate.action_log.own_reads import is_own_read, own_read
from frigate.comms.dispatcher import Dispatcher
from frigate.comms.mqtt import MqttClient
from frigate.comms.ws import WebSocketClient
from frigate.config import FrigateConfig
from frigate.jobs.export import ExportJobManager
from frigate.models import Event, Export, ExportCase, Previews, Recordings
from frigate.test.http_api.base_http_test import (
    AuthTestClient,
    BaseTestHttp,
    open_test_action_log,
)
from frigate.test.test_action_log_api import read_entries

SECRET = "Hunter2-top-secret"
BOSS = {"HTTP_REMOTE_USER": "boss", "HTTP_REMOTE_ROLE": "admin"}


def short(entries: list[dict]) -> list[tuple]:
    return [
        (e["action"], e["phase"], e["result"], e["actor"], e["via"], e["camera"])
        for e in entries
    ]


def details(entry: dict) -> dict:
    return json.loads(entry["details"] or "{}")


class CommandTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.config = FrigateConfig(
            mqtt={"host": "mqtt"},
            auth={"roles": {"limited": ["cam1"]}},
            profiles={"night": {"friendly_name": "Night"}},
            cameras={
                name: {
                    "ffmpeg": {
                        "inputs": [{"path": "rtsp://10.0.0.1/v", "roles": ["detect"]}]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                    "zones": {"yard": {"coordinates": "0,0,1,0,1,1"}},
                }
                for name in ("cam1", "cam2")
            },
        )
        self.log = open_test_action_log(self)
        self.command_log = CommandLog(self.log)
        self.mqtt = MqttClient(self.config)
        self.websocket = WebSocketClient(self.config)
        self.mqtt.command_log = self.websocket.command_log = self.command_log
        with patch("frigate.comms.dispatcher.RuntimeStatePersistence"):
            self.dispatcher = Dispatcher(
                self.config, Mock(), Mock(), {}, [self.mqtt, self.websocket]
            )
        # an open socket left behind can block a later test for ever, when the
        # garbage collector ends its context
        self.addCleanup(self.dispatcher.camera_activity.stop)
        self.addCleanup(self.dispatcher.audio_activity.event_metadata_publisher.stop)
        # what is carried out, without carrying it out
        self.done: list[tuple[str, Any]] = []

        receive = Mock(
            side_effect=lambda topic, payload: self.done.append((topic, payload))
        )
        self.mqtt.subscribe(receive)
        self.websocket.subscribe(receive)
        with (
            patch("frigate.comms.ws.make_server", return_value=MagicMock()),
            patch("frigate.comms.ws.threading.Thread"),
            patch("frigate.comms.ws.OriginCheckedWebSocketApplication") as app,
        ):
            self.websocket.start()
        self.handler = app.call_args.kwargs["handler_cls"]

    def send(self, topic: Any, payload: Any = "ON", **environ: str) -> None:
        connection = self.handler(
            Mock(fileno=lambda: 99), environ={"REMOTE_ADDR": "127.0.0.1", **environ}
        )
        text = json.dumps({"topic": topic, "payload": payload, "user": "director"})
        connection.received_message(SimpleNamespace(data=text.encode()))

    def entries(self) -> list[dict]:
        return read_entries(self.log)


class TestWebSocket(CommandTestCase):
    def test_person_address_and_value(self) -> None:
        self.send(
            "cam1/detect/set", "OFF", HTTP_X_FORWARDED_FOR="6.6.6.6, 10.1.1.1", **BOSS
        )
        (entry,) = self.entries()
        self.assertEqual(
            short([entry]),
            [("camera.command", "single", "ok", "boss", "ws", "cam1")],
        )
        self.assertEqual(entry["role"], "admin")
        self.assertEqual(entry["ip"], "10.1.1.1")
        self.assertEqual(details(entry), {"function": "detect", "value": "OFF"})
        self.assertEqual(self.done, [("cam1/detect/set", "OFF")])

    def test_every_command_the_dispatcher_knows_is_written(self) -> None:
        topics = [f"{name}/set" for name in self.dispatcher._global_settings_handlers]
        for name in self.dispatcher._camera_settings_handlers:
            part = "/yard" if name in ("zone", "motion_mask", "object_mask") else ""
            topics.append(f"cam1/{name}{part}/set")
        topics += ["cam1/ptz", "cam1/notifications/suspend", "restart"]

        for number, topic in enumerate(topics, start=1):
            self.send(topic, "ON", **BOSS)
            self.assertEqual(len(self.entries()), number, topic)
        self.assertEqual([topic for topic, _ in self.done], topics)

    def test_zone_names_function_and_zone(self) -> None:
        self.send("cam1/zone/yard/set", "OFF", **BOSS)
        self.assertEqual(
            details(self.entries()[0]),
            {"function": "zone", "sub_command": "yard", "value": "OFF"},
        )

    def test_internal_port_has_no_name(self) -> None:
        self.send(
            "cam1/detect/set",
            HTTP_REMOTE_USER="anonymous",
            HTTP_REMOTE_ROLE="admin",
        )
        (entry,) = self.entries()
        self.assertEqual((entry["actor_kind"], entry["actor"]), ("internal_port", None))

    def test_refusals_are_written_once(self) -> None:
        viewer = {"HTTP_REMOTE_USER": "vera", "HTTP_REMOTE_ROLE": "viewer"}
        limited = {"HTTP_REMOTE_USER": "bob", "HTTP_REMOTE_ROLE": "limited"}
        for _ in range(5):
            self.send("cam1/detect/set", SECRET, **viewer)
            self.send("cam2/ptz", "STOP", **limited)
            self.send("insert_preview", SECRET, **viewer)
        self.assertEqual(self.done, [])
        self.assertEqual(
            short(self.entries()),
            [
                ("camera.command", "single", "denied", "vera", "ws", "cam1"),
                ("camera.command", "single", "denied", "bob", "ws", "cam2"),
                ("access.denied", "single", "denied", "vera", "ws", None),
            ],
        )

    def test_movements_are_one_group_with_a_finish(self) -> None:
        for move in ["MOVE_LEFT", "STOP"] * 10:
            self.send("cam1/ptz", move, **BOSS)
        self.assertEqual(len(self.done), 20)
        self.assertEqual(len(self.entries()), 1)
        self.send("cam2/ptz", "ZOOM_IN", **BOSS)
        self.command_log.close()
        entries = self.entries()
        self.assertEqual(
            [(e["phase"], e["camera"]) for e in entries],
            [("start", "cam1"), ("start", "cam2")]
            + [("finish", "cam1"), ("finish", "cam2")],
        )
        self.assertEqual(entries[0]["request_id"], entries[2]["request_id"])
        self.assertEqual(details(entries[2])["requests"], 20)

    def test_state_requests_and_other_topics(self) -> None:
        for topic in ("onConnect", "modelState", "jobState", "birdseyeLayout"):
            self.send(topic, "", **BOSS)
        self.assertEqual(len(self.done), 4)
        # the dispatcher would run the last two as commands
        for topic in (None, 7, ["cam1/ptz"], "x/set", "cam1/xptz", "cam1/detect/reset"):
            self.send(topic, "OFF", **BOSS)
        self.assertEqual(len(self.done), 4)
        self.assertEqual(self.entries(), [])

    def test_text_of_a_message_is_not_stored(self) -> None:
        for topic, payload in (
            ("cam1/detect/set", SECRET),
            ("cam1/detect/set", {"password": SECRET}),
            ("cam1/ptz", f"preset_{SECRET}"),
            ("cam1/ptz", None),
            ("profile/set", SECRET),
            ("cam1/birdseye_modes/set", 7),
            ("cam1/motion_threshold/set", float("inf")),
            ("cam1/motion_threshold/set", "9" * 5000),
            (f"cam1/zone/{SECRET}/set", "ON"),
        ):
            self.send(topic, payload, **BOSS)
        # a value that is an object is no command
        self.assertEqual(len(self.done), 8)
        # there is no such camera, so nothing is carried out
        self.send(f"{SECRET}/detect/set", "ON", **BOSS)
        self.send("\ud800/detect/set", "ON", **BOSS)
        self.assertEqual(len(self.done), 8)
        entries = self.entries()
        self.assertEqual(entries[-1]["result"], "error")
        self.assertNotIn(SECRET, str(entries))

    def test_error_in_a_command_keeps_the_connection(self) -> None:
        self.websocket.subscribe(Mock(side_effect=AttributeError))
        self.handler.receiver = Mock(side_effect=AttributeError)
        self.send("cam1/ptz", 5, **BOSS)

    def test_broken_log_stops_everything_but_the_restart(self) -> None:
        self.command_log._log = ActionLogUnavailable()
        for topic in ("cam1/detect/set", "cam1/ptz", "cam1/ptz", "profile/set"):
            self.send(topic, "STOP", **BOSS)
        self.assertEqual(self.done, [])
        self.send("restart", "", **BOSS)
        self.send("modelState", "", **BOSS)
        self.assertEqual([topic for topic, _ in self.done], ["restart", "modelState"])

    def test_a_known_movement_group_stops_with_the_log(self) -> None:
        self.send("cam1/ptz", "MOVE_LEFT", **BOSS)
        full = ActionLogWriteError("disk full")
        with patch.object(type(self.log), "writable", False):
            with patch.object(self.log, "append", side_effect=full):
                self.send("cam1/ptz", "MOVE_RIGHT", **BOSS)
                self.send("cam1/ptz", "STOP", **BOSS)
                self.send("cam2/ptz", "MOVE_LEFT", **BOSS)
        self.assertEqual(self.done, [("cam1/ptz", "MOVE_LEFT"), ("cam1/ptz", "STOP")])
        self.send("cam1/ptz", "MOVE_RIGHT", **BOSS)
        self.assertEqual(self.done[-1], ("cam1/ptz", "MOVE_RIGHT"))


class TestMqtt(CommandTestCase):
    def test_commands_have_no_name(self) -> None:
        for topic, payload in (
            ("cam1/detect/set", "OFF"),
            ("profile/set", "night"),
            ("cam1/notifications/suspend", "15"),
            ("restart", ""),
            ("onConnect", ""),
            ("cam1/detect/state", "ON"),
        ):
            self.mqtt._handle_inbound_message(topic, payload)
        entries = self.entries()
        self.assertEqual(
            short(entries),
            [
                ("camera.command", "single", "ok", None, "mqtt", "cam1"),
                ("camera.command", "single", "ok", None, "mqtt", None),
                ("camera.command", "single", "ok", None, "mqtt", "cam1"),
                ("system.restart", "single", "ok", None, "mqtt", None),
            ],
        )
        self.assertEqual({e["actor_kind"] for e in entries}, {"mqtt"})
        self.assertEqual(details(entries[1])["value"], "night")
        self.assertEqual(details(entries[2])["suspend_minutes"], 15)

    def test_broken_log_does_not_stop_automation(self) -> None:
        self.command_log._log = ActionLogUnavailable()
        for topic in ("cam1/detect/set", "cam1/ptz", "restart"):
            self.mqtt._handle_inbound_message(topic, "ON")
        self.assertEqual(len(self.done), 3)


class TestExports(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, Export, ExportCase, Previews, Recordings])
        self.app = super().create_app()
        self.log = self.app.action_log
        self.client = AuthTestClient(self.app)
        Recordings.insert(
            id="r1",
            camera="front_door",
            path="/media/frigate/recordings/r1.mp4",
            start_time=100,
            end_time=200,
            duration=100,
        ).execute()

        # no worker threads: a test runs the jobs itself
        self.manager = ExportJobManager(self.app.frigate_config, 1, 3)
        self.manager.ensure_started = Mock()  # type: ignore[method-assign]
        self.exporter = patch("frigate.jobs.export.RecordingExporter").start()
        patch(
            "frigate.jobs.export.get_export_job_manager", return_value=self.manager
        ).start()
        self.addCleanup(patch.stopall)

    def entries(self) -> list[dict]:
        return read_entries(self.log)

    def export(self, **body: Any) -> str:
        response = self.client.post("/export/front_door/start/110/end/120", json=body)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["export_id"]

    def run_next(self) -> None:
        self.manager.run_job(self.manager.queue.get_nowait())

    def test_success_and_failure(self) -> None:
        first, second = self.export(name="Film"), self.export()
        Export.insert(
            id=first,
            camera="front_door",
            name="Film",
            date=110,
            video_path="x",
            thumb_path="",
            in_progress=False,
        ).execute()
        self.run_next()
        self.run_next()
        entries = self.entries()
        self.assertEqual(
            [
                (e["request_id"], e["object_id"], e["phase"], e["result"])
                for e in entries
            ],
            [
                (first, first, "start", "ok"),
                (second, second, "start", "ok"),
                (first, first, "finish", "ok"),
                (second, second, "finish", "error"),
            ],
        )
        self.assertEqual({e["actor"] for e in entries}, {"admin"})
        self.assertEqual(details(entries[0]), {"name": "Film"})

    def test_a_long_address_as_name_does_not_leave_its_password(self) -> None:
        self.export(name=f"rtsp://admin:S3cretKey{'x' * 100}@host/1")
        entries = self.entries()
        self.assertEqual(details(entries[0]), {"name": "[removed]"})
        self.assertNotIn("S3cretKey", json.dumps(entries))

    def test_exporter_that_cannot_start_still_ends(self) -> None:
        self.export()
        self.exporter.side_effect = KeyError("camera is gone")
        self.run_next()
        self.assertEqual(self.entries()[-1]["result"], "error")

    def test_full_queue_and_deleted_case(self) -> None:
        case = self.client.post("/cases", json={"name": "c"}).json()["id"]
        for _ in range(3):
            self.export(export_case_id=case)
        response = self.client.post("/export/front_door/start/110/end/120", json={})
        self.assertEqual(response.status_code, 503)
        exports = [e for e in self.entries() if e["action"] == "export.create"]
        self.assertEqual([e["phase"] for e in exports], ["start"] * 4 + ["finish"])
        self.assertEqual(exports[-1]["request_id"], exports[-2]["request_id"])
        self.client.delete(f"/cases/{case}?delete_exports=true")
        exports = [e for e in self.entries() if e["action"] == "export.create"]
        self.assertEqual([details(e) for e in exports[5:]], [{"cancelled": True}] * 3)

    def test_batch_has_one_entry_for_each_item(self) -> None:
        def item(start: int) -> dict:
            return {"camera": "front_door", "start_time": start, "end_time": start + 5}

        response = self.client.post(
            "/exports/batch",
            json={"items": [item(110), item(5000), item(150)], "new_case_name": "c"},
        )
        self.assertEqual(response.status_code, 202, response.text)
        entries = self.entries()
        self.assertEqual(
            [(e["phase"], e["result"]) for e in entries],
            [("start", "ok"), ("start", "ok"), ("single", "error")],
        )
        self.assertEqual(
            {details(e)["case"] for e in entries[:2]},
            {response.json()["export_case_id"]},
        )
        self.assertEqual(ExportCase.select().count(), 1)

    def test_broken_log_leaves_nothing_behind(self) -> None:
        self.app.action_log = ActionLogUnavailable()
        items = [{"camera": "front_door", "start_time": 110, "end_time": 120}]
        for path, body in (
            ("/export/front_door/start/110/end/120", {}),
            ("/export/custom/front_door/start/110/end/120", {}),
            ("/exports/batch", {"items": items, "new_case_name": "c"}),
        ):
            self.assertEqual(self.client.post(path, json=body).status_code, 503, path)
        self.assertEqual(ExportCase.select().count(), 0)
        self.assertTrue(self.manager.queue.empty())

    def test_next_start_ends_what_was_open(self) -> None:
        done, waiting = self.export(), self.export()
        Export.insert(
            id=done,
            camera="front_door",
            name="Film",
            date=110,
            video_path="x",
            thumb_path="",
            in_progress=False,
        ).execute()
        for _ in range(2):
            close_unfinished_exports(self.log)
        entries = self.entries()[2:]
        self.assertEqual(
            [(e["request_id"], e["phase"], e["result"], e["actor"]) for e in entries],
            [(done, "finish", "ok", "admin"), (waiting, "finish", "error", "admin")],
        )
        self.assertEqual(details(entries[1]), {"interrupted": True})
        close_unfinished_exports(ActionLogUnavailable())


class TestChat(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, Export, ExportCase, Previews, Recordings])
        self.app = super().create_app()
        self.log = self.app.action_log
        self.client = AuthTestClient(self.app)
        self.app.dispatcher = Mock(_camera_settings_handlers={"detect": None})
        self.model = Mock(spec=["chat_with_tools", "supports_vision", "genai_config"])
        self.model.genai_config.provider = "ollama"
        self.app.genai_manager = Mock(chat_client=self.model)

    def ask(self, name: str, arguments: dict, **headers: str) -> dict:
        call = {"id": "1", "name": name, "arguments": arguments}
        self.model.chat_with_tools.side_effect = [
            {"content": None, "tool_calls": [call], "finish_reason": "tool_calls"},
            {"content": "done", "tool_calls": None, "finish_reason": "stop"},
        ]
        messages = [{"role": "user", "content": SECRET}]
        answer = self.client.post(
            "/chat/completion", json={"messages": messages}, headers=headers
        ).json()
        if answer["finish_reason"] == "approval_required":
            self.assertEqual(read_entries(self.log), [])
            wanted = answer["message"]["tool_calls"]
            answer = self.client.post(
                "/chat/completion",
                json={
                    "messages": answer["messages"],
                    "tool_decisions": {call["id"]: "approve" for call in wanted},
                },
                headers=headers,
            ).json()
        return answer

    def test_command_is_written_with_the_person(self) -> None:
        call = {"camera": "front_door", "feature": "detect", "value": "OFF"}
        self.ask("set_camera_state", call)
        (entry,) = read_entries(self.log)
        self.assertEqual(
            short([entry]),
            [("camera.command", "single", "ok", "admin", "ai_chat", "front_door")],
        )
        self.assertEqual(details(entry), {"function": "detect", "value": "OFF"})
        self.app.dispatcher._receive.assert_called_once()

    def test_refused_command(self) -> None:
        call = {"camera": SECRET, "feature": "detect", "value": "OFF"}
        body = {"tool_name": "set_camera_state", "arguments": call}
        viewer = {"remote-user": "vera", "remote-role": "viewer"}
        for _ in range(3):
            self.client.post("/chat/execute", json=body, headers=viewer)
        self.assertEqual(
            short(read_entries(self.log)),
            [("camera.command", "single", "denied", "vera", "ai_chat", None)],
        )

    def test_questions_are_not_written(self) -> None:
        self.ask("get_export_cases", {})
        self.assertEqual(read_entries(self.log), [])

    def test_broken_log_stops_changes_but_not_the_chat(self) -> None:
        self.app.action_log = ActionLogUnavailable()
        call = {"camera": "front_door", "feature": "detect", "value": "OFF"}
        answer = self.ask("set_camera_state", call)
        self.assertIn("unavailable", str(answer["messages"]))
        self.assertEqual(answer["message"]["content"], "done")
        body = {"tool_name": "set_camera_state", "arguments": call}
        response = self.client.post("/chat/execute", json=body)
        self.assertEqual(response.status_code, 503)
        self.app.dispatcher._receive.assert_not_called()

    def test_picture_for_the_model_is_a_view(self) -> None:
        self.app.detected_frames_processor = Mock()
        state = self.app.detected_frames_processor.get_camera_state.return_value
        state.current_frame_lock = MagicMock()
        state.tracked_objects = {}
        state.current_frame_time = 1.0
        picture = "frigate.api.chat._get_live_frame_image_url"
        with patch(picture, return_value="data:"):
            self.ask("get_live_context", {"camera": "front_door"})
            self.ask("get_live_context", {"camera": "front_door"})
        self.app.state.action_log_views.flush()
        (entry,) = read_entries(self.log)
        self.assertEqual(
            short([entry]),
            [("view.live", "single", "ok", "admin", "ai_chat", "front_door")],
        )
        self.assertEqual(details(entry), {"provider": "ollama"})


class TestOwnReads(unittest.TestCase):
    def read(self, **changes: Any) -> bool:
        fields = {
            "ts_ms": 1,
            "actor_kind": "internal_port",
            "ip": "127.0.0.1",
            "via": "web",
            "action": "view.archive",
            "phase": "start",
            "result": "ok",
            "camera": "cam1",
            "range_start": 1_000_000,
            "range_end": 1_100_000,
        }
        return is_own_read(NewActionLogEntry(**{**fields, **changes}))

    def test_only_what_a_running_job_reads(self) -> None:
        self.assertFalse(self.read())
        with own_read("cam1", 1000, 1100):
            self.assertTrue(self.read())
            for changes in (
                {"camera": "cam2"},
                {"ip": "10.0.0.9"},
                {"ip": None},
                {"actor_kind": "user", "actor": "bob"},
                {"range_end": 5_000_000},
                {"range_start": None},
            ):
                self.assertFalse(self.read(**changes), changes)
        self.assertFalse(self.read())


class TestUnfinished(unittest.TestCase):
    def test_log_that_was_reopened(self) -> None:
        log = open_test_action_log(self)
        path = log._db_path
        self.assertEqual(log.unfinished("export.create"), [])
        log.close()
        self.assertEqual(log.unfinished("export.create"), [])
        self.assertTrue(os.path.exists(path))
        with ActionLog.open(path) as again:
            self.assertEqual(again.unfinished("export.create"), [])


if __name__ == "__main__":
    unittest.main()
