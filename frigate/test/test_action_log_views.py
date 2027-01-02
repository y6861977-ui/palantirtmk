"""Tests for the viewing groups of the action log (work plan row 4).

The rules of a group and the background writer are tested alone, then the
routes of the API and `/auth` with the headers nginx sets.
testing-scripts/action_log_nginx_integration.py checks the same with the
complete nginx.conf.
"""

import base64
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from fastapi import Response

from frigate.action_log import (
    ActionLogEntryError,
    ActionLogUnavailable,
    ActionLogWriteError,
    NewActionLogEntry,
)
from frigate.action_log import views as views_module
from frigate.action_log.api import is_download_flag
from frigate.action_log.grouping import (
    GROUP_MAX_AGE_SECONDS,
    GROUP_WINDOW_SECONDS,
    HOUR_MS,
    ViewGrouping,
    whole_hours,
)
from frigate.action_log.storage import INT64_MAX
from frigate.action_log.views import ViewRecorder
from frigate.models import Event, Previews, Recordings, ReviewSegment, User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

from .test_action_log_api import read_entries
from .test_action_log_grouping import FakeClockTestCase
from .test_action_log_media import INTERNAL_PORT, DownloadTestCase

HOUR = 1766952000  # 2025-12-28 20:00:00 UTC
BASE = HOUR * 1000


def view(
    start: int | None = BASE,
    end: int | None = BASE + 10_000,
    *,
    action: str = "view.archive",
    camera: str = "cam1",
    ts_ms: int = 1,
) -> NewActionLogEntry:
    return NewActionLogEntry(
        ts_ms=ts_ms,
        actor_kind="user",
        actor="boss",
        ip="10.0.0.9",
        via="web",
        action=action,
        phase="start" if action == "view.archive" else "single",
        result="ok",
        camera=camera,
        range_start=start,
        range_end=end,
        request_id="r",
    )


class FakeLog:
    """Keeps entries in a list; can be slow or broken."""

    def __init__(self) -> None:
        self.entries: list[NewActionLogEntry] = []
        self.error: Exception | None = None
        self.answer = threading.Event()
        self.answer.set()

    def append_batch(self, entries: list[NewActionLogEntry]) -> None:
        self.answer.wait(10)
        if self.error is not None:
            raise self.error
        if any(entry.camera == "invalid" for entry in entries):
            raise ActionLogEntryError("invalid")
        self.entries.extend(entries)


class TestWholeHours(unittest.TestCase):
    def test_ranges_are_rounded_outward(self) -> None:
        hour = (BASE, BASE + HOUR_MS)
        for start, end, expected in (
            (BASE, BASE + HOUR_MS, hour),
            (BASE + 1, BASE + HOUR_MS - 1, hour),
            (BASE, BASE, hour),
            (BASE + 10, BASE + 5, hour),
            (BASE - 1, BASE + 1, (BASE - HOUR_MS, BASE + HOUR_MS)),
            (BASE, BASE + HOUR_MS + 1, (BASE, BASE + 2 * HOUR_MS)),
        ):
            self.assertEqual(whole_hours(start, end), expected, (start, end))

    def test_the_result_can_always_be_stored(self) -> None:
        self.assertEqual(whole_hours(0, INT64_MAX)[1], INT64_MAX)


