"""Tests for per-camera recording failure state and its stats mapping."""

import asyncio
import datetime
import errno
import queue
import threading
import time
import unittest
from collections import defaultdict
from unittest.mock import AsyncMock, MagicMock, patch

from frigate.config import FrigateConfig
from frigate.models import Notice, NoticeStats
from frigate.record.maintainer import RecordingMaintainer, system_disk_reserve
from frigate.stats.util import recording_health
from frigate.types import RecordingErrorReason
from frigate.video.ffmpeg import capture_frames


def _build_maintainer() -> RecordingMaintainer:
    """Build a maintainer without the IPC scaffolding."""
    maintainer = RecordingMaintainer.__new__(RecordingMaintainer)
    maintainer.camera_metrics = {}
    maintainer.recording_disk = MagicMock()
    maintainer.recording_disk.is_missing.return_value = False
    maintainer.recording_errors = {}
    maintainer.failing_since = {}
    maintainer.end_time_cache = {}
    maintainer.object_recordings_info = defaultdict(list)
    maintainer.audio_recordings_info = defaultdict(list)
    return maintainer


def _metrics(code: int = 0, since: float = 0) -> MagicMock:
    metrics = MagicMock()
    metrics.camera_fps.value = 5.0
    metrics.record_error.value = code
    metrics.record_error_since.value = since
    return metrics


class TestClassifyRecordingError(unittest.TestCase):
    def setUp(self):
        self.maintainer = _build_maintainer()

    def test_a_missing_disk_explains_every_failure(self):
        self.maintainer.recording_disk.is_missing.return_value = True

        self.assertEqual(
            self.maintainer._classify_recording_error(
                OSError(errno.ENOSPC, "full"), None
            ),
            RecordingErrorReason.disk_missing,
        )

    def test_errno_mapping(self):
        for err, reason in (
            (errno.ENOSPC, RecordingErrorReason.disk_full),
            (errno.EROFS, RecordingErrorReason.disk_read_only),
            (errno.EIO, RecordingErrorReason.disk_error),
            (errno.ENODEV, RecordingErrorReason.disk_error),
            # the cached segment can be the missing file
            (errno.ENOENT, RecordingErrorReason.other),
        ):
            with self.subTest(err=err):
                self.assertEqual(
                    self.maintainer._classify_recording_error(
                        OSError(err, "msg"), None
                    ),
                    reason,
                )

    def test_stderr_mapping(self):
        self.assertEqual(
            self.maintainer._classify_recording_error(
                None, b"Could not write header: No space left on device"
            ),
            RecordingErrorReason.disk_full,
        )
        self.assertEqual(
            self.maintainer._classify_recording_error(
                None, b"Error opening output files: Read-only file system"
            ),
            RecordingErrorReason.disk_read_only,
        )
        self.assertEqual(
            self.maintainer._classify_recording_error(
                None, b"/tmp/cache/cam@1.mp4: No such file or directory"
            ),
            RecordingErrorReason.other,
        )


