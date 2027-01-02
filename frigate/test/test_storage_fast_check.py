"""The storage maintainer reacts to a nearly full disk between regular runs."""

import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from frigate.config import FrigateConfig
from frigate.const import RECORD_DIR, STREAM_TYPE_MAIN
from frigate.storage import (
    EARLY_CLEANUP_LIMIT,
    EARLY_CLEANUP_WINDOW,
    MAINTENANCE_INTERVAL,
    SPACE_CHECK_INTERVAL,
    StorageMaintainer,
)

HOURLY_MB = 1200
NEARLY_FULL_MB = HOURLY_MB / 12
MB = 1024 * 1024


class FakeClock:
    """Stands in for the stop event and time.monotonic."""

    def __init__(self, end: float, on_tick=None) -> None:
        self.now = 0.0
        self.end = end
        self.on_tick = on_tick

    def wait(self, timeout: float) -> bool:
        self.now += timeout

        if self.on_tick:
            self.on_tick(self.now)

        return self.now >= self.end

    def monotonic(self) -> float:
        return self.now


class TestStorageFastCheck(unittest.TestCase):
    def setUp(self) -> None:
        subscriber_patch = patch("frigate.storage.CameraConfigUpdateSubscriber")
        subscriber = subscriber_patch.start()
        subscriber.return_value.check_for_updates.return_value = {}
        self.addCleanup(subscriber_patch.stop)

        self.disk_usage = patch("frigate.storage.shutil.disk_usage").start()
        self.disk_usage.side_effect = lambda path: MagicMock(free=self.free * MB)
        self.addCleanup(patch.stopall)

        self.config = FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect", "record"],
                                }
                            ]
                        },
                        "record": {"enabled": True},
                    }
                },
            }
        )
        self.free: float = 10 * HOURLY_MB
        self.raise_notice = patch("frigate.storage.notices.raise_notice").start()
        self.resolve_notice = patch("frigate.storage.notices.resolve_notice").start()
        # what one cleanup gives back
        self.freed: float = HOURLY_MB
        self.cleanups: list[float] = []

    def _maintainer(self, stop_event) -> StorageMaintainer:
        storage = StorageMaintainer(self.config, stop_event)
        storage.camera_storage_stats = {
            "front_door": {
                "needs_refresh": False,
                "bandwidth": HOURLY_MB,
                "bandwidth_by_stream": {STREAM_TYPE_MAIN: HOURLY_MB},
            }
        }
        storage.calculate_camera_bandwidth = MagicMock()
        storage._update_retention_notice = MagicMock()
        # the disk of the settings is a different matter, see test_storage
        storage._check_settings_disk = MagicMock()
        return storage

    def _run(self, seconds: float, on_tick=None) -> StorageMaintainer:
        clock = FakeClock(seconds, on_tick)
        storage = self._maintainer(clock)

        def cleanup() -> None:
            self.cleanups.append(clock.now)
            self.free += self.freed

        storage.reduce_storage_consumption = MagicMock(side_effect=cleanup)

        recordings = patch("frigate.storage.Recordings.select").start()
        recordings.return_value.scalar.return_value = 100 * 1024
        self.recordings_query = recordings

        with patch("frigate.storage.time.monotonic", clock.monotonic):
            storage.run()

        return storage

    def test_full_disk_is_cleaned_right_after_start(self) -> None:
        self.free = 0
        self._run(60)
        self.assertEqual(self.cleanups, [0])

    def test_disk_that_fills_up_is_cleaned_at_the_next_check(self) -> None:
        def fill(now: float) -> None:
            if now in (50, 100, 150):
                self.free = 0

        self._run(290, fill)
        self.assertEqual(self.cleanups, [50, 100, 150])

    def test_threshold_is_five_minutes_of_recording(self) -> None:
        self.free = NEARLY_FULL_MB
        self._run(60)
        self.assertEqual(self.cleanups, [])

        self.free = NEARLY_FULL_MB - 1
        self._run(60)
        self.assertEqual(self.cleanups, [0])

    def test_regular_cleanup_keeps_its_interval(self) -> None:
        """Below an hour but not nearly full is left to the regular run."""
        self.free = HOURLY_MB / 2
        self.freed = 0
        self._run(3 * MAINTENANCE_INTERVAL + 1)
        self.assertEqual(self.cleanups, [300, 600, 900])

    def test_early_cleanup_is_not_followed_by_a_regular_one(self) -> None:
        """The next hour of video is safe for another 5 minutes."""

        def fill(now: float) -> None:
            if now == 290:
                self.free = 0

        self.freed = HOURLY_MB - 10
        self._run(700, fill)
        self.assertEqual(self.cleanups, [290, 590])

    def test_cleanup_that_does_not_help_waits_and_logs_once(self) -> None:
        self.free = 0
        self.freed = 0

        with self.assertLogs("frigate.storage", "WARNING") as logs:
            self._run(3 * MAINTENANCE_INTERVAL + 1)

        self.assertEqual(self.cleanups, [0, 300, 600, 900])
        self.assertEqual(len(logs.output), 2, logs.output)
        self.assertIn("Less than 5 minutes", logs.output[0])
        self.assertIn("still nearly full", logs.output[1])

    def test_early_cleanup_works_again_once_space_was_available(self) -> None:
        def change(now: float) -> None:
            if now == 50:
                self.free = HOURLY_MB * 2
            elif now == 100:
                self.free = 0

        self.free = 0
        self.freed = 0
        self._run(200, change)
        self.assertEqual(self.cleanups, [0, 100])

    def test_checks_do_not_touch_the_database(self) -> None:
        # no database is bound here, so any query would raise
        storage = self._run(MAINTENANCE_INTERVAL - 1)
        self.assertEqual(storage.calculate_camera_bandwidth.call_count, 1)
        checks = MAINTENANCE_INTERVAL / SPACE_CHECK_INTERVAL
        self.assertEqual(self.disk_usage.call_count, checks)

    def test_only_the_recordings_disk_is_checked(self) -> None:
        self.free = 0
        self._run(60)
        self.assertEqual({c.args for c in self.disk_usage.mock_calls}, {(RECORD_DIR,)})

    def test_missing_recordings_disk_does_not_end_the_checks(self) -> None:
        self.disk_usage.side_effect = FileNotFoundError

        def plug_in(now: float) -> None:
            if now == 50:
                self.free = 0
                self.disk_usage.side_effect = lambda path: MagicMock(free=self.free)

        self._run(100, plug_in)
        self.assertEqual(self.cleanups, [50])

    def _fill_always(self, now: float) -> None:
        self.free = 0

    def test_brake_leaves_only_regular_runs(self) -> None:
        self.free = 0

        with self.assertLogs("frigate.storage", "ERROR") as logs:
            self._run(1000, self._fill_always)

        self.assertEqual(self.cleanups, [0, 10, 20, 30, 330, 630, 930])
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn("Something other than recordings", logs.output[0])
        self.assertIn("only 100.0 GB are recordings", logs.output[0])
        self.recordings_query.assert_called_once()

    def _brake_notices(self) -> list[str]:
        return [
            call.args[0]
            for call in self.raise_notice.call_args_list
            if call.args[0] == "storage_filled_by_others"
        ]

    def test_brake_shows_a_notice_until_the_writer_is_gone(self) -> None:
        self.free = 0
        kind = "storage_filled_by_others"
        resolved: list[float] = []
        clock = [0.0]
        self.resolve_notice.side_effect = lambda k: (
            resolved.append(clock[0]) if k == kind else None
        )

        def fill(now: float) -> None:
            clock[0] = now
            # the owner removes the other files after ten minutes
            self.free = 0 if now < 600 else 10 * HOURLY_MB

        self._run(2 * EARLY_CLEANUP_WINDOW, fill)

        self.assertEqual(self._brake_notices(), [kind])
        # once for a notice of the previous run, once an hour after the last one
        self.assertEqual(resolved, [0, 30 + EARLY_CLEANUP_WINDOW])

    def test_unreadable_disk_deletes_nothing(self) -> None:
        self.disk_usage.side_effect = OSError(5, "Input/output error")
        self._run(1000)
        self.assertEqual(self.cleanups, [])

    def test_brake_is_released_after_an_hour(self) -> None:
        self.free = 0
        last_early = (EARLY_CLEANUP_LIMIT - 1) * SPACE_CHECK_INTERVAL
        release = last_early + EARLY_CLEANUP_WINDOW

        with self.assertLogs("frigate.storage", "ERROR") as logs:
            self._run(release + 100, self._fill_always)

        paused = [t for t in self.cleanups if last_early < t < release]
        gaps = {b - a for a, b in zip(paused, paused[1:])}
        self.assertEqual(gaps, {MAINTENANCE_INTERVAL})
        self.assertEqual(
            [t for t in self.cleanups if t >= release],
            [release + i * SPACE_CHECK_INTERVAL for i in range(EARLY_CLEANUP_LIMIT)],
        )
        # reported once for each time the brake is reached
        self.assertEqual(len(logs.output), 2, logs.output)

    def test_permanent_writer_costs_at_most_fifteen_cleanups_an_hour(self) -> None:
        self.free = 0
        self._run(24 * 3600, self._fill_always)

        for start in self.cleanups:
            in_an_hour = [t for t in self.cleanups if start <= t < start + 3600]
            self.assertLessEqual(len(in_an_hour), 15)

    def test_early_cleanups_spread_over_hours_do_not_reach_the_brake(self) -> None:
        fills = [1000 * i for i in range(1, 11)]

        def fill(now: float) -> None:
            if now in fills:
                self.free = 0

        with self.assertNoLogs("frigate.storage", "ERROR"):
            self._run(11000, fill)

        self.assertEqual(self.cleanups, fills)

    def test_stops_while_the_brake_is_on(self) -> None:
        storage = self._run(100, self._fill_always)
        self.assertTrue(storage.early_cleanups_paused)
        storage.config_subscriber.stop.assert_called_once()

    def test_nothing_is_cleaned_while_no_camera_records(self) -> None:
        self.config.cameras["front_door"].record.enabled = False
        self.free = 0
        self._run(200)
        self.assertEqual(self.cleanups, [])

    def test_stops_without_waiting_for_the_next_check(self) -> None:
        stop_event = threading.Event()
        storage = self._maintainer(stop_event)
        storage.start()
        time.sleep(0.2)
        self.assertTrue(storage.is_alive())

        stop_event.set()
        storage.join(2)
        self.assertFalse(storage.is_alive())
        storage.config_subscriber.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
