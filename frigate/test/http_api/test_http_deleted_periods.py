"""Tests for the endpoint that explains why recorded video is missing."""

import time
from unittest.mock import patch

from fastapi import Request
from peewee import ModelDelete, OperationalError

from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
from frigate.models import (
    DeletedPeriod,
    Event,
    Recordings,
    ReviewSegment,
    UserReviewStatus,
)
from frigate.record.deleted_periods import DeletedPeriodRecorder, install_recorder
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

GUARD = {"remote-user": "guard", "remote-role": "guard"}


class TestHttpDeletedPeriods(BaseTestHttp):
    def setUp(self):
        super().setUp(
            [DeletedPeriod, Event, Recordings, ReviewSegment, UserReviewStatus]
        )
        cameras = self.minimal_config["cameras"]
        cameras["front_door"]["record"] = {"continuous": {"days": 7}}
        cameras["back_door"] = cameras["front_door"]
        self.minimal_config["auth"] = {"roles": {"guard": ["front_door"]}}
        self.app = super().create_app()

        # the real rights of the caller, not the mock that allows every camera
        del self.app.dependency_overrides[get_allowed_cameras_for_filter]

        self.recorder = DeletedPeriodRecorder(self.app.frigate_config)
        install_recorder(self.recorder)

    def tearDown(self):
        install_recorder(None)
        self.app.dependency_overrides.clear()
        super().tearDown()

    def add(self, camera: str, start: float, end: float, reason="disk_full"):
        DeletedPeriod.insert(
            camera=camera,
            stream_type="main",
            reason=reason,
            start_time=start,
            end_time=end,
            deleted_at=5000,
        ).execute()

    def get(self, headers: dict | None = None, **params) -> list[dict]:
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/recordings/deleted", params=params, headers=headers or {}
            )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_all_fields_oldest_first(self):
        self.add("back_door", 200, 300, "administrator")
        self.add("front_door", 100, 200)

        periods = self.get()
        self.assertEqual([p["start_time"] for p in periods], [100, 200])
        self.assertEqual(
            periods[0],
            {
                "camera": "front_door",
                "stream_type": "main",
                "reason": "disk_full",
                "start_time": 100,
                "end_time": 200,
                "deleted_at": 5000,
            },
        )

    def test_only_cameras_of_the_caller(self):
        self.add("front_door", 100, 200)
        self.add("back_door", 100, 200)
        # a camera that is no longer configured
        self.add("removed", 100, 200)

        def cameras(headers=None, **params):
            return sorted(p["camera"] for p in self.get(headers, **params))

        self.assertEqual(cameras(), ["back_door", "front_door"])
        self.assertEqual(cameras(cameras="back_door"), ["back_door"])
        self.assertEqual(cameras(GUARD), ["front_door"])
        self.assertEqual(cameras(GUARD, cameras="back_door"), [])
        self.assertEqual(cameras(GUARD, cameras="front_door,back_door"), ["front_door"])
        self.assertEqual(cameras(cameras=""), [])

    def test_range_returns_everything_that_touches_it(self):
        self.add("front_door", 100, 200)
        self.add("front_door", 300, 400)
        self.add("front_door", 500, 600)

        def starts(**params):
            return [p["start_time"] for p in self.get(**params)]

        self.assertEqual(starts(after=350, before=360), [300])
        self.assertEqual(starts(after=200, before=500), [300])
        self.assertEqual(starts(after=350), [300, 500])
        self.assertEqual(starts(before=350), [100, 300])

    def test_bad_range_is_refused(self):
        with AuthTestClient(self.app) as client:
            for value in ("nan", "inf", "yesterday"):
                response = client.get("/recordings/deleted", params={"after": value})
                self.assertEqual(response.status_code, 422, value)

    def test_deleting_recordings_is_remembered(self):
        now = int(time.time())
        super().insert_mock_recording("a", now - 1000, now - 990)
        super().insert_mock_recording("b", now - 990, now - 980)

        with AuthTestClient(self.app) as client:
            response = client.delete(
                f"/recordings/start/{now - 1000}/end/{now - 980}",
                params={"cameras": "front_door"},
            )
        self.assertEqual(response.status_code, 200)
        self.recorder.flush()

        periods = self.get()
        self.assertEqual(len(periods), 1)
        self.assertEqual(periods[0]["reason"], "administrator")
        self.assertEqual(periods[0]["start_time"], now - 1000)
        self.assertEqual(periods[0]["end_time"], now - 980)

    def test_deleting_a_review_item_is_remembered(self):
        async def user(request: Request):
            return {"username": "admin", "role": "admin"}

        self.app.dependency_overrides[get_current_user] = user
        now = int(time.time())
        super().insert_mock_recording("a", now - 1000, now - 980)
        super().insert_mock_review_segment("review", now - 1000, now - 980)

        with AuthTestClient(self.app) as client:
            response = client.post("/reviews/delete", json={"ids": ["review"]})
        self.assertEqual(response.status_code, 200)
        self.recorder.flush()

        periods = self.get()
        self.assertEqual(
            [(p["reason"], p["start_time"], p["end_time"]) for p in periods],
            [("administrator", now - 1000, now - 980)],
        )

    def delete_all(self) -> int:
        """Delete all recordings as an administrator. Returns the status code."""
        with AuthTestClient(self.app) as client:
            response = client.delete(
                f"/recordings/start/0/end/{time.time()}",
                params={"cameras": "front_door"},
            )
        self.recorder.flush()
        return response.status_code

    def test_deleting_video_past_its_retention_is_not_remembered(self):
        now = int(time.time())
        # continuous video is kept for 7 days and events for 10. The first one
        # only waits for the next run of the regular cleanup
        for name, age in (("a", 7 * 86400 + 1800), ("b", 10 * 86400 + 1800)):
            super().insert_mock_recording(name, now - age, now - age + 10)
        super().insert_mock_recording("old", now - 12 * 86400, now - 12 * 86400 + 10)

        self.assertEqual(self.delete_all(), 200)
        self.assertEqual(Recordings.select().count(), 0)
        self.assertEqual(self.get(), [])

    def test_a_refused_deletion_is_not_remembered(self):
        now = int(time.time())
        super().insert_mock_recording("a", now - 1000, now - 990)

        full = OperationalError("database or disk is full")
        with patch.object(ModelDelete, "execute", side_effect=full):
            self.assertEqual(self.delete_all(), 503)
        self.assertEqual(self.get(), [])

        # the file stays, and so does its entry
        with patch("frigate.api.deletion.Path.unlink", side_effect=OSError(30, "ro")):
            self.assertEqual(self.delete_all(), 200)
        self.assertEqual(Recordings.select().count(), 1)
        self.assertEqual(self.get(), [])

        self.assertEqual(self.delete_all(), 200)
        self.assertEqual(len(self.get()), 1)
