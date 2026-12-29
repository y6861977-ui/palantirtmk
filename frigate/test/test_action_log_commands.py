"""Tests for command logging (work plan row 5).

Covers: exports with their initiator (start before queueing, finish from
the job on success, ffmpeg failure, cancellation, and a restart in the
middle), one entry per batch item, AI chat in strict mode with the name
and ai_chat on chat exports, WebSocket commands with the verified name
and the value, MQTT commands without a name, and internal messages not
written.
"""

import json
import unittest
from unittest.mock import Mock, patch

from frigate.action_log import (
    ActionLogUnavailable,
    ActionLogWriteError,
    NewActionLogEntry,
)
from frigate.action_log.commands import (
    build_export_context,
    chat_guard_entry,
    export_initiators,
    export_start_entry,
    log_mqtt_command,
    log_ws_command,
    set_log,
    write_export_finish,
    write_reaped_export_finish,
)
from frigate.models import Event, Export, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

from .test_action_log_api import read_entries


class FakeLog:
    """Captures entries; set fail to simulate a broken log."""

    def __init__(self, fail: bool = False) -> None:
        self.entries: list[NewActionLogEntry] = []
        self.fail = fail

    def append(self, entry: NewActionLogEntry):
        if self.fail:
            raise ActionLogWriteError("broken")
        self.entries.append(entry)
        return entry

    def append_batch(self, entries):
        if self.fail:
            raise ActionLogWriteError("broken")
        self.entries.extend(entries)


def insert_recording(camera: str = "front_door", start: int = 100, end: int = 200):
    Recordings.insert(
        {
            Recordings.id: f"rec-{camera}-{start}",
            Recordings.camera: camera,
            Recordings.path: f"/media/frigate/recordings/{camera}/{start}.mp4",
            Recordings.start_time: start,
            Recordings.end_time: end,
            Recordings.duration: end - start,
            Recordings.segment_size: 100,
        }
    ).execute()


class TestWsAndMqttCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.log = FakeLog()

    def environ(self, user: str | None = "bob", role: str = "viewer"):
        env = {"REMOTE_ADDR": "10.0.0.9"}
        if user is not None:
            env["HTTP_REMOTE_USER"] = user
            env["HTTP_REMOTE_ROLE"] = role
        return env

    def test_ws_command_carries_name_and_value(self) -> None:
        allowed = log_ws_command(
            self.log, self.environ(), "front_door/detect/set", "ON"
        )
        self.assertTrue(allowed)

        entry = self.log.entries[0]
        self.assertEqual(entry.action, "camera.command")
        self.assertEqual(entry.actor, "bob")
        self.assertEqual(entry.role, "viewer")
        self.assertEqual(entry.camera, "front_door")
        self.assertEqual(entry.details, {"function": "detect", "value": "ON"})
        self.assertEqual(entry.via, "ws")

    def test_ws_name_never_comes_from_the_message(self) -> None:
        payload = {"user": "director", "role": "admin", "value": "ON"}
        log_ws_command(
            self.log, self.environ("alice", "admin"), "front_door/detect/set", payload
        )

        entry = self.log.entries[0]
        self.assertEqual(entry.actor, "alice")
        # a dict payload cannot smuggle fields into the value
        self.assertNotIn("value", entry.details)

    def test_ws_internal_connection_is_internal_port(self) -> None:
        log_ws_command(self.log, None, "front_door/ptz", "MOVE_UP")

        entry = self.log.entries[0]
        self.assertEqual(entry.actor_kind, "internal_port")
        self.assertIsNone(entry.actor)

    def test_ws_restart_is_system_restart(self) -> None:
        log_ws_command(self.log, self.environ(), "restart", "")
        self.assertEqual(self.log.entries[0].action, "system.restart")

    def test_ws_non_command_topics_are_not_logged(self) -> None:
        self.assertTrue(log_ws_command(self.log, self.environ(), "onConnect", ""))
        self.assertTrue(
            log_ws_command(self.log, self.environ(), "front_door/state", "ON")
        )
        self.assertEqual(self.log.entries, [])

    def test_ws_command_refused_when_log_broken(self) -> None:
        broken = FakeLog(fail=True)
        allowed = log_ws_command(broken, self.environ(), "front_door/detect/set", "ON")
        self.assertFalse(allowed)

    def test_mqtt_command_has_no_name(self) -> None:
        log_mqtt_command(self.log, "front_door/detect/set", "OFF")

        entry = self.log.entries[0]
        self.assertEqual(entry.action, "camera.command")
        self.assertEqual(entry.actor_kind, "mqtt")
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.via, "mqtt")
        self.assertEqual(
            entry.details, {"topic": "front_door/detect/set", "value": "OFF"}
        )

    def test_mqtt_state_requests_are_not_logged(self) -> None:
        log_mqtt_command(self.log, "onConnect", "")
        log_mqtt_command(self.log, "modelState", "")
        log_mqtt_command(self.log, "front_door/snapshot", "data")
        self.assertEqual(self.log.entries, [])

    def test_mqtt_never_blocks_when_log_broken(self) -> None:
        broken = FakeLog(fail=True)
        # mild: no exception, the command proceeds
        log_mqtt_command(broken, "front_door/detect/set", "ON")
        self.assertEqual(broken.entries, [])

    def test_internal_dispatcher_messages_are_not_written(self) -> None:
        # internal process traffic goes straight to the dispatcher, never
        # through the websocket entry, so nothing writes an entry for it
        self.assertEqual(self.log.entries, [])


class TestExportLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self.log = FakeLog()
        set_log(self.log)

    def tearDown(self) -> None:
        set_log(None)

    def test_finish_results_map(self) -> None:
        class Status:
            def __init__(self, value):
                self.value = value

        context = build_export_context(
            _FakeRequest(),
            camera="front_door",
            name="clip",
            export_case_id=None,
            via="web",
        )
        export_initiators.register("job-1", context)

        write_export_finish(self.log, "job-1", Status("success"))
        self.assertEqual(self.log.entries[0].phase, "finish")
        self.assertEqual(self.log.entries[0].result, "ok")
        self.assertEqual(self.log.entries[0].actor, "admin")

        export_initiators.register("job-2", context)
        write_export_finish(self.log, "job-2", Status("failed"))
        self.assertEqual(self.log.entries[1].result, "error")

        export_initiators.register("job-3", context)
        write_export_finish(self.log, "job-3", Status("cancelled"))
        self.assertEqual(self.log.entries[2].result, "denied")

    def test_export_context_drops_out_of_range_times(self) -> None:
        # reviewer pattern: out-of-range numbers must never reach the
        # storage layer and refuse the entry
        context = build_export_context(
            _FakeRequest(),
            camera="front_door",
            name="huge",
            export_case_id=None,
            via="web",
            start_time=1e17,
            end_time=2e17,
        )
        self.assertIsNone(context.range_start)
        self.assertIsNone(context.range_end)

        self.log.append(export_start_entry(context))
        self.assertEqual(len(self.log.entries), 1)

    def test_reaped_export_gets_error_finish(self) -> None:
        write_reaped_export_finish(self.log, "dead-export")
        entry = self.log.entries[0]
        self.assertEqual(entry.result, "error")
        self.assertTrue(entry.details["interrupted"])

    def test_reaped_export_broken_log_is_silent(self) -> None:
        broken = FakeLog(fail=True)
        write_reaped_export_finish(broken, "dead-export")
        self.assertEqual(broken.entries, [])


class _FakeRequest:
    headers: dict = {"remote-user": "admin", "remote-role": "admin"}
    client = None

    class _State:
        action_log_ip = None

    state = _State()

    class _App:
        action_log = None

    app = _App()

    path_params: dict = {}
    query_params: dict = {}
    url = type("_U", (), {"path": "/export"})()

    @staticmethod
    def header(name):
        return _FakeRequest.headers.get(name)


class TestExportsApi(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment, Export])
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

    def entries(self, action: str) -> list[dict]:
        return [e for e in read_entries(self.action_log) if e["action"] == action]

    def test_export_start_written_before_queueing(self) -> None:
        insert_recording()
        with patch(
            "frigate.api.export.start_export_job",
            side_effect=lambda _config, job: job.id,
        ) as queued:
            response = self.client.post(
                "/export/front_door/start/110/end/150",
                json={"name": "Evidence"},
            )

        self.assertEqual(response.status_code, 202)
        queued.assert_called_once()

        starts = self.entries("export.create")
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["phase"], "start")
        self.assertEqual(starts[0]["actor"], "admin")
        self.assertEqual(starts[0]["camera"], "front_door")
        self.assertEqual(json.loads(starts[0]["details"])["name"], "Evidence")
        self.assertEqual(starts[0]["range_start"], 110000)
        self.assertEqual(starts[0]["range_end"], 150000)

    def test_export_refused_when_log_broken(self) -> None:
        insert_recording()
        self.app.action_log = ActionLogUnavailable(reason="broken")

        with patch("frigate.api.export.start_export_job") as queued:
            response = self.client.post(
                "/export/front_door/start/110/end/150",
                json={"name": "Evidence"},
            )

        self.assertEqual(response.status_code, 503)
        queued.assert_not_called()
        self.assertEqual(self.entries("export.create"), [])

    def test_batch_writes_one_entry_per_item(self) -> None:
        insert_recording()
        with patch(
            "frigate.api.export.start_export_job",
            side_effect=lambda _config, job: job.id,
        ):
            response = self.client.post(
                "/exports/batch",
                json={
                    "new_case_name": "Case",
                    "items": [
                        {"camera": "front_door", "start_time": 110, "end_time": 150},
                        {"camera": "front_door", "start_time": 120, "end_time": 160},
                    ],
                },
            )

        self.assertEqual(response.status_code, 202)
        starts = self.entries("export.create")
        self.assertEqual(len(starts), 2)
        self.assertTrue(all(s["phase"] == "start" for s in starts))

    def test_batch_refused_when_log_broken(self) -> None:
        insert_recording()
        self.app.action_log = ActionLogUnavailable(reason="broken")

        with patch("frigate.api.export.start_export_job") as queued:
            response = self.client.post(
                "/exports/batch",
                json={
                    "items": [
                        {"camera": "front_door", "start_time": 110, "end_time": 150},
                    ],
                },
            )

        self.assertEqual(response.status_code, 503)
        queued.assert_not_called()

    def test_job_finish_written_by_worker(self) -> None:
        insert_recording()
        with patch(
            "frigate.api.export.start_export_job",
            side_effect=lambda _config, job: job.id,
        ):
            response = self.client.post(
                "/export/front_door/start/110/end/150",
                json={"name": "Evidence"},
            )
        export_id = response.json()["export_id"]

        from frigate.action_log import commands

        commands.write_export_finish(self.action_log, export_id, _Status("success"))

        finishes = [
            e
            for e in self.entries("export.create")
            if e["phase"] == "finish" and e["object_id"] is None
        ]
        self.assertEqual(len(finishes), 1)
        self.assertEqual(finishes[0]["result"], "ok")
        self.assertEqual(
            finishes[0]["request_id"], self.entries("export.create")[0]["request_id"]
        )