class TestGroups(FakeClockTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.groups = ViewGrouping(limit=3)

    def begin(self, entry: NewActionLogEntry, key: str = "key") -> bool:
        span = whole_hours(entry.range_start, entry.range_end)
        first = self.groups.begin((key,), entry=entry, span=span)
        self.groups.started(entry)
        return first

    def test_a_range_belongs_to_a_group_that_covers_it(self) -> None:
        two_hours = view(BASE, BASE + 2 * HOUR_MS)
        self.assertTrue(self.begin(two_hours))
        # rewinding inside the recorded hours
        self.assertFalse(self.begin(view(BASE + HOUR_MS, BASE + 2 * HOUR_MS)))
        # partly beyond them: footage that no entry names yet
        self.assertTrue(self.begin(view(BASE + HOUR_MS, BASE + 3 * HOUR_MS)))

    def test_jumping_between_hours_writes_each_hour_once(self) -> None:
        started = [
            self.begin(view(BASE + hour * HOUR_MS, BASE + hour * HOUR_MS + 5))
            for hour in (0, 1, 0, 1, 0)
        ]
        self.assertEqual(started, [True, True, False, False, False])
        self.groups.close_all()
        self.assertEqual(
            sorted(group.requests for group in self.groups.take_ended()), [2, 3]
        )

    def test_a_group_ends_without_a_new_request(self) -> None:
        self.begin(view(ts_ms=5))
        self.begin(view(ts_ms=7))
        self.now += GROUP_WINDOW_SECONDS
        self.assertEqual(self.groups.take_ended(), [])
        self.now += 1
        (group,) = self.groups.take_ended()
        self.assertEqual((group.requests, group.last_request_ms), (2, 7))
        self.assertEqual(self.groups.take_ended(), [])
        self.assertEqual((len(self.groups), self.groups.finishes_due), (0, 0))

    def test_a_busy_group_ends_by_age(self) -> None:
        for _ in range(GROUP_MAX_AGE_SECONDS // 60 + 1):
            self.begin(view())
            self.now += 60
        self.assertEqual(len(self.groups.take_ended()), 1)

    def test_memory_is_limited_and_no_finish_is_lost(self) -> None:
        for number in range(5):
            self.begin(view(), f"key{number}")
        self.assertEqual(len(self.groups), 3)
        self.assertEqual(len(self.groups.take_ended()), 2)
        # nobody collects them: also this list stays small
        for number in range(20):
            self.begin(view(), f"other{number}")
        self.assertEqual(self.groups.finishes_due, 6)

    def test_a_cancelled_group_gets_no_finish(self) -> None:
        entry = view()
        self.begin(entry)
        self.groups.cancel(("key",), whole_hours(BASE, BASE + 1))
        self.assertEqual(self.groups.finishes_due, 0)
        self.assertTrue(self.begin(entry))

    def test_no_finish_before_the_start_is_stored(self) -> None:
        span = whole_hours(BASE, BASE + 1)
        first, second = view(), view()
        self.groups.begin(("key",), entry=first, span=span)
        self.groups.close_all()
        self.assertEqual(self.groups.take_ended(), [])
        self.assertEqual(self.groups.finishes_due, 1)

        # a new group with the same key is not mixed up with it
        self.groups.begin(("key",), entry=second, span=span)
        self.assertTrue(self.groups.started(first))
        (group,) = self.groups.take_ended()
        self.assertIs(group.entry, first)
        self.assertFalse(self.groups.started(second))

    def test_a_start_that_failed_after_the_end_gets_no_finish(self) -> None:
        span = whole_hours(BASE, BASE + 1)
        first, second = view(), view()
        self.groups.begin(("key",), entry=first, span=span)
        self.groups.close_all()
        self.groups.begin(("key",), entry=second, span=span)
        self.groups.cancel(("key",), span, first)
        self.assertEqual(self.groups.take_ended(), [])
        # the second one still runs
        self.assertEqual((len(self.groups), self.groups.finishes_due), (1, 1))
        self.groups.cancel(("key",), span, second)
        self.assertEqual((len(self.groups), self.groups.finishes_due), (0, 0))
        self.assertEqual(self.groups._waiting, {})


class TestRecorder(unittest.TestCase):
    def setUp(self) -> None:
        self.log = FakeLog()
        self.groups = ViewGrouping()
        self.recorder = ViewRecorder(lambda: self.log, self.groups)
        self.addCleanup(self.recorder.close)
        self.addCleanup(self.log.answer.set)

    def phases(self) -> list[str]:
        return [entry.phase for entry in self.log.entries]

    def test_a_locked_log_holds_up_nobody(self) -> None:
        self.log.answer.clear()
        started = time.monotonic()
        for number in range(200):
            self.recorder.record(view(camera=f"cam{number}"))
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.log.entries, [])

        self.log.answer.set()
        self.assertTrue(self.recorder.flush())
        # everything arrives, in the order of the requests
        self.assertEqual(
            [entry.camera for entry in self.log.entries],
            [f"cam{number}" for number in range(200)],
        )

    def test_waiting_entries_are_limited(self) -> None:
        self.log.answer.clear()
        with patch.object(views_module, "PENDING_LIMIT", 10):
            for number in range(500):
                self.recorder.record(view(camera=f"cam{number}"))
        self.assertLessEqual(len(self.recorder._pending), 10)
        self.log.answer.set()
        self.recorder.flush()
        # a view that found no room is not hidden: it tries again
        stored = len(self.log.entries)
        self.recorder.record(view(camera="cam499"))
        self.recorder.flush()
        self.assertEqual(len(self.log.entries), stored + 1)

    def test_a_refused_entry_is_tried_again_by_the_next_request(self) -> None:
        self.log.error = ActionLogWriteError("full")
        with self.assertLogs("frigate.action_log.views", "ERROR") as logs:
            for _ in range(3):
                self.recorder.record(view())
                self.recorder.flush()
        # one message per outage, not one per picture
        self.assertEqual(len(logs.output), 1)

        self.log.error = None
        self.recorder.record(view())
        self.recorder.flush()
        self.assertEqual(self.phases(), ["start"])

    def test_one_bad_entry_takes_no_other_with_it(self) -> None:
        self.log.answer.clear()
        for camera in ("cam1", "invalid", "cam2"):
            self.recorder.record(view(camera=camera))
        self.log.answer.set()
        with self.assertLogs("frigate.action_log.views", "ERROR"):
            self.recorder.flush()
        self.assertEqual([e.camera for e in self.log.entries], ["cam1", "cam2"])

    def test_the_sweep_writes_the_finish_on_its_own(self) -> None:
        self.groups._window = 0.2
        with patch.object(views_module, "SWEEP_SECONDS", 0.05):
            self.recorder.record(view(ts_ms=5))
            self.recorder.record(view(ts_ms=7))
            deadline = time.monotonic() + 10
            while len(self.log.entries) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertEqual(self.phases(), ["start", "finish"])
        finish = self.log.entries[1]
        self.assertEqual(finish.request_id, "r")
        self.assertEqual(finish.details, {"requests": 2, "last_request_ms": 7})

    def test_the_thread_ends_when_nothing_is_open(self) -> None:
        with patch.object(views_module, "SWEEP_SECONDS", 0.05):
            self.recorder.record(view(None, None, action="view.live"))
            deadline = time.monotonic() + 10
            while self.recorder._thread and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertIsNone(self.recorder._thread)
        self.assertEqual(self.phases(), ["single"])

    def test_close_writes_every_finish_and_can_start_again(self) -> None:
        for number in range(250):
            self.recorder.record(view(camera=f"cam{number}"))
        self.recorder.close()
        # each start comes before its own finish; a busy computer may write the
        # first finishes before the last starts
        order = {
            (entry.camera, entry.phase): i for i, entry in enumerate(self.log.entries)
        }
        self.assertEqual(len(self.log.entries), 500)
        self.assertEqual(len(order), 500)
        for number in range(250):
            camera = f"cam{number}"
            self.assertLess(order[camera, "start"], order[camera, "finish"])
        self.assertIsNone(self.recorder._thread)

        self.recorder.record(view())
        self.recorder.flush()
        self.assertEqual(self.phases()[-1], "start")

    def test_a_view_that_comes_while_closing_keeps_its_order(self) -> None:
        real = self.log.append_batch
        calls = []

        def append_batch(entries: list[NewActionLogEntry]) -> None:
            real(entries)
            calls.append(len(entries))
            if len(calls) == 1:
                # between the batch and the search for ended groups
                self.recorder.record(view(camera="late"))
                self.groups.close_all()

        self.log.append_batch = append_batch
        self.recorder.record(view(camera="early"))
        self.recorder.close()
        order = [(entry.camera, entry.phase) for entry in self.log.entries]
        for camera in ("early", "late"):
            self.assertLess(
                order.index((camera, "start")), order.index((camera, "finish"))
            )
        self.assertEqual(len(order), 4)

    def test_a_start_written_by_the_caller_while_closing(self) -> None:
        entry = view()
        self.groups.begin(("download",), entry=entry)
        self.recorder.close()
        self.assertEqual(self.log.entries, [])
        self.log.append_batch([entry])
        self.recorder.watch(entry)
        self.assertTrue(self.recorder.flush())
        self.assertEqual(self.phases(), ["start", "finish"])

    def test_close_does_not_wait_forever(self) -> None:
        self.log.answer.clear()
        self.recorder.record(view())
        started = time.monotonic()
        with self.assertLogs("frigate.action_log.views", "ERROR"):
            self.recorder.close(timeout=0.1)
        self.assertLess(time.monotonic() - started, 5)

    def test_parallel_requests_write_one_entry_and_are_all_counted(self) -> None:
        def burst() -> None:
            for _ in range(100):
                self.recorder.record(view())

        threads = [threading.Thread(target=burst) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.recorder.close()
        self.assertEqual(self.phases(), ["start", "finish"])
        self.assertEqual(self.log.entries[1].details["requests"], 800)


class TestViewingApi(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Previews, Recordings, ReviewSegment, User])
        self.minimal_config["auth"] = {
            "enabled": True,
            "roles": {"back_only": ["back_door"]},
        }
        self.minimal_config["cameras"]["back_door"] = self.minimal_config["cameras"][
            "front_door"
        ]
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app, raise_server_exceptions=False)
        self.action_log = self.app.action_log
        vod = patch(
            "frigate.api.media._vod_response",
            side_effect=lambda *_, **__: Response(content=b"{}"),
        )
        vod.start()
        self.addCleanup(vod.stop)

    def entries(self, action: str = "") -> list[dict]:
        self.app.state.action_log_views.flush()
        return [
            entry
            for entry in read_entries(self.action_log)
            if entry["action"].startswith(action)
        ]

    def ranges(self) -> list[tuple]:
        self.app.state.action_log_views.flush()
        return self.action_log._conn.execute(
            "SELECT range_start, range_end FROM action_log"
            " WHERE action = 'view.archive' AND phase = 'start' ORDER BY seq"
        ).fetchall()

    def test_360_segments_give_one_start_and_one_finish(self) -> None:
        for _ in range(360):
            self.client.get(f"/vod/front_door/start/{HOUR}/end/{HOUR + 3600}")
        # leaving the client runs the shutdown of the app
        with self.client:
            pass

        start, finish = self.entries("view.")
        self.assertEqual((start["phase"], finish["phase"]), ("start", "finish"))
        self.assertEqual(start["request_id"], finish["request_id"])
        self.assertEqual((start["camera"], start["result"]), ("front_door", "ok"))
        self.assertEqual(json.loads(finish["details"])["requests"], 360)

    def test_every_kind_of_archive_address_has_its_hours(self) -> None:
        self.insert_mock_event("e1", start_time=HOUR + 60, end_time=HOUR + 70)
        hour = (BASE, BASE + HOUR_MS)
        for url in (
            f"/vod/front_door/start/{HOUR + 5}/end/{HOUR + 50}",
            f"/vod/front_door/main/start/{HOUR}/end/{HOUR + 3600}",
            f"/vod/clip/front_door/start/{HOUR}/end/{HOUR + 3600}",
            "/vod/2025-12/28/20/front_door/UTC",
            # five hours ahead of UTC
            "/vod/2025-12/29/1/front_door/Asia,Ashgabat",
            "/vod/event/e1",
        ):
            with self.subTest(url=url):
                self.app.state.action_log_grouping.close_all()
                before = len(self.ranges())
                self.assertEqual(self.client.get(url).status_code, 200)
                self.assertEqual(self.ranges()[before:], [hour])

    def test_another_hour_is_a_new_entry_and_a_rewind_is_not(self) -> None:
        for hour in (0, 1, 0, 1):
            start = HOUR + hour * 3600
            self.client.get(f"/vod/front_door/start/{start}/end/{start + 3600}")
        self.assertEqual(
            self.ranges(),
            [(BASE, BASE + HOUR_MS), (BASE + HOUR_MS, BASE + 2 * HOUR_MS)],
        )

    def test_a_refused_foreign_camera_is_recorded_once(self) -> None:
        bob = {"remote-user": "bob", "remote-role": "back_only"}
        self.insert_mock_event("e1")
        for _ in range(3):
            for url in (
                f"/vod/front_door/start/{HOUR}/end/{HOUR + 10}",
                "/vod/event/e1",
                "/front_door/latest.jpg",
                "/preview/preview_front_door-1766952000.1.webp/thumbnail.webp",
            ):
                self.assertEqual(self.client.get(url, headers=bob).status_code, 403)

        entries = self.entries()
        self.assertEqual(len(entries), 4)
        for entry in entries:
            self.assertEqual(
                (entry["action"], entry["result"], entry["actor"], entry["camera"]),
                ("access.denied", "denied", "bob", "front_door"),
            )
            self.assertIn("resource", json.loads(entry["details"]))

    @staticmethod
    def add_thumbnails() -> None:
        _, picture = cv2.imencode(".jpg", np.zeros((90, 160, 3), np.uint8))
        Event.update(thumbnail=base64.b64encode(picture).decode()).execute()

    def test_a_download_is_never_hidden_in_a_view(self) -> None:
        self.insert_mock_event("e1")
        self.add_thumbnails()
        url = "/events/e1/thumbnail.jpg"
        self.assertEqual(self.client.get(url).status_code, 200)
        for value in ("true", "1", "yes", "True"):
            self.client.get(f"{url}?download={value}")
        self.client.get(f"{url}?download=false")

        starts = [e for e in self.entries("download.image") if e["phase"] == "start"]
        self.assertEqual(len(starts), 4)
        self.assertEqual({e["object_id"] for e in starts}, {"e1"})
        self.assertEqual({e["camera"] for e in starts}, {"front_door"})
        self.assertEqual(len(self.entries("view.images")), 1)

        self.app.action_log = ActionLogUnavailable(reason="broken")
        self.assertEqual(self.client.get(f"{url}?download=1").status_code, 503)
        self.assertNotEqual(self.client.get(url).status_code, 503)

    def test_download_flags(self) -> None:
        self.assertFalse(is_download_flag([]))
        for value in ("", "0", "false", "False", "no", "off", "f", "n"):
            self.assertFalse(is_download_flag([value]), value)
        for value in ("1", "true", "on", "t", "y", "2", "anything"):
            self.assertTrue(is_download_flag(["false", value]), value)

    def test_a_locked_log_does_not_slow_a_view(self) -> None:
        # another process holds the write lock of the real log
        blocker = self.action_log._open_connection()
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        for number in range(20):
            url = f"/vod/front_door/start/{HOUR + number * 3600}/end/{HOUR + number * 3600 + 9}"
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertLess(time.monotonic() - started, 2)
        blocker.execute("ROLLBACK")
        self.assertEqual(len(self.ranges()), 20)

    def test_a_missing_log_refuses_no_view(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")
        url = f"/vod/front_door/start/{HOUR}/end/{HOUR + 10}"
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_pictures_do_not_name_one_of_many(self) -> None:
        self.insert_mock_event("e1")
        self.insert_mock_event("e2")
        self.add_thumbnails()
        for event in ("e1", "e2"):
            self.client.get(f"/events/{event}/thumbnail.jpg?download=0")
        (entry,) = self.entries("view.images")
        self.assertEqual((entry["camera"], entry["object_id"]), ("front_door", None))

    def test_pictures_inside_a_list_are_views_of_their_cameras(self) -> None:
        for number, camera in enumerate(("front_door", "front_door", "back_door")):
            self.insert_mock_event(f"e{number}", camera=camera)
        Event.update(thumbnail="abc").execute()

        self.client.get("/events?include_thumbnails=0")
        self.assertEqual(self.entries("view.images"), [])
        for _ in range(2):
            self.assertEqual(self.client.get("/events").status_code, 200)
        self.assertEqual(
            [e["camera"] for e in self.entries("view.images")],
            ["back_door", "front_door"],
        )

    def test_live_pictures_name_their_kind(self) -> None:
        for _ in range(3):
            self.client.get("/front_door/latest.jpg")
        (entry,) = self.entries("view.live")
        self.assertEqual(json.loads(entry["details"])["kind"], "latest")

    def test_a_picture_that_does_not_exist_is_no_view(self) -> None:
        url = f"/preview/front_door/start/{HOUR}/end/{HOUR + 3600}"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.entries("view."), [])

    def test_a_silent_camera_is_marked(self) -> None:
        processor = Mock()
        processor.get_current_frame.return_value = np.zeros((72, 128, 3), np.uint8)
        self.app.detected_frames_processor = processor
        for age in (0, 3600, 3600, 0):
            processor.get_current_frame_time.return_value = time.time() - age
            self.client.get("/front_door/latest.jpg")
        self.assertEqual(
            [
                (entry["result"], json.loads(entry["details"]).get("no_signal"))
                for entry in self.entries("view.live")
            ],
            # without an older picture only a notice is shown
            [("ok", None), ("error", True)],
        )


