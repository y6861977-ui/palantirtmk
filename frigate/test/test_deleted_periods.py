"""Tests for remembering video that was deleted before its retention ended."""

import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from peewee import OperationalError, SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.config import FrigateConfig
from frigate.models import (
    DeletedPeriod,
    Event,
    Previews,
    Recordings,
    RecordingsToDelete,
    Regions,
    ReviewSegment,
    Timeline,
    Trigger,
)
from frigate.record import deleted_periods
from frigate.record.deleted_periods import (
    MAX_PERIODS,
    MERGE_GAP,
    DeletedPeriodRecorder,
    DeletionReason,
    install_recorder,
    is_deleted_early,
    note_deleted,
    note_if_deleted_early,
    note_returned,
)
from frigate.record.pending import PendingEntries
from frigate.storage import EARLY_CLEANUP_WINDOW, StorageMaintainer
from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS
from frigate.util.camera_cleanup import cleanup_camera_db
from frigate.util.media import sync_recordings

DAY = 86400
FULL = DeletionReason.disk_full
ADMIN = DeletionReason.administrator
MISSING = DeletionReason.files_missing


def make_config(record: dict | None = None) -> FrigateConfig:
    return FrigateConfig(
        **{
            "mqtt": {"host": "mqtt"},
            "cameras": {
                name: {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect", "record"],
                            }
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                    "record": {
                        "enabled": True,
                        "continuous": {"days": 7},
                        **(record or {}),
                    },
                }
                for name in ("door", "yard")
            },
        }
    )


class DeletedPeriodTestCase(unittest.TestCase):
    def setUp(self):
        migrate_db = SqliteDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        del logging.getLogger("peewee_migrate").handlers[:]
        Router(migrate_db).run()
        migrate_db.close()
        self.db = SqliteQueueDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        self.db.bind(
            [DeletedPeriod, Event, Recordings, RecordingsToDelete, ReviewSegment]
        )
        self.addCleanup(self._remove_db)

        self.recorder = DeletedPeriodRecorder(make_config())
        install_recorder(self.recorder)
        self.addCleanup(install_recorder, None)

    def _remove_db(self):
        self.db.stop()
        self.db.close()
        for file in TEST_DB_CLEANUPS:
            if os.path.exists(file):
                os.remove(file)

    def rows(self) -> list[tuple]:
        return list(
            DeletedPeriod.select(
                DeletedPeriod.camera,
                DeletedPeriod.stream_type,
                DeletedPeriod.reason,
                DeletedPeriod.start_time,
                DeletedPeriod.end_time,
            )
            .order_by(DeletedPeriod.camera, DeletedPeriod.start_time)
            .tuples()
        )


