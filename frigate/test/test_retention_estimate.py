"""The retention warning weighs each kind of retention with its real share."""

import logging
import os
import time
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.config import FrigateConfig
from frigate.const import STREAM_TYPE_MAIN, STREAM_TYPE_SUB
from frigate.models import Event, Recordings, ReviewSegment
from frigate.record.retention_estimate import (
    SECONDS_PER_DAY,
    _merged_seconds,
    estimate_stream_mb,
)
from frigate.storage import RETENTION_ESTIMATE_INTERVAL, StorageMaintainer
from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS

# one row stands for ten minutes of video
STEP = 600
STEPS_PER_DAY = SECONDS_PER_DAY // STEP
STEP_MB = 100.0
DAY_MB = STEP_MB * STEPS_PER_DAY


class RetentionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        migrate_db = SqliteDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        del logging.getLogger("peewee_migrate").handlers[:]
        Router(migrate_db).run()
        migrate_db.close()
        self.db = SqliteQueueDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        self.db.bind([Event, Recordings, ReviewSegment])
        self.now = time.time()

    def tearDown(self) -> None:
        if not self.db.is_closed():
            self.db.close()

        for file in TEST_DB_CLEANUPS:
            try:
                os.remove(file)
            except OSError:
                pass

    def config(self, **record: Any) -> FrigateConfig:
        sub_input = {"path": "rtsp://10.0.0.1:554/sub", "roles": ["record_sub"]}
        return FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "cameras": {
                    "shop": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect", "record"],
                                },
                                *([sub_input] if "sub" in record else []),
                            ]
                        },
                        "detect": {"height": 1080, "width": 1920, "fps": 5},
                        "record": {"enabled": True, **record},
                    }
                },
            }
        )

    def record(
        self,
        days: float,
        motion_every: int = 1,
        stream_type: str = STREAM_TYPE_MAIN,
        only_motion: bool = False,
    ) -> None:
        """Fill the last days with recordings, every nth one with motion."""
        rows = []

        for i in range(round(days * STEPS_PER_DAY)):
            motion = int(i % motion_every == 0)

            if only_motion and not motion:
                continue

            start = self.now - (i + 1) * STEP
            rows.append(
                {
                    "id": f"{stream_type}-{i}",
                    "camera": "shop",
                    "path": f"/{stream_type}/{i}.mp4",
                    "stream_type": stream_type,
                    "start_time": start,
                    "end_time": start + STEP,
                    "duration": STEP,
                    "segment_size": STEP_MB,
                    "motion": motion,
                    "objects": 0,
                    "dBFS": 0,
                }
            )

        for i in range(0, len(rows), 50):
            Recordings.insert_many(rows[i : i + 50]).execute()

    def review(self, severity: str, days_ago: float, seconds: float) -> None:
        start = self.now - days_ago * SECONDS_PER_DAY
        ReviewSegment.create(
            id=f"{severity}-{days_ago}",
            camera="shop",
            start_time=start,
            end_time=start + seconds,
            severity=severity,
            thumb_path=f"/{severity}-{days_ago}",
            data={},
        )

    def estimate(
        self,
        config: FrigateConfig,
        proven_short: bool = False,
        stream_type: str = STREAM_TYPE_MAIN,
    ) -> float | None:
        return estimate_stream_mb(
            config.cameras["shop"], stream_type, self.now, proven_short
        )

    def assertDays(self, estimate: float | None, days: float) -> None:
        """The estimate equals this many days of continuous video."""
        assert estimate is not None
        self.assertAlmostEqual(estimate / DAY_MB, days, delta=days * 0.02 + 0.02)


def days(value: float) -> dict[str, Any]:
    return {"days": value}


def events(value: float) -> dict[str, Any]:
    return {"retain": {"days": value}, "pre_capture": 0, "post_capture": 0}