class TestLiveThroughNginx(DownloadTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app.frigate_config.cameras["cam1"].live.streams = {"Sub": "cam1_sub"}
        exists = patch("frigate.api.auth._is_existing_go2rtc_stream", return_value=True)
        self.exists = exists.start()
        self.addCleanup(exists.stop)

    def live(self) -> list[tuple]:
        return [
            (e["actor"], e["camera"], e["result"], json.loads(e["details"]))
            for e in self.entries("view.live")
        ]

    def test_a_silent_camera_is_marked(self) -> None:
        processor = Mock()
        self.app.detected_frames_processor = processor
        for age in (3600, 3600, 0):
            processor.get_current_frame_time.return_value = time.time() - age
            self.assertEqual(self.ask("/live/mse/api/ws?src=cam1"), 202)
        self.assertEqual(
            [found.get("no_signal") for *_, found in self.live()], [True, None]
        )

    def test_one_entry_per_person_camera_and_kind(self) -> None:
        with patch("frigate.action_log.media_auth.os.path.isfile", return_value=True):
            for _ in range(3):
                for url in (
                    "/live/mse/api/ws?src=cam1",
                    "/live/mse/api/ws?src=cam1_sub",
                    "/live/webrtc/api/ws?src=cam1_transcode_480p",
                    "/live/jsmpeg/cam1",
                    "/stream/cam1/index.m3u8",
                    "/live/mse/api/ws?src=front-door",
                    "/live/webrtc/webrtc.html?src=cam1",
                ):
                    self.assertEqual(self.ask(url), 202, url)
        self.ask("/live/jsmpeg/cam1", "bob")

        self.assertEqual(
            self.live(),
            [
                ("boss", "cam1", "ok", {"kind": "mse", "stream": "cam1"}),
                (
                    "boss",
                    "cam1",
                    "ok",
                    {"kind": "webrtc", "stream": "cam1_transcode_480p"},
                ),
                ("boss", "cam1", "ok", {"kind": "jsmpeg"}),
                ("boss", "cam1", "ok", {"kind": "hls"}),
                ("boss", "front-door", "ok", {"kind": "mse", "stream": "front-door"}),
                ("bob", "cam1", "ok", {"kind": "jsmpeg"}),
            ],
        )

    def test_the_webrtc_call_of_home_assistant(self) -> None:
        self.ask("/api/go2rtc/webrtc?src=cam1", x_original_method="POST")
        self.assertEqual(self.live()[0][3], {"kind": "webrtc", "stream": "cam1"})

    def test_the_internal_port_is_recorded(self) -> None:
        self.ask("/live/jsmpeg/cam1", port=INTERNAL_PORT)
        (entry,) = self.entries("view.live")
        self.assertEqual((entry["actor_kind"], entry["actor"]), ("internal_port", None))

    def test_a_foreign_camera_is_recorded_as_refused(self) -> None:
        for _ in range(3):
            self.assertEqual(self.ask("/live/mse/api/ws?src=front-door", "bob"), 403)
            # nginx connects, but the socket gets no pictures
            self.assertEqual(self.ask("/live/jsmpeg/front-door", "bob"), 202)

        self.assertEqual(self.live(), [])
        self.assertEqual(
            [
                (e["actor"], e["camera"], e["details"])
                for e in self.entries("access.denied")
            ],
            [
                ("bob", "front-door", '{"resource":"/live/mse"}'),
                ("bob", "front-door", '{"resource":"/live/jsmpeg"}'),
            ],
        )

    def test_an_unknown_stream_is_refused_and_not_copied(self) -> None:
        self.exists.return_value = False
        url = "/live/mse/api/ws?src=rtsp://root:geheim@10.0.0.1/a"
        self.assertEqual(self.ask(url), 403)
        self.assertEqual(self.ask(url, port=INTERNAL_PORT), 403)

        entries = self.entries("access.denied")
        self.assertEqual([e["actor_kind"] for e in entries], ["user", "internal_port"])
        self.assertNotIn("geheim", str(entries))

    def test_a_broken_log_refuses_no_live_video(self) -> None:
        self.ask("/live/jsmpeg/cam1")
        self.app.action_log = ActionLogUnavailable(reason="broken")
        for url in ("/live/jsmpeg/cam1", "/live/mse/api/ws?src=cam1"):
            self.assertEqual(self.ask(url), 202, url)


if __name__ == "__main__":
    unittest.main()