class TestRecorder(DeletedPeriodTestCase):
    def test_segments_share_one_row(self):
        for i in range(1000):
            note_deleted(FULL, "door", "main", i * 10, i * 10 + 10)
        self.recorder.flush()

        # a later cleanup continues the same period
        note_deleted(FULL, "door", "main", 10000, 10010)
        self.recorder.flush()

        self.assertEqual(self.rows(), [("door", "main", "disk_full", 0, 10010)])

    def test_cameras_streams_and_reasons_stay_apart(self):
        note_deleted(FULL, "door", "main", 0, 10)
        note_deleted(FULL, "door", "sub", 0, 10)
        note_deleted(ADMIN, "door", "main", 10, 20)
        note_deleted(FULL, "yard", "main", 0, 10)
        self.recorder.flush()

        self.assertEqual(len(self.rows()), 4)

    def test_only_a_long_gap_starts_a_new_period(self):
        note_deleted(FULL, "door", "main", 0, 10)
        note_deleted(FULL, "door", "main", 10 + MERGE_GAP, 20 + MERGE_GAP)
        note_deleted(FULL, "door", "main", 21 + 2 * MERGE_GAP, 30 + 2 * MERGE_GAP)
        self.recorder.flush()

        self.assertEqual(
            [row[3:] for row in self.rows()],
            [(0, 20 + MERGE_GAP), (21 + 2 * MERGE_GAP, 30 + 2 * MERGE_GAP)],
        )

    def test_a_note_between_two_rows_joins_them(self):
        far = 1.5 * MERGE_GAP
        note_deleted(FULL, "door", "main", 0, 10)
        note_deleted(FULL, "door", "main", far, far + 10)
        self.recorder.flush()
        self.assertEqual(len(self.rows()), 2)

        note_deleted(FULL, "door", "main", far / 2, far / 2 + 10)
        self.recorder.flush()
        self.assertEqual([row[3:] for row in self.rows()], [(0, far + 10)])

    def test_order_does_not_matter(self):
        for i in (5, 1, 4, 2, 3, 0):
            note_deleted(FULL, "door", "main", i * MERGE_GAP, i * MERGE_GAP + 10)
        self.recorder.flush()

        self.assertEqual([row[3:] for row in self.rows()], [(0, 5 * MERGE_GAP + 10)])

    def test_rows_are_limited_and_the_oldest_go(self):
        step = 2 * MERGE_GAP
        for i in range(MAX_PERIODS + 50):
            note_deleted(FULL, "door", "main", i * step, i * step + 10)
            if i % 100 == 0:
                self.recorder.flush()
        self.recorder.flush()

        rows = self.rows()
        self.assertLessEqual(len(rows), MAX_PERIODS)
        self.assertEqual(rows[-1][3], (MAX_PERIODS + 49) * step)
        self.assertGreater(rows[0][3], 0)

    def test_memory_is_limited_while_the_database_refuses(self):
        for i in range(5 * MAX_PERIODS):
            note_deleted(FULL, "door", "main", i * 9000, i * 9000 + 10)

        pending = self.recorder._pending[("door", "main", "disk_full")]
        self.assertLessEqual(len(pending), MAX_PERIODS)
        self.assertEqual(pending[-1].start, (5 * MAX_PERIODS - 1) * 9000)

    def test_a_refused_write_is_repeated_later(self):
        note_deleted(FULL, "door", "main", 0, 10)
        error = OperationalError("database or disk is full")
        with patch.object(DeletedPeriod, "insert", side_effect=error):
            with self.assertLogs(deleted_periods.logger, "WARNING") as logs:
                self.recorder.flush()
                self.recorder.flush()
        # a full disk must not fill the log as well
        self.assertEqual(len(logs.records), 1)

        note_deleted(FULL, "door", "main", 10, 20)
        self.recorder.flush()
        self.assertEqual([row[3:] for row in self.rows()], [(0, 20)])

    def test_an_interrupted_merge_is_repaired_by_the_next(self):
        far = 1.5 * MERGE_GAP
        note_deleted(FULL, "door", "main", 0, 10)
        note_deleted(FULL, "door", "main", far, far + 10)
        self.recorder.flush()

        note_deleted(FULL, "door", "main", far / 2, far / 2 + 10)
        with patch.object(DeletedPeriod, "delete", side_effect=sqlite3.Error):
            with self.assertLogs(deleted_periods.logger, "WARNING"):
                self.recorder.flush()
        self.assertEqual(self.rows()[0][3:], (0, far + 10))

        self.recorder.flush()
        self.assertEqual([row[3:] for row in self.rows()], [(0, far + 10)])

    def test_noting_never_waits_for_the_database(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(*args):
            entered.set()
            release.wait(10)

        note_deleted(FULL, "door", "main", 0, 10)
        with patch.object(DeletedPeriodRecorder, "_write", side_effect=blocked):
            writer = threading.Thread(target=self.recorder.flush)
            writer.start()
            self.assertTrue(entered.wait(5))

            started = time.monotonic()
            note_deleted(FULL, "door", "main", 10, 20)
            waited = time.monotonic() - started

            release.set()
            writer.join(5)

        self.assertLess(waited, 1)

    def test_noting_never_raises(self):
        with patch.object(self.recorder, "note", side_effect=RuntimeError):
            with self.assertLogs(deleted_periods.logger, "ERROR"):
                note_deleted(FULL, "door", "main", 0, 10)

        install_recorder(None)
        note_deleted(FULL, "door", "main", 0, 10)

    def test_the_thread_writes_and_stop_writes_the_rest(self):
        with patch.object(deleted_periods, "FLUSH_DELAY", 0.01):
            self.recorder.start()
            now = time.time()
            note_deleted(FULL, "door", "main", now - 20, now - 10)

            deadline = time.monotonic() + 10
            while not self.rows() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(self.rows()), 1)

        # the thread waits FLUSH_DELAY again, but stopping cuts that short
        note_deleted(FULL, "yard", "main", now - 20, now - 10)
        self.recorder.stop()
        self.assertFalse(self.recorder.is_alive())
        self.assertEqual(len(self.rows()), 2)

    def test_stop_gives_up_on_a_database_that_hangs(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with (
            patch.object(deleted_periods, "STOP_TIMEOUT", 0.1),
            patch.object(
                DeletedPeriodRecorder, "_write", side_effect=lambda *a: release.wait(10)
            ),
        ):
            self.recorder.start()
            note_deleted(FULL, "door", "main", 0, 10)
            started = time.monotonic()
            self.recorder.stop()
            self.assertLess(time.monotonic() - started, 5)
            release.set()
            self.recorder.join(5)

    def test_old_periods_are_forgotten(self):
        # the default for events is 10 days, longer than continuous
        now = time.time()
        note_deleted(FULL, "door", "main", now - 13 * DAY, now - 12 * DAY)
        note_deleted(ADMIN, "door", "main", now - 40 * DAY, now - DAY)
        note_deleted(FULL, "gone", "main", now - 400 * DAY, now - 399 * DAY)
        self.recorder.flush()
        self.recorder._prune()

        rows = self.rows()
        self.assertEqual([row[2] for row in rows], ["administrator"])
        self.assertAlmostEqual(rows[0][3], now - 10 * DAY, delta=60)
        self.assertEqual(rows[0][4], now - DAY)

    def test_deleting_a_camera_forgets_its_periods(self):
        note_deleted(FULL, "door", "main", 0, 10)
        note_deleted(FULL, "yard", "main", 0, 10)
        self.recorder.flush()

        # every table of the camera, or the rest stays bound to what an earlier
        # test left behind
        with (
            self.db.bind_ctx([Previews, Regions, Timeline, Trigger]),
            self.assertNoLogs("frigate.util.camera_cleanup", "ERROR"),
        ):
            cleanup_camera_db("door")

        self.assertEqual([row[0] for row in self.rows()], ["yard"])


class TestReturned(DeletedPeriodTestCase):
    """A missing file that is there again takes its note with it."""

    def lose(self, *starts: float, reason=MISSING, stream="main") -> None:
        for start in starts:
            note_deleted(reason, "door", stream, start, start + 10)

    def find(self, *starts: float) -> None:
        for start in starts:
            note_returned("door", "main", start, start + 10)
        self.recorder.flush()

    def spans(self) -> list[tuple]:
        return [row[3:] for row in self.rows()]

    def test_everything_is_back(self):
        # recorded by motion, with gaps, found newest first and in parts
        starts = [0, 10, 20, 1000, 1010, 5000, 90000]
        self.lose(*starts)
        self.recorder.flush()
        self.assertEqual(
            self.spans(), [(0, 30), (1000, 1020), (5000, 5010), (90000, 90010)]
        )

        for start in reversed(starts):
            # the name of the file leaves out the fraction of a second
            self.find(start - 0.6)
        self.assertEqual(self.rows(), [])

    def test_a_part_is_back(self):
        self.lose(*range(0, 100, 10))
        self.recorder.flush()

        self.find(90)
        self.assertEqual(self.spans(), [(0, 89)])
        self.find(40, 50)
        self.assertEqual(self.spans(), [(0, 39), (61, 89)])
        self.find(0)
        self.assertEqual(self.spans(), [(11, 39), (61, 89)])
        # one that was never missing
        self.find(300)
        self.assertEqual(self.spans(), [(11, 39), (61, 89)])

    def test_back_before_the_note_was_written(self):
        self.lose(0, 10, 20)
        self.find(0, 10, 20)
        self.assertEqual(self.rows(), [])

    def test_missing_again(self):
        self.lose(0, 10)
        self.find(0, 10)
        self.lose(0, 10)
        self.recorder.flush()
        self.assertEqual(self.spans(), [(0, 20)])

    def test_other_reasons_and_streams_stay(self):
        self.lose(0, reason=FULL)
        self.lose(0, reason=ADMIN)
        self.lose(0, stream="sub")
        self.lose(0)
        self.find(0)
        self.assertEqual(
            {row[1:3] for row in self.rows()},
            {
                ("main", "disk_full"),
                ("main", "administrator"),
                ("sub", "files_missing"),
            },
        )

    def test_repeated_after_the_database_refused(self):
        self.lose(*range(0, 60, 10))
        self.recorder.flush()

        # refused at every step of cutting the period in two
        with self.assertLogs(deleted_periods.logger, "WARNING"):
            for method in ("insert", "update"):
                with patch.object(DeletedPeriod, method, side_effect=sqlite3.Error):
                    self.find(20, 30)
                self.assertIn((0, 60), self.spans())

        self.recorder.flush()
        self.assertEqual(self.spans(), [(0, 19), (41, 60)])

    def test_never_raises(self):
        with patch.object(self.recorder, "note_returned", side_effect=RuntimeError):
            with self.assertLogs(deleted_periods.logger, "ERROR"):
                note_returned("door", "main", 0, 10)

        install_recorder(None)
        note_returned("door", "main", 0, 10)


class TestIsDeletedEarly(unittest.TestCase):
    def check(
        self, record: dict, age: float, motion: int | None = 0, stream="main"
    ) -> bool:
        now = 1_000_000_000.0
        recording = SimpleNamespace(
            stream_type=stream,
            end_time=now - age,
            motion=motion,
            objects=motion,
            dBFS=motion,
        )
        camera = make_config(record).cameras["door"]
        return is_deleted_early(camera, recording, now)

    def test_inside_the_retention(self):
        self.assertTrue(self.check({}, 6.9 * DAY))

    def test_just_expired_and_waiting_for_removal(self):
        self.assertFalse(self.check({}, 7 * DAY + 1800))

    def test_kept_longer_for_an_event(self):
        self.assertTrue(self.check({}, 8 * DAY))

    def test_past_the_longest_limit_nothing_wants_it(self):
        # events are kept for 10 days
        self.assertTrue(self.check({}, 9.9 * DAY))
        self.assertFalse(self.check({}, 10 * DAY + 60))

    def test_motion_has_its_own_limit(self):
        record = {"motion": {"days": 14}}
        self.assertFalse(self.check(record, 7 * DAY + 1800))
        self.assertTrue(self.check(record, 7 * DAY + 1800, motion=5))
        self.assertFalse(self.check(record, 14 * DAY + 1800, motion=5))

    def test_a_recovered_recording_is_kept_as_long_as_an_event(self):
        self.assertTrue(self.check({}, 7 * DAY + 1800, motion=None))
        self.assertFalse(self.check({}, 10 * DAY + 1800, motion=None))

    def test_only_events_are_kept(self):
        record = {"continuous": {"days": 0}}
        # may be a segment without an event that is about to be removed
        self.assertFalse(self.check(record, 1800, motion=5))
        self.assertTrue(self.check(record, DAY, motion=5))

    def test_sub_stream_has_its_own_retention(self):
        record = {"sub": {"continuous": {"days": 30}}}
        self.assertTrue(self.check(record, 29 * DAY, stream="sub"))
        self.assertFalse(self.check(record, 30 * DAY + 1800, stream="sub"))


class TestSources(DeletedPeriodTestCase):
    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

        subscriber = patch("frigate.storage.CameraConfigUpdateSubscriber")
        subscriber.start()
        self.addCleanup(subscriber.stop)

    def insert(self, start: float, camera="door", stream="main", file=True) -> str:
        path = os.path.join(self.dir, f"{camera}-{stream}-{start}.mp4")
        if file:
            with open(path, "w"):
                pass
        Recordings.insert(
            id=f"{camera}-{stream}-{start}"[:30],
            camera=camera,
            stream_type=stream,
            path=path,
            start_time=start,
            end_time=start + 10,
            duration=10,
            motion=0,
            objects=0,
            dBFS=0,
            segment_size=10,
        ).execute()
        return path

    def run_cleanup(self, storage: StorageMaintainer, megabytes: float) -> None:
        with patch.object(
            storage, "expected_hourly_bandwidth", return_value=megabytes - 1
        ):
            storage.reduce_storage_consumption()
        self.recorder.flush()

    def test_a_full_disk(self):
        config = make_config({"sub": {"continuous": {"days": 7}}})
        storage = StorageMaintainer(config, MagicMock())
        now = time.time()
        expired = now - 7 * DAY - 600
        self.insert(expired)
        self.insert(now - 1000)
        self.insert(now - 990)
        self.insert(now - 980, stream="sub")
        self.insert(now - 500)

        self.run_cleanup(storage, 40)

        self.assertEqual(
            self.rows(),
            [
                ("door", "main", "disk_full", now - 1000, now - 980),
                ("door", "sub", "disk_full", now - 980, now - 970),
            ],
        )

    def test_a_disk_filled_by_others(self):
        storage = StorageMaintainer(make_config(), MagicMock())
        storage.early_cleanups_paused = True
        storage.early_cleanups = [time.monotonic()]
        now = time.time()
        self.insert(now - 1000)
        self.run_cleanup(storage, 10)
        self.assertEqual([row[2] for row in self.rows()], ["disk_filled_by_others"])

        # the brake is only released when the disk is nearly full again
        storage.early_cleanups = [time.monotonic() - EARLY_CLEANUP_WINDOW - 1]
        self.insert(now - 900)
        self.run_cleanup(storage, 10)
        self.assertEqual(
            {row[2] for row in self.rows()}, {"disk_full", "disk_filled_by_others"}
        )

    def test_a_full_settings_disk_and_a_full_archive(self):
        """Video that still waits for its entry is remembered like any other."""
        storage = StorageMaintainer(make_config(), MagicMock())
        now = time.time()
        pending = PendingEntries(os.path.join(self.dir, "pending.jsonl"))
        full = OperationalError("database or disk is full")

        for start in (now - 1000, now - 990):
            self.insert(start)
        rows = list(Recordings.select().dicts())
        Recordings.delete().execute()

        with (
            patch("frigate.record.pending._insert", side_effect=full),
            patch("frigate.storage.pending_entries", pending),
            patch.object(DeletedPeriod, "insert", side_effect=full),
        ):
            with self.assertLogs("frigate.record.pending", "ERROR"):
                pending.insert("recordings", rows)
            with self.assertLogs(deleted_periods.logger, "WARNING"):
                self.run_cleanup(storage, 20)

        self.assertFalse(any(os.path.exists(row["path"]) for row in rows))
        self.assertEqual(self.rows(), [])

        # there is room on the settings disk again
        self.recorder.flush()
        self.assertEqual(
            self.rows(), [("door", "main", "disk_full", now - 1000, now - 980)]
        )

    def test_the_cleanup_works_when_nothing_can_be_noted(self):
        storage = StorageMaintainer(make_config(), MagicMock())
        path = self.insert(time.time() - 1000)

        with patch.object(self.recorder, "note", side_effect=RuntimeError):
            with self.assertLogs(deleted_periods.logger, "ERROR"):
                self.run_cleanup(storage, 10)

        self.db.stop()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(Recordings.select().count(), 0)

    def test_media_sync_finds_missing_files(self):
        now = time.time()
        for i in range(3):
            self.insert(now - 100 + i * 10)
        self.insert(now - 70, file=False)
        # the file of a segment whose retention ended long ago is removed by
        # the regular cleanup in any case, so it is not an early deletion
        self.insert(now - 40 * DAY, file=False)
        # expired, and the regular cleanup runs only once an hour
        self.insert(now - 7 * DAY - 1800, file=False)

        cameras = make_config().cameras
        with patch("frigate.util.media.RECORD_DIR", self.dir):
            sync_recordings(dry_run=True, cameras=cameras)
            self.recorder.flush()
            self.assertEqual(self.rows(), [])

            sync_recordings(cameras=cameras)
            self.recorder.flush()

        self.assertEqual(
            self.rows(), [("door", "main", "files_missing", now - 70, now - 60)]
        )


class TestNoteIfDeletedEarly(DeletedPeriodTestCase):
    """Only deletions that retention still wanted reach the list."""

    def noted(self, age: float, record: dict | None = None, **values) -> bool:
        start = time.time() - age
        recording = SimpleNamespace(
            **{
                "camera": "door",
                "stream_type": "main",
                "start_time": start,
                "end_time": start + 10,
                "motion": 0,
                "objects": 0,
                "dBFS": 0,
                **values,
            }
        )
        note_if_deleted_early(ADMIN, make_config(record).cameras, recording)
        self.recorder.flush()
        rows = self.rows()
        DeletedPeriod.delete().execute()
        return bool(rows)

    def review(self, age: float, severity: str = "alert") -> None:
        start = time.time() - age
        ReviewSegment.insert(
            id=f"{severity}{age}",
            camera="door",
            start_time=start,
            end_time=start + 30,
            severity=severity,
            thumb_path="",
            data={},
        ).execute()

    def test_within_the_retention(self):
        self.assertTrue(self.noted(100))
        self.assertTrue(self.noted(6.9 * DAY))

    def test_expired_and_waiting_for_its_removal(self):
        self.assertFalse(self.noted(7 * DAY + 1800))

    def test_past_every_limit(self):
        # also just past the longest one
        self.assertFalse(self.noted(10 * DAY + 1800))
        self.assertFalse(self.noted(40 * DAY))

    def test_motion_and_sub_stream_have_their_own_limits(self):
        motion = {"motion": {"days": 14}}
        self.assertTrue(self.noted(7 * DAY + 1800, motion, motion=5))
        self.assertFalse(self.noted(14 * DAY + 1800, motion, motion=5))

        sub = {"sub": {"continuous": {"days": 20}}}
        self.assertTrue(self.noted(19 * DAY, sub, stream_type="sub"))
        self.assertFalse(self.noted(20 * DAY + 1800, sub, stream_type="sub"))

    def test_an_event_keeps_a_segment_that_would_be_removed(self):
        only_events = {"continuous": {"days": 0}}
        self.review(1810)
        self.assertTrue(self.noted(1800, only_events, motion=5))
        # no event at that time, or not the kind of segment that is kept for it
        self.assertFalse(self.noted(3000, only_events, motion=5))
        self.assertFalse(self.noted(1800, only_events))

        moving = {"alerts": {"retain": {"mode": "active_objects"}}, **only_events}
        self.assertFalse(self.noted(1800, moving, motion=5))
        self.assertTrue(self.noted(1800, moving, objects=1))

    def test_an_expired_event_keeps_nothing(self):
        record = {
            "continuous": {"days": 5},
            "detections": {"retain": {"days": 3}},
        }
        age = 5 * DAY + 1800
        self.review(age, "detection")
        self.assertFalse(self.noted(age, record, motion=5))
        self.review(age, "alert")
        self.assertTrue(self.noted(age, record, motion=5))

    def test_a_camera_that_is_gone(self):
        self.assertFalse(self.noted(100, camera="gone"))

    def test_never_raises(self):
        with patch.object(ReviewSegment, "select", side_effect=sqlite3.Error):
            with self.assertLogs(deleted_periods.logger, "ERROR"):
                self.assertFalse(self.noted(7 * DAY + 1800, motion=5))


class TestMigration(unittest.TestCase):
    def test_only_adds_a_table(self):
        with tempfile.TemporaryDirectory() as folder:
            db = SqliteDatabase(os.path.join(folder, "test.db"))
            del logging.getLogger("peewee_migrate").handlers[:]
            router = Router(db)
            names = router.todo
            before = names[: names.index("043_add_deleted_periods")]
            router.run(before[-1])
            query = "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            old = set(db.execute_sql(query).fetchall())

            router.run("043_add_deleted_periods")
            new = set(db.execute_sql(query).fetchall())
            db.close()

        self.assertEqual({name for name, _ in new - old}, {"deletedperiod"})
        self.assertEqual(old - new, set())


if __name__ == "__main__":
    unittest.main()
