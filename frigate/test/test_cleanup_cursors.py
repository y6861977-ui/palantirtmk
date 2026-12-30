"""Cleanup loops must not leave a query open.

An open query pins the database as it was when the query started: later reads
on the same thread miss newer rows, and the WAL can't be reset. Garbage
collection is disabled here because it would hide the leak by chance.
"""

import datetime
import gc
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.config import FrigateConfig
from frigate.const import STREAM_TYPE_MAIN
from frigate.models import Event, Previews, Recordings, ReviewSegment, UserReviewStatus
from frigate.record.cleanup import RecordingCleanup
from frigate.storage import StorageMaintainer

MODELS = [Event, Previews, Recordings, ReviewSegment, UserReviewStatus]
SEGMENTS_PER_HOUR = 360
# sqlite resets the WAL at 1000 pages of 4 KiB, so a healthy one stays near 4 MiB
WAL_LIMIT = 8 * 1024 * 1024


class TestCleanupCursors(unittest.TestCase):
    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.test_dir, True)
        self.db_path = os.path.join(self.test_dir, "test.db")

        self.db = SqliteQueueDatabase(self.db_path, pragmas={"synchronous": "off"})
        self.db.bind(MODELS)
        self.addCleanup(self._close_db)
        self.db.create_tables(MODELS)
        # reads bypass the writer queue, so wait until the tables exist
        self.db.execute_sql("PRAGMA user_version").fetchall()

        # The maintainers are never stopped, so a real subscriber would leak
        subscriber_patch = patch("frigate.storage.CameraConfigUpdateSubscriber")
        subscriber_patch.start()
        self.addCleanup(subscriber_patch.stop)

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
                        "record": {"enabled": True, "continuous": {"days": 1}},
                    }
                },
            }
        )

        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)

    def _close_db(self) -> None:
        self.db.stop()
        self.db.close()

    def _insert_recordings(self, start: int, end: int, base_time: float = 0) -> None:
        """Add 1 MiB segments of 10 seconds with a file behind each of them."""
        rows = []
        for i in range(start, end):
            path = os.path.join(self.test_dir, f"{i}.mp4")
            Path(path).touch()
            rows.append(
                {
                    Recordings.id: f"{i:06}",
                    Recordings.camera: "front_door",
                    Recordings.path: path,
                    Recordings.start_time: base_time + i * 10,
                    Recordings.end_time: base_time + i * 10 + 10,
                    Recordings.duration: 10,
                    Recordings.motion: 0,
                    Recordings.objects: 0,
                    Recordings.dBFS: 0,
                    Recordings.segment_size: 1,
                }
            )

        for i in range(0, len(rows), 50):
            Recordings.insert_many(rows[i : i + 50]).execute()

    def _query_is_open(self) -> bool:
        """Return whether a reader still pins an older state of the database."""
        # a reader only holds the WAL back once there is something newer
        self.db.execute_sql("CREATE TABLE IF NOT EXISTS probe (x)").fetchall()
        self.db.execute_sql("INSERT INTO probe VALUES (1)").fetchall()

        other = SqliteDatabase(self.db_path, timeout=0)
        busy = other.execute_sql("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        other.close()
        return bool(busy)

    def _storage_maintainer(self) -> StorageMaintainer:
        storage = StorageMaintainer(self.config, MagicMock())
        storage.camera_storage_stats = {
            "front_door": {
                "needs_refresh": False,
                "bandwidth": SEGMENTS_PER_HOUR,
                "bandwidth_by_stream": {STREAM_TYPE_MAIN: SEGMENTS_PER_HOUR},
            }
        }
        return storage

    def test_repeated_storage_cleanup_sees_new_recordings(self) -> None:
        storage = self._storage_maintainer()
        self._insert_recordings(0, 500)

        for cycle in range(1, 6):
            storage.reduce_storage_consumption()

            self.assertFalse(storage.retention_unmet, f"cleanup {cycle} fell short")
            # queued deletes run in order, so this waits for them
            self.db.execute_sql("PRAGMA user_version").fetchall()
            oldest = Recordings.select().order_by(Recordings.start_time).first()
            self.assertEqual(oldest.id, f"{cycle * (SEGMENTS_PER_HOUR + 1):06}")

            newest = 500 + (cycle - 1) * 400
            self._insert_recordings(newest, newest + 400)

    def test_storage_cleanup_closes_its_query(self) -> None:
        self._insert_recordings(0, 1000)
        self._storage_maintainer().reduce_storage_consumption()
        self.assertFalse(self._query_is_open())

    def test_storage_cleanup_closes_its_query_when_deleting_fails(self) -> None:
        self._insert_recordings(0, 1000)

        with patch("frigate.storage.clear_and_unlink", side_effect=PermissionError):
            with self.assertLogs("frigate.storage", "ERROR") as logs:
                self._storage_maintainer().reduce_storage_consumption()

        # an error without a text still has to say what it was
        self.assertIn("PermissionError", logs.output[0])
        self.assertFalse(self._query_is_open())

    def test_storage_cleanup_skips_a_file_it_cannot_delete(self) -> None:
        self._insert_recordings(0, 1000)
        storage = self._storage_maintainer()

        def unlink(path: Path, missing_ok: bool = True) -> None:
            if path.name == "0.mp4":
                raise PermissionError(13, "Permission denied", str(path))
            path.unlink(missing_ok=missing_ok)

        with patch("frigate.storage.clear_and_unlink", side_effect=unlink):
            storage.reduce_storage_consumption()

        self.assertFalse(storage.retention_unmet)
        self.db.execute_sql("PRAGMA user_version").fetchall()
        kept = [
            r.id for r in Recordings.select().order_by(Recordings.start_time).limit(2)
        ]
        self.assertEqual(kept, ["000000", f"{SEGMENTS_PER_HOUR + 2:06}"])

    def test_wal_stays_small_after_storage_cleanup(self) -> None:
        self._insert_recordings(0, 1000)
        self._storage_maintainer().reduce_storage_consumption()

        self.db.execute_sql("CREATE TABLE filler (data BLOB)").fetchall()
        for _ in range(400):
            self.db.execute_sql(
                "INSERT INTO filler VALUES (zeroblob(100000))"
            ).fetchall()

        self.assertLess(os.path.getsize(f"{self.db_path}-wal"), WAL_LIMIT)

    def test_retention_cleanup_closes_its_query_when_deleting_fails(self) -> None:
        old = (datetime.datetime.now() - datetime.timedelta(days=30)).timestamp()
        self._insert_recordings(0, 1000, old)
        cleanup = RecordingCleanup(self.config, MagicMock())

        with patch.object(Path, "unlink", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                cleanup.expire_recordings()

        self.assertFalse(self._query_is_open())

    def test_removed_camera_cleanup_closes_its_query_when_deleting_fails(self) -> None:
        old = (datetime.datetime.now() - datetime.timedelta(days=30)).timestamp()
        self._insert_recordings(0, 1000, old)
        Recordings.update(camera="gone").execute()
        cleanup = RecordingCleanup(self.config, MagicMock())

        with patch.object(Path, "unlink", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                cleanup.expire_recordings()

        self.assertFalse(self._query_is_open())

    def test_preview_cleanup_closes_its_query_when_deleting_fails(self) -> None:
        rows = [
            {
                Previews.id: str(i),
                Previews.camera: "front_door",
                Previews.path: os.path.join(self.test_dir, f"preview_{i}.mp4"),
                Previews.start_time: i * 3600,
                Previews.end_time: (i + 1) * 3600,
                Previews.duration: 3600,
            }
            for i in range(1000)
        ]
        for i in range(0, len(rows), 100):
            Previews.insert_many(rows[i : i + 100]).execute()

        cleanup = RecordingCleanup(self.config, MagicMock())
        now = datetime.datetime.now().timestamp()

        with patch.object(Path, "unlink", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                cleanup.expire_camera_previews(
                    self.config.cameras["front_door"], now, now, []
                )

        self.assertFalse(self._query_is_open())


if __name__ == "__main__":
    unittest.main()
