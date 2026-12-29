"""Tests for the viewing groups (work plan row 4).

Covers the design proofs: a burst of archive segment requests gives one
start and one finish; another hour starts a new entry; a refused foreign
camera is recorded as a denial; an explicit download is never hidden
inside a viewing group; groups close on shutdown, and after a crash the
start entries stay visible without a finish. Also the group memory bound
and the hour rounding of archive ranges.
"""

import json
import unittest
from unittest.mock import Mock, patch

from fastapi import Response

from frigate.action_log import ActionLogUnavailable
from frigate.action_log.api import HOUR_MS, ViewGroupManager
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

from .test_action_log_api import read_entries

BASE = 1766952000000  # 2026-12-28 19:00:00 UTC, on an hour boundary


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_manager(clock: FakeClock, **kwargs) -> ViewGroupManager:
    return ViewGroupManager(clock=clock.monotonic, **kwargs)


def record(
    manager: ViewGroupManager,
    clock: FakeClock,
    action: str = "view.archive",
    camera: str = "front_door",
    start: int | None = None,
    end: int | None = None,
) -> list[str]:
    """Record one request and return the phases of the events it produced."""
    events = manager.record(
        actor_kind="user",
        actor="admin",
        role="admin",
        ip="10.0.0.9",
        via="web",
        action=action,
        camera=camera,
        range_start=start,
        range_end=end,
    )
    clock.advance(1)
    return [e.phase for e in events]