class TestRecordingErrorState(unittest.TestCase):
    def setUp(self):
        self.raise_patch = patch("frigate.record.maintainer.raise_notice")
        self.resolve_patch = patch("frigate.record.maintainer.resolve_notice")
        self.raise_notice = self.raise_patch.start()
        self.resolve_notice = self.resolve_patch.start()
        self.addCleanup(self.raise_patch.stop)
        self.addCleanup(self.resolve_patch.stop)

    def test_error_raises_the_notice_once_per_transition(self):
        maintainer = _build_maintainer()
        maintainer.camera_metrics = {"cam": _metrics()}

        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)

        self.raise_notice.assert_called_once_with(
            "recording_failed", scope="cam", params={"reason": "disk_full"}
        )
        self.assertEqual(
            maintainer.camera_metrics["cam"].record_error.value,
            int(RecordingErrorReason.disk_full),
        )
        self.assertGreater(maintainer.camera_metrics["cam"].record_error_since.value, 0)

    def test_a_new_reason_raises_again(self):
        maintainer = _build_maintainer()

        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_read_only)

        self.assertEqual(self.raise_notice.call_count, 2)
        self.assertEqual(
            maintainer.recording_errors["cam"], RecordingErrorReason.disk_read_only
        )

    def test_recovery_resolves_the_notice(self):
        maintainer = _build_maintainer()
        maintainer.camera_metrics = {"cam": _metrics()}

        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        maintainer._clear_recording_error("cam")
        maintainer._clear_recording_error("cam")

        self.resolve_notice.assert_called_once_with("recording_failed", "cam")
        self.assertEqual(maintainer.camera_metrics["cam"].record_error.value, 0)
        self.assertEqual(maintainer.recording_errors["cam"], RecordingErrorReason.none)

    def test_one_broken_segment_is_no_storage_problem(self):
        maintainer = _build_maintainer()

        with patch("frigate.record.maintainer.time.monotonic") as clock:
            clock.return_value = 100
            maintainer._set_recording_error("cam", RecordingErrorReason.other)
            clock.return_value = 110
            maintainer._clear_recording_error("cam")
            clock.return_value = 135
            maintainer._set_recording_error("cam", RecordingErrorReason.other)
            self.raise_notice.assert_not_called()

            # nothing was stored for half a minute since
            clock.return_value = 165
            maintainer._set_recording_error("cam", RecordingErrorReason.other)

        self.raise_notice.assert_called_once_with(
            "recording_failed", scope="cam", params={"reason": "other"}
        )

    def test_a_camera_that_stops_recording_drops_its_error(self):
        for enabled, record_enabled in ((False, True), (True, False)):
            with self.subTest(enabled=enabled, record_enabled=record_enabled):
                self.resolve_notice.reset_mock()
                maintainer = _build_maintainer()
                camera = MagicMock(enabled=True)
                camera.record.enabled = True
                maintainer.config = MagicMock(cameras={"cam": camera})
                maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
                maintainer._clear_errors_of_idle_cameras()
                self.resolve_notice.assert_not_called()

                camera.enabled = enabled
                camera.record.enabled = record_enabled
                maintainer._clear_errors_of_idle_cameras()
                maintainer._clear_errors_of_idle_cameras()
                self.resolve_notice.assert_called_once_with("recording_failed", "cam")

    def test_a_deleted_camera_is_forgotten(self):
        maintainer = _build_maintainer()
        maintainer.config = MagicMock(cameras={})
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        maintainer._clear_errors_of_idle_cameras()
        self.assertEqual(maintainer.recording_errors, {})
        self.assertEqual(maintainer.failing_since, {})


class TestRecordingHealthStats(unittest.TestCase):
    def test_healthy_camera(self):
        self.assertEqual(recording_health(_metrics()), {"status": "recording"})

    def test_error_carries_reason_and_since(self):
        since = 1798572915.33
        health = recording_health(
            _metrics(int(RecordingErrorReason.disk_read_only), since)
        )
        self.assertEqual(
            health,
            {"status": "error", "reason": "disk_read_only", "since": since},
        )

    def test_unknown_code_maps_to_other(self):
        health = recording_health(_metrics(99, 1.0))
        self.assertEqual(health["reason"], "other")

    def test_recording_turned_off_is_reported_as_off(self):
        health = recording_health(_metrics(), record_enabled=False)
        self.assertEqual(health, {"status": "off"})

    def test_a_camera_without_frames_is_not_recording(self):
        metrics = _metrics()
        metrics.camera_fps.value = 0.0
        self.assertEqual(recording_health(metrics), {"status": "offline"})

    def test_the_detect_stream_runs_while_detection_is_switched_off(self):
        # frames keep camera_fps up, so such a camera is not called offline
        config = FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "cameras": {
                    "cam": {
                        "ffmpeg": {
                            "inputs": [
                                {"path": "rtsp://10.0.0.1/main", "roles": ["record"]},
                                {"path": "rtsp://10.0.0.1/sub", "roles": ["detect"]},
                            ]
                        },
                        "detect": {"enabled": False, "height": 720, "width": 1280},
                        "record": {"enabled": True},
                    }
                },
            }
        )
        commands = {
            tuple(cmd["roles"]): cmd["cmd"] for cmd in config.cameras["cam"].ffmpeg_cmds
        }
        self.assertEqual(commands[("detect",)][-1], "pipe:")

        # what the capture thread does with these frames
        metrics = _metrics()
        metrics.camera_fps.value = 0.0
        frame_size = 6
        stop = threading.Event()
        process = MagicMock()
        process.stdout.readinto.return_value = frame_size

        def read(_buffer):
            if process.stdout.readinto.call_count > 50:
                stop.set()
            time.sleep(0.03)
            return frame_size

        process.stdout.readinto.side_effect = read
        capture_frames(
            process,
            config.cameras["cam"],
            4,
            0,
            (3, 2),
            MagicMock(),
            queue.Queue(),
            metrics.camera_fps,
            MagicMock(),
            MagicMock(),
            stop,
        )
        self.assertEqual(recording_health(metrics), {"status": "recording"})

    def test_no_segment_is_stored_without_frames_of_the_detect_stream(self):
        # so offline is right even if the record stream itself still works
        maintainer = _build_maintainer()
        maintainer.config = MagicMock()
        maintainer.config.cameras = {"cam": MagicMock()}
        maintainer.move_segment = AsyncMock()
        now = datetime.datetime.now(datetime.UTC)
        path = "/tmp/cache/cam@x.mp4"
        maintainer.end_time_cache[path] = (now, 10.0, *[None] * 6)
        segment = {"cache_path": path, "start_time": now, "stream_type": "main"}

        stored = asyncio.run(maintainer.validate_and_move_segment("cam", [], segment))
        self.assertIsNone(stored)
        maintainer.move_segment.assert_not_called()