class TestEstimate(RetentionTestCase):
    def test_long_kept_alerts_count_only_with_their_share(self) -> None:
        """14 days of video and 30 days of alerts do not need 30 days of video."""
        config = self.config(
            continuous=days(14), alerts=events(30), detections=events(30)
        )
        self.record(8, motion_every=2)

        for day in range(1, 7):
            # 1% of the day
            self.review("alert", day, SECONDS_PER_DAY / 100)

        self.assertDays(self.estimate(config), 14 + 16 * 6 / 7 / 100)

    def test_motion_retention_counts_only_video_with_motion(self) -> None:
        config = self.config(
            continuous=days(3), motion=days(13), alerts=events(0), detections=events(0)
        )
        self.record(4, motion_every=4)
        self.assertDays(self.estimate(config), 3 + 10 / 4)

    def test_motion_only_recording(self) -> None:
        config = self.config(motion=days(10), alerts=events(0), detections=events(0))
        self.record(5, motion_every=5, only_motion=True)
        self.assertDays(self.estimate(config), 10 / 5)

    def test_events_only_recording_counts_shared_video_once(self) -> None:
        config = self.config(alerts=events(20), detections=events(10))
        self.record(8, motion_every=10, only_motion=True)

        for day in range(1, 7):
            # an alert and a detection over the same tenth of the stored video
            self.review("alert", day, SECONDS_PER_DAY / 100)
            self.review("detection", day, SECONDS_PER_DAY / 100)

        self.assertDays(self.estimate(config), 20 * 6 / 7 / 100)

    def test_events_never_count_more_than_what_was_stored(self) -> None:
        config = self.config(alerts=events(10), detections=events(10))
        self.record(8, motion_every=10, only_motion=True)
        self.review("alert", 6.9, 6.9 * SECONDS_PER_DAY)
        self.assertDays(self.estimate(config), 10 / 10)

    def test_streams_are_measured_apart(self) -> None:
        config = self.config(
            continuous=days(2),
            alerts=events(0),
            detections=events(0),
            sub={
                "enabled": True,
                "continuous": days(20),
                "alerts": days(0),
                "detections": days(0),
            },
        )
        self.record(3)
        self.assertDays(self.estimate(config), 2)
        self.assertIsNone(self.estimate(config, stream_type=STREAM_TYPE_SUB))

        self.record(8, stream_type=STREAM_TYPE_SUB)
        self.assertDays(self.estimate(config, stream_type=STREAM_TYPE_SUB), 20)

    def test_too_little_data_says_nothing(self) -> None:
        continuous = self.config(continuous=days(14))
        motion = self.config(motion=days(14))
        self.assertIsNone(self.estimate(continuous))

        self.record(0.5)
        self.assertIsNone(self.estimate(continuous))
        # unless the cleanup already deleted video too early
        self.assertDays(self.estimate(continuous, proven_short=True), 14)

        Recordings.delete().execute()
        self.record(2)
        self.assertDays(self.estimate(continuous), 14)
        self.assertIsNone(self.estimate(motion))

    def test_one_busy_day_does_not_stand_for_all_days(self) -> None:
        config = self.config(continuous=days(2), motion=days(30))
        self.record(1.5)
        self.assertDays(self.estimate(config), 2)

    def test_merged_seconds(self) -> None:
        self.assertEqual(
            _merged_seconds([(5, 20), (0, 10), (12, 15), (30, 50)], 2, 40), 28
        )


class TestRetentionNotice(RetentionTestCase):
    def setUp(self) -> None:
        super().setUp()

        for target in (
            "frigate.storage.CameraConfigUpdateSubscriber",
            "frigate.storage.notices.raise_notice",
            "frigate.storage.notices.resolve_notice",
        ):
            setattr(self, target.rsplit(".", 1)[1], patch(target).start())

        self.addCleanup(patch.stopall)
        self.storage = StorageMaintainer(
            self.config(continuous=days(14), alerts=events(30), detections=events(30)),
            MagicMock(),
        )

    def update(self, free_days: float) -> str:
        """What a check with this much free space does to the notice."""
        self.raise_notice.reset_mock()
        self.resolve_notice.reset_mock()
        self.storage._update_retention_notice(free_days * DAY_MB)

        if self.raise_notice.called:
            return "raised"

        return "resolved" if self.resolve_notice.called else "kept"

    def test_the_archive_on_the_disk_counts_as_room(self) -> None:
        self.record(8)
        self.assertEqual(self.update(6.1), "resolved")
        self.assertEqual(self.update(5), "kept")
        self.assertEqual(self.update(2), "raised")
        self.raise_notice.assert_called_once_with(
            "storage_retention_short",
            params={
                "needed_gb": round(14 * DAY_MB / 1024),
                "available_gb": round(10 * DAY_MB / 1024),
            },
        )

    def test_nothing_is_said_without_data(self) -> None:
        self.assertEqual(self.update(0.1), "resolved")
        self.record(0.5)
        self.storage._retention_measured_at = None
        self.assertEqual(self.update(0.1), "resolved")

    def test_a_disk_that_deletes_too_early_is_reported_soon(self) -> None:
        self.record(0.5)
        self.assertEqual(self.update(0.01), "resolved")

        self.storage.camera_storage_stats = {
            "shop": {"bandwidth_by_stream": {STREAM_TYPE_MAIN: STEP_MB}}
        }
        with patch("frigate.storage.clear_and_unlink"):
            self.storage.reduce_storage_consumption()

        self.assertEqual(self.update(0.01), "raised")

    def test_deleting_expired_video_proves_nothing(self) -> None:
        self.record(15)
        self.storage.camera_storage_stats = {
            "shop": {"bandwidth_by_stream": {STREAM_TYPE_MAIN: STEP_MB}}
        }
        with patch("frigate.storage.clear_and_unlink"):
            self.storage.reduce_storage_consumption()

        self.assertIsNone(self.storage._deleted_early_at)

    def test_the_estimate_is_made_once_an_hour(self) -> None:
        with (
            patch("frigate.storage.time.monotonic") as clock,
            patch.object(
                self.storage, "_estimate_retention_need", return_value=1.0
            ) as estimate,
        ):
            for now in range(1000, 1000 + 2 * RETENTION_ESTIMATE_INTERVAL, 300):
                clock.return_value = now
                self.update(1)

        self.assertEqual(estimate.call_count, 2)


if __name__ == "__main__":
    unittest.main()