class TestViewGroupManager(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.manager = make_manager(self.clock)

    def test_archive_burst_gives_one_start_and_one_finish(self) -> None:
        # 360 segments of one archive session
        phases = []
        for i in range(360):
            phases.extend(
                record(self.manager, self.clock, start=BASE, end=BASE + 10_000)
            )
        self.assertEqual(phases, ["start"])
        self.assertEqual(self.manager.close_all()[0].phase, "finish")

    def test_another_hour_gives_a_new_entry(self) -> None:
        self.assertEqual(
            record(self.manager, self.clock, start=BASE, end=BASE + 10_000),
            ["start"],
        )
        # a rewind inside the recorded hour adds nothing
        self.assertEqual(
            record(self.manager, self.clock, start=BASE + 1000, end=BASE + 2000),
            [],
        )
        # the next hour is a new entry, and the old group closes first
        self.assertEqual(
            record(
                self.manager,
                self.clock,
                start=BASE + 2 * HOUR_MS,
                end=BASE + 2 * HOUR_MS + 10_000,
            ),
            ["finish", "start"],
        )

    def test_archive_range_rounds_out_to_hours(self) -> None:
        events = self.manager.record(
            actor_kind="user",
            actor="admin",
            role="admin",
            ip="10.0.0.9",
            via="web",
            action="view.archive",
            camera="front_door",
            range_start=BASE + 60_000,
            range_end=BASE + HOUR_MS - 30_000,
        )
        self.assertEqual(events[0].group.range_start, BASE)
        self.assertEqual(events[0].group.range_end, BASE + HOUR_MS)

    def test_group_closes_after_silence_and_age(self) -> None:
        self.assertEqual(
            record(self.manager, self.clock, start=BASE, end=BASE + 1000),
            ["start"],
        )
        self.clock.advance(700)
        # ten minutes of silence: the old group finishes, a new one opens
        self.assertEqual(
            record(self.manager, self.clock, start=BASE, end=BASE + 1000),
            ["finish", "start"],
        )
        self.clock.advance(3700)
        self.assertEqual(
            record(self.manager, self.clock, start=BASE, end=BASE + 1000),
            ["finish", "start"],
        )

    def test_live_has_no_finish(self) -> None:
        record(self.manager, self.clock, action="view.live")
        events = self.manager.close_all()
        self.assertEqual(events, [])

    def test_finish_carries_the_request_count(self) -> None:
        record(self.manager, self.clock, start=BASE, end=BASE + 1000)
        for _ in range(4):
            record(self.manager, self.clock, start=BASE, end=BASE + 1000)
        self.clock.advance(700)
        transitions = self.manager.record(
            actor_kind="user",
            actor="admin",
            role="admin",
            ip="10.0.0.9",
            via="web",
            action="view.archive",
            camera="front_door",
            range_start=BASE + 3 * HOUR_MS,
            range_end=BASE + 3 * HOUR_MS,
        )
        # the hour jump closed the old group with its request count
        finish = [e for e in transitions if e.phase == "finish"]
        self.assertEqual(len(finish), 1)
        self.assertEqual(finish[0].group.count, 5)

    def test_memory_is_bounded(self) -> None:
        manager = make_manager(self.clock, max_groups=10)
        for i in range(50):
            record(manager, self.clock, camera=f"camera_{i}")
        self.assertLessEqual(len(manager._groups), 10)

    def test_rollback_drops_an_unwritten_group(self) -> None:
        events = self.manager.record(
            actor_kind="user",
            actor="admin",
            role="admin",
            ip="10.0.0.9",
            via="web",
            action="view.archive",
            camera="front_door",
            range_start=BASE,
            range_end=BASE + 1000,
        )
        self.assertEqual([e.phase for e in events], ["start"])
        self.manager.rollback(events)
        # the next request must open the group again, not be swallowed
        self.assertEqual(
            record(self.manager, self.clock, start=BASE, end=BASE + 1000),
            ["start"],
        )


class TestViewingApi(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log
        self.vod_patch = patch(
            "frigate.api.media._vod_response",
            return_value=Response(content=b"seg", media_type="video/mp2t"),
        )
        self.vod_patch.start()
        self.addCleanup(self.vod_patch.stop)

    def views(self, action: str) -> list[dict]:
        return [e for e in read_entries(self.action_log) if e["action"] == action]

    def test_segments_produce_one_start_and_one_finish(self) -> None:
        # 360 segment requests of one archive session: one start entry and,
        # at close, one finish
        for _ in range(360):
            response = self.client.get(
                "/vod/front_door/start/1766952000/end/1766952010"
            )
            self.assertEqual(response.status_code, 200)

        archive = self.views("view.archive")
        starts = [e for e in archive if e["phase"] == "start"]
        self.assertEqual(len(starts), 1)

        # closing the groups (shutdown) writes the single finish
        from frigate.action_log.api import _view_group_entry

        manager = self.app.state.action_log_view_groups
        for event in manager.close_all():
            self.action_log.append(
                _view_group_entry(event.group, event.phase, 1767000000000)
            )

        archive = self.views("view.archive")
        finishes = [e for e in archive if e["phase"] == "finish"]
        self.assertEqual(len(finishes), 1)
        self.assertEqual(starts[0]["request_id"], finishes[0]["request_id"])
        self.assertGreaterEqual(json.loads(finishes[0]["details"])["requests"], 360)

    def test_another_hour_gives_a_new_entry(self) -> None:
        for start in (1, 1 + 2 * 3600):
            response = self.client.get(
                f"/vod/front_door/start/{start}/end/{start + 10}"
            )
            self.assertEqual(response.status_code, 200)

        archive = self.views("view.archive")
        starts = [e for e in archive if e["phase"] == "start"]
        # the hour boundary forces a second entry
        self.assertGreaterEqual(len(starts), 2)

    def test_refused_foreign_camera_is_recorded(self) -> None:
        self.minimal_config["auth"] = {
            "enabled": True,
            "roles": {"back_only": ["back_door"]},
        }
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

        limited = {"remote-user": "bob", "remote-role": "back_only"}
        response = self.client.get("/vod/front_door/start/1/end/2", headers=limited)
        self.assertEqual(response.status_code, 403)

        denials = self.views("access.denied")
        self.assertEqual(len(denials), 1)
        self.assertEqual(json.loads(denials[0]["details"])["camera"], "front_door")

    def test_download_is_never_hidden_in_a_view_group(self) -> None:
        self.insert_mock_event("e1")
        for _ in range(2):
            response = self.client.get("/events/e1/snapshot.jpg?download=true")
            self.assertIn(response.status_code, (200, 404))

        downloads = self.views("download.image")
        self.assertEqual(len(downloads), 2)
        self.assertEqual(downloads[0]["result"], "issued")
        self.assertEqual(self.views("view.images"), [])

    def test_viewing_never_refused_because_of_the_log(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")

        response = self.client.get("/vod/front_door/start/1/end/2")

        self.assertIn(response.status_code, (200, 404))

    def test_groups_close_on_shutdown(self) -> None:
        self.client.get("/vod/front_door/start/1/end/2")

        with self.client:
            pass  # leaving the client context runs lifespan shutdown

        archive = self.views("view.archive")
        finishes = [e for e in archive if e["phase"] == "finish"]
        self.assertEqual(len(finishes), 1)
        self.assertEqual(json.loads(finishes[0]["details"])["requests"], 1)

    def test_after_a_crash_open_groups_stay_visible(self) -> None:
        # simulate a crash: the manager state is gone, the start entry stays
        response = self.client.get("/vod/front_door/start/1/end/2")
        self.assertEqual(response.status_code, 200)
        self.app.state.action_log_view_groups = ViewGroupManager()

        archive = self.views("view.archive")
        starts = [e for e in archive if e["phase"] == "start"]
        finishes = [e for e in archive if e["phase"] == "finish"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(finishes, [])


if __name__ == "__main__":
    unittest.main()