class TestRecordingFailedNoticeLifecycle(unittest.TestCase):
    """The camera notice must track the current reason and not outlive a restart.

    Uses a real registry and database: params refresh and the restart sweep
    go through the same code paths as production.
    """

    def setUp(self):
        import logging
        import os

        from peewee import SqliteDatabase
        from peewee_migrate import Router
        from playhouse.sqliteq import SqliteQueueDatabase

        import frigate.notices as notices_mod
        from frigate.notices.registry import NoticeRegistry
        from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS

        migrate_db = SqliteDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        del logging.getLogger("peewee_migrate").handlers[:]
        Router(migrate_db).run()
        migrate_db.close()
        self.db = SqliteQueueDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        self.db.bind([Notice, NoticeStats])
        self.registry = NoticeRegistry()
        notices_mod.install_registry(self.registry)

        self._mod = notices_mod
        self._db_cleanups = TEST_DB_CLEANUPS
        self._os = os

    def tearDown(self):
        self._mod.install_registry(None)
        if not self.db.is_closed():
            self.db.close()
        try:
            for file in self._db_cleanups:
                self._os.remove(file)
        except OSError:
            pass

    def _active(self):
        return [n for n in self.registry.active() if n["kind"] == "recording_failed"]

    def test_reason_change_updates_notice_params(self):
        maintainer = _build_maintainer()
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_read_only)

        active = self._active()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["scope"], "cam")
        self.assertEqual(active[0]["params"]["reason"], "disk_read_only")

    def test_a_notice_survives_a_restart_until_a_segment_is_stored(self):
        before = _build_maintainer()
        before._set_recording_error("cam", RecordingErrorReason.disk_full)
        self.registry.mute("recording_failed:cam")

        # the fault goes on: the notice keeps its age and stays muted
        restarted = _build_maintainer()
        restarted.camera_metrics = {"cam": _metrics()}
        restarted._set_recording_error("cam", RecordingErrorReason.disk_full)
        self.assertEqual(self._active(), [])
        self.assertIsNotNone(Notice.get_by_id("recording_failed:cam").muted_at)
        self.assertEqual(
            restarted.camera_metrics["cam"].record_error.value,
            int(RecordingErrorReason.disk_full),
        )

        # the fault is gone, then another one begins: still muted
        restarted = _build_maintainer()
        restarted._clear_recording_error("cam")
        self.assertEqual(Notice.get_by_id("recording_failed:cam").count, 0)
        restarted._set_recording_error("cam", RecordingErrorReason.disk_missing)
        self.assertEqual(self._active(), [])

    def test_the_first_stored_segment_drops_the_notice_of_the_last_run(self):
        _build_maintainer()._set_recording_error("cam", RecordingErrorReason.disk_full)
        self.assertEqual(len(self._active()), 1)

        _build_maintainer()._clear_recording_error("cam")
        self.assertIsNone(Notice.get_or_none(Notice.id == "recording_failed:cam"))

    def test_reason_change_only_reraises_notice_when_it_changed(self):
        maintainer = _build_maintainer()
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        maintainer._set_recording_error("cam", RecordingErrorReason.disk_full)
        self.assertEqual(len(self._active()), 1)


class TestSystemDiskReserve(unittest.TestCase):
    """Below the reserve on the fallback disk, video writes must pause."""

    def setUp(self):
        self.maintainer = _build_maintainer()

    def test_reserve_is_max_of_five_gb_and_five_percent(self):
        total = 100 * 2**30
        self.assertEqual(system_disk_reserve(total), 5 * 2**30)
        total = 400 * 2**30
        self.assertEqual(system_disk_reserve(total), 20 * 2**30)

    def test_pause_decision_uses_the_fallback_filesystem(self):
        maintainer = _build_maintainer()
        usage = MagicMock()
        usage.total = 100 * 2**30
        usage.free = 4 * 2**30  # below the 5 GB reserve
        with patch("frigate.record.maintainer.shutil.disk_usage", return_value=usage):
            self.assertTrue(maintainer._system_disk_below_reserve())
        usage.free = 6 * 2**30
        with patch("frigate.record.maintainer.shutil.disk_usage", return_value=usage):
            self.assertFalse(maintainer._system_disk_below_reserve())


