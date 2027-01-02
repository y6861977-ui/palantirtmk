"""Recordings must survive when detection sends no data about the frames."""

import asyncio
import datetime
import errno
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from peewee import SqliteDatabase

from frigate.config import RetainModeEnum
from frigate.const import INSERT_MANY_RECORDINGS, MAX_SEGMENTS_IN_CACHE
from frigate.models import Recordings, ReviewSegment
from frigate.record.cleanup import RecordingCleanup, _unknown_expire_date
from frigate.record.maintainer import SegmentInfo
from frigate.test.test_record_sub_maintainer import _build_chaining_maintainer

MODULE = "frigate.record.maintainer"
LENGTH = 10  # seconds of a segment
T0 = 1_780_000_000
MOTION = [(0, 0, 200, 200)]

# (continuous, motion) days: everything, only motion, only alerts and detections
CONTINUOUS, ONLY_MOTION, ONLY_EVENTS = (1, 0), (0, 1), (0, 0)


class TestRecordingWithoutDetection(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = os.path.join(folder.name, "cache")
        self.records = os.path.join(folder.name, "recordings")
        os.makedirs(self.cache)
        os.makedirs(self.records)
        self.disk_works = True
        self.peak = 0

        probe = {"has_valid_video": True, "duration": float(LENGTH)}
        for name, value in {
            "CACHE_DIR": self.cache,
            "RECORD_DIR": self.records,
            "chown_to_runtime": MagicMock(),
            "psutil.process_iter": MagicMock(return_value=[]),
            "raise_notice": MagicMock(),
            "resolve_notice": MagicMock(),
            "get_video_properties": AsyncMock(return_value=probe),
            "get_playback_index": AsyncMock(return_value=([0], None)),
            "asyncio.create_subprocess_exec": self._remux,
        }.items():
            each = patch(f"{MODULE}.{name}", value)
            each.start()
            self.addCleanup(each.stop)

        db = SqliteDatabase(":memory:")
        models = [Recordings, ReviewSegment]
        binding = db.bind_ctx(models)
        binding.__enter__()
        self.addCleanup(binding.__exit__, None, None, None)
        db.create_tables(models)

    async def _remux(self, *args, **_):
        if not self.disk_works:
            raise OSError(errno.ENOSPC, "No space left on device")

        Path(args[-1]).write_bytes(b"video")
        process = MagicMock(returncode=0)
        process.wait = AsyncMock()
        return process

    def build(self, days: tuple[int, int], sub: bool = False):
        maintainer = _build_chaining_maintainer(T0)
        del maintainer.move_segment, maintainer.drop_segment
        maintainer.object_recordings_info.clear()
        maintainer.unexpected_cache_files_logged = False
        maintainer.audio_dropout_seconds = {}
        maintainer.last_segment_end[("test_cam", "sub")] = 0.0
        maintainer.requestor = MagicMock()

        record = maintainer.config.cameras["test_cam"].record
        record.event_pre_capture = 5
        record.event_post_capture = 5
        record.get_review_pre_capture.return_value = 5
        record.get_review_post_capture.return_value = 5
        record.sub.enabled = sub
        for stream in (record, record.sub):
            stream.continuous.days, stream.motion.days = days
        record.alerts.retain.mode = RetainModeEnum.motion
        record.detections.retain.mode = RetainModeEnum.motion
        self.maintainer = maintainer
        return maintainer

    def add_segment(self, index: int, tag: str = "") -> None:
        start = T0 + index * LENGTH
        name = datetime.datetime.fromtimestamp(start, tz=datetime.UTC)
        path = Path(self.cache, f"test_cam@{tag}{name.strftime('%Y%m%d%H%M%S%z')}.mp4")
        path.write_bytes(b"video")
        os.utime(path, (start + LENGTH, start + LENGTH))

    def watch(self, begin: float, end: float, motion=()) -> None:
        """Detection sends a frame every second from begin to end."""
        self.maintainer.object_recordings_info["test_cam"].extend(
            (T0 + second, [], list(motion), []) for second in range(begin, end + 1)
        )

    def sweep(self, time_limit: float | None = None) -> None:
        self.peak = max(self.peak, len(os.listdir(self.cache)))
        asyncio.run(self.maintainer.move_files(time_limit=time_limit))

    def rows(self) -> list[dict]:
        return [
            row
            for call in self.maintainer.requestor.send_data.call_args_list
            if call.args[0] == INSERT_MANY_RECORDINGS
            for row in call.args[1]
        ]

    def offsets(self) -> list[float]:
        return [row["start_time"] - T0 for row in self.rows()]

    def files(self) -> list[str]:
        return [f for _, _, names in os.walk(self.records) for f in names]

    def test_every_segment_is_stored_once_while_detection_fails(self):
        for days in (CONTINUOUS, ONLY_MOTION, ONLY_EVENTS):
            with self.subTest(days=days):
                self.setUp()
                self.build(days)

                for index in range(20):
                    self.add_segment(index)
                    self.sweep()

                stored = 20 - MAX_SEGMENTS_IN_CACHE
                self.assertEqual(self.offsets(), [i * LENGTH for i in range(stored)])
                self.assertEqual(len(self.files()), stored)
                self.assertEqual(len({row["path"] for row in self.rows()}), stored)
                self.assertEqual(self.peak, MAX_SEGMENTS_IN_CACHE + 1)

                for row in self.rows():
                    for column in ("motion", "objects", "regions", "dBFS"):
                        self.assertIsNone(row[column])

    def test_both_streams_are_stored(self):
        self.build(CONTINUOUS, sub=True)

        for index in range(10):
            self.add_segment(index)
            self.add_segment(index, "sub@")
            self.sweep()

        streams = [row["stream_type"] for row in self.rows()]
        self.assertEqual(streams.count("main"), 10 - MAX_SEGMENTS_IN_CACHE)
        self.assertEqual(streams.count("sub"), 10 - MAX_SEGMENTS_IN_CACHE)

    def test_late_detections_are_waited_for(self):
        self.build(CONTINUOUS)

        for index in range(MAX_SEGMENTS_IN_CACHE):
            self.add_segment(index)
            self.sweep()

        self.assertEqual(self.rows(), [])
        self.watch(0, MAX_SEGMENTS_IN_CACHE * LENGTH + 1, MOTION)
        self.sweep()

        self.assertEqual(len(self.rows()), MAX_SEGMENTS_IN_CACHE)
        self.assertTrue(all(row["motion"] > 0 for row in self.rows()))

    def test_failure_that_ends_by_itself(self):
        """Segments of a short failure do not pass for segments without motion."""
        self.build(ONLY_MOTION)
        self.watch(0, 12)
        self.watch(41, 70)

        for index in range(6):
            self.add_segment(index)

        self.sweep()

        # the first and the last two were watched and showed nothing
        self.assertEqual(self.offsets(), [10, 20, 30])
        self.assertEqual({row["motion"] for row in self.rows()}, {None})

    def test_failure_in_the_middle_of_a_segment(self):
        self.build(ONLY_MOTION)
        self.watch(0, 15, MOTION)

        for index in range(9):
            self.add_segment(index)
            self.sweep()

        self.assertEqual(self.offsets(), [0, 10, 20])
        self.assertEqual([row["motion"] for row in self.rows()], [11, None, None])

    def test_watched_segments_are_kept_as_before(self):
        for days, motion, stored in (
            (CONTINUOUS, (), 5),
            (ONLY_MOTION, MOTION, 5),
            (ONLY_MOTION, (), 0),
            (ONLY_EVENTS, MOTION, 0),
        ):
            with self.subTest(days=days, motion=motion):
                self.setUp()
                self.build(days)

                for index in range(5):
                    self.add_segment(index)
                    self.watch(index * LENGTH, index * LENGTH + LENGTH - 1, motion)
                    self.sweep()

                self.watch(50, 60)
                self.sweep()
                self.assertEqual(len(self.rows()), stored)
                self.assertEqual(os.listdir(self.cache), [])
                self.assertNotIn(None, [row["motion"] for row in self.rows()])

    def test_quiet_segment_does_not_stay_in_the_cache(self):
        """It was waiting for an alert that can not come any more."""
        self.build(ONLY_MOTION)
        self.maintainer.config.cameras["test_cam"].record.event_pre_capture = 60
        self.watch(0, 11)

        for index in range(9):
            self.add_segment(index)
            self.sweep()

        self.assertEqual(self.offsets(), [10, 20])
        self.assertEqual(len(os.listdir(self.cache)), MAX_SEGMENTS_IN_CACHE)

    def test_segments_shorter_than_the_pause_between_frames(self):
        maintainer = self.build(ONLY_MOTION)
        maintainer.object_recordings_info["test_cam"] = [
            (T0 - 0.5, [], [], []),
            (T0 + 0.5, [], [], []),
        ]

        stats = maintainer.segment_stats(
            "test_cam",
            datetime.datetime.fromtimestamp(T0, tz=datetime.UTC),
            datetime.datetime.fromtimestamp(T0 + 0.4, tz=datetime.UTC),
        )
        self.assertEqual(stats.motion_count, 0)

    def test_sound_is_remembered(self):
        maintainer = self.build(CONTINUOUS)
        maintainer.audio_recordings_info["test_cam"] = [(T0 + 5, -30, [])]

        for index in range(MAX_SEGMENTS_IN_CACHE + 1):
            self.add_segment(index)

        self.sweep()
        (row,) = self.rows()
        self.assertEqual((row["motion"], row["dBFS"]), (None, -30))

    def test_full_disk_does_not_fill_the_cache(self):
        self.build(CONTINUOUS)

        with patch(f"{MODULE}.os.makedirs", side_effect=OSError(errno.ENOSPC, "full")):
            for index in range(30):
                self.add_segment(index)
                self.sweep()

        limit = 2 * MAX_SEGMENTS_IN_CACHE
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.peak, limit + 1)
        self.assertEqual(len(os.listdir(self.cache)), limit)
        self.assertEqual(len(self.maintainer.end_time_cache), limit)

        # what the cache still had is stored when there is space again
        self.sweep()
        self.assertEqual(
            self.offsets(),
            [i * LENGTH for i in range(18, 18 + MAX_SEGMENTS_IN_CACHE)],
        )

    def test_missing_archive_disk_still_protects_the_system_disk(self):
        maintainer = self.build(CONTINUOUS)
        maintainer.recording_disk.is_missing.return_value = True

        with patch(f"{MODULE}.system_disk_reserve", return_value=2**80):
            for index in range(10):
                self.add_segment(index)
                self.sweep()

        self.assertEqual(self.rows(), [])
        self.assertEqual(self.files(), [])
        self.assertEqual(len(os.listdir(self.cache)), MAX_SEGMENTS_IN_CACHE)

    def test_disabled_recording_stores_nothing(self):
        maintainer = self.build(CONTINUOUS)
        maintainer.config.cameras["test_cam"].record.enabled = False

        for index in range(10):
            self.add_segment(index)
            self.sweep()

        self.assertEqual(self.rows(), [])
        self.assertEqual(os.listdir(self.cache), [])

    def test_stop_while_detection_fails(self):
        for days in (CONTINUOUS, ONLY_MOTION, ONLY_EVENTS):
            with self.subTest(days=days):
                self.setUp()
                self.build(days)

                for index in range(3):
                    self.add_segment(index)

                self.sweep(time_limit=5)
                self.assertEqual(self.offsets(), [0, 10, 20])
                self.assertEqual({row["motion"] for row in self.rows()}, {None})

    def test_cleanup_keeps_what_was_stored(self):
        """A stored row stays as long as any recording, then it goes."""
        self.build(ONLY_EVENTS)

        for index in range(8):
            self.add_segment(index)
            self.sweep()

        Recordings.insert_many(self.rows()).execute()
        config = MagicMock()
        config.name = "test_cam"
        cleanup = RecordingCleanup(MagicMock(), MagicMock())

        for age, left in ((9, 2), (11, 0)):
            now = datetime.datetime.fromtimestamp(T0) + datetime.timedelta(days=age)
            cleanup.expire_existing_camera_recordings(
                "main",
                now.timestamp(),
                now.timestamp(),
                _unknown_expire_date(now, now.timestamp(), 10, 10),
                RetainModeEnum.motion,
                RetainModeEnum.motion,
                config,
                [],
            )
            self.assertEqual(Recordings.select().count(), left)
            self.assertEqual(len(self.files()), left)


class TestUnknownSegmentInfo(unittest.TestCase):
    def test_no_mode_discards_it(self):
        info = SegmentInfo(None, None, None, None)
        for mode in RetainModeEnum:
            self.assertFalse(info.should_discard_segment(mode))


if __name__ == "__main__":
    unittest.main()