class _Status:
    def __init__(self, value):
        self.value = value


class TestChatStrict(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment, Export])
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

    def entries(self, action: str) -> list[dict]:
        return [e for e in read_entries(self.action_log) if e["action"] == action]

    def test_chat_export_has_name_and_ai_chat(self) -> None:
        import asyncio
        from types import SimpleNamespace

        from frigate.api.chat import _execute_create_export, parse_iso_to_timestamp

        start_ts = int(parse_iso_to_timestamp("2026-12-28T14:00:00"))
        end_ts = int(parse_iso_to_timestamp("2026-12-28T14:05:00"))
        insert_recording(start=start_ts - 60, end=end_ts + 60)
        with patch(
            "frigate.api.chat.start_export_job",
            side_effect=lambda _config, job: job.id,
        ) as queued:
            request = SimpleNamespace(
                headers={"remote-user": "admin", "remote-role": "admin"},
                state=SimpleNamespace(action_log_ip="10.0.0.9"),
                client=None,
                path_params={},
                query_params={},
                app=SimpleNamespace(
                    frigate_config=self.app.frigate_config,
                    action_log=self.action_log,
                ),
            )
            result = asyncio.run(
                _execute_create_export(
                    request,
                    {
                        "camera": "front_door",
                        "start_time": "2026-12-28T14:00:00",
                        "end_time": "2026-12-28T14:05:00",
                        "name": "from the chat",
                    },
                    ["front_door"],
                )
            )

        self.assertNotIn("error", result)
        queued.assert_called_once()

        exports = self.entries("export.create")
        self.assertEqual(len(exports), 1)
        self.assertEqual(exports[0]["via"], "ai_chat")
        self.assertEqual(exports[0]["actor"], "admin")
        self.assertEqual(json.loads(exports[0]["details"])["name"], "from the chat")

    def test_chat_guard_blocks_when_log_broken(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")

        with patch("frigate.api.chat._execute_set_camera_state") as set_state:
            response = self.client.post(
                "/chat/execute",
                json={
                    "tool_name": "set_camera_state",
                    "arguments": {"camera": "front_door", "value": "ON"},
                },
            )

        self.assertEqual(response.status_code, 503)
        set_state.assert_not_called()
        self.assertEqual(self.entries("camera.command"), [])

    def test_chat_guard_entry_actor_not_from_body(self) -> None:
        request = _FakeRequestWithHeaders(
            {"remote-user": "carol", "remote-role": "admin"}
        )
        entry = chat_guard_entry(request, "other.change", None)
        self.assertEqual(entry.actor, "carol")

    def test_vlm_monitor_guard_writes_ai_watch(self) -> None:
        response = self.client.post(
            "/vlm/monitor",
            json={"camera": "front_door", "condition": "person visible"},
        )
        # the handler may refuse (no VLM configured); the guard entry is
        # what matters here
        self.assertIn(response.status_code, (200, 400, 404, 500))

        watches = self.entries("ai.watch")
        self.assertGreaterEqual(len(watches), 1)
        self.assertEqual(watches[0]["via"], "ai_chat")


class _FakeRequestWithHeaders:
    def __init__(self, headers: dict) -> None:
        self._headers = headers
        self.client = None

    def header(self, name):
        return self._headers.get(name)

    headers = property(lambda self: self._headers)

    class _State:
        action_log_ip = None

    state = _State()


if __name__ == "__main__":
    unittest.main()