class TestMoveSegmentFailures(unittest.TestCase):
    """Failures before the move must surface as the per-camera state."""

    def setUp(self):
        import tempfile

        self.maintainer = _build_maintainer()
        self.maintainer.stop_event = None
        self.dir = tempfile.mkdtemp()

    def test_failing_folder_creation_reports_the_camera(self):
        import asyncio
        import errno
        import os

        import frigate.record.maintainer as maint_mod

        cache = os.path.join(self.dir, "seg.ts")
        open(cache, "wb").write(b"x")

        async def run():
            with (
                patch.object(maint_mod, "RECORD_DIR", self.dir),
                patch.object(
                    maint_mod.os, "makedirs", side_effect=OSError(errno.ENOSPC, "full")
                ),
            ):
                return await self.maintainer.move_segment(
                    camera="cam",
                    stream_type="main",
                    start_time=__import__("datetime").datetime(2026, 12, 30),
                    end_time=__import__("datetime").datetime(2026, 12, 30),
                    duration=1,
                    cache_path=cache,
                    segment_info=MagicMock(),
                )

        result = asyncio.run(run())
        self.assertIsNone(result)
        self.assertEqual(
            self.maintainer.recording_errors.get("cam"), RecordingErrorReason.disk_full
        )
        # kept for another try, the cleanup may make room in time
        self.assertTrue(os.path.exists(cache))

    def test_cleanup_skips_an_undeletable_oldest_file(self):
        """One undeletable file must not stop the cleanup (PR 36 behavior)."""
        import logging
        import os

        from peewee import SqliteDatabase
        from peewee_migrate import Router
        from playhouse.sqliteq import SqliteQueueDatabase

        from frigate.config import FrigateConfig
        from frigate.models import Event, Recordings
        from frigate.storage import StorageMaintainer
        from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS

        migrate_db = SqliteDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        del logging.getLogger("peewee_migrate").handlers[:]
        Router(migrate_db).run()
        migrate_db.close()
        db = SqliteQueueDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        db.bind([Event, Recordings])
        subscriber = patch("frigate.storage.CameraConfigUpdateSubscriber")
        subscriber.start()
        try:
            config = FrigateConfig(
                **{
                    "mqtt": {"host": "mqtt"},
                    "cameras": {
                        "front_door": {
                            "ffmpeg": {
                                "inputs": [
                                    {
                                        "path": "rtsp://10.0.0.1:554/video",
                                        "roles": ["record"],
                                    }
                                ]
                            },
                            "detect": {"height": 1080, "width": 1920, "fps": 5},
                            "record": {"enabled": True, "continuous": {"days": 7}},
                        }
                    },
                }
            )
            storage = StorageMaintainer(config, MagicMock())
            storage.camera_storage_stats = {
                "front_door": {
                    "bandwidth_by_stream": {"main": 1.0},
                    "needs_refresh": False,
                }
            }
            oldest = os.path.join(self.dir, "oldest")
            open(oldest, "wb").write(b"x")
            Recordings.create(
                id="oldest",
                camera="front_door",
                path=oldest,
                start_time=1,
                end_time=2,
                duration=1,
                segment_size=1,
                motion=0,
                objects=0,
                dBFS=0,
                audio_duration=0,
            )
            newer = os.path.join(self.dir, "newer")
            open(newer, "wb").write(b"x")
            Recordings.create(
                id="newer",
                camera="front_door",
                path=newer,
                start_time=2,
                end_time=3,
                duration=1,
                segment_size=2,
                motion=0,
                objects=0,
                dBFS=0,
                audio_duration=0,
            )

            from frigate.storage import clear_and_unlink as real_clear

            def unlink_only_oldest(path, missing_ok=False):
                if str(path).endswith("oldest"):
                    raise OSError(30, "read-only")
                real_clear(path, missing_ok=missing_ok)

            with patch(
                "frigate.storage.clear_and_unlink", side_effect=unlink_only_oldest
            ):
                storage.reduce_storage_consumption()

            # the cleanup skipped the oldest and deleted the next file anyway
            self.assertTrue(os.path.exists(oldest))
            self.assertFalse(os.path.exists(newer))
        finally:
            subscriber.stop()
            db.close()
            import os as _os

            try:
                for file in TEST_DB_CLEANUPS:
                    _os.remove(file)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
