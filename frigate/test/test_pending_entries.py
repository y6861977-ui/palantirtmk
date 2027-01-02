"""Recording goes on while the disk with the database is full."""

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from peewee import OperationalError, SqliteDatabase

from frigate.comms.dispatcher import Dispatcher
from frigate.const import (
    ENTRIES_WAITING,
    INSERT_MANY_RECORDINGS,
    INSERT_PREVIEW,
    UPSERT_REVIEW_SEGMENT,
)
from frigate.db.held_writes import HeldWrites
from frigate.models import Previews, Recordings, ReviewSegment
from frigate.record import pending
from frigate.record.pending import PendingEntries
from frigate.util import media


class PendingTestCase(unittest.TestCase):
    filled = 0

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.db = SqliteDatabase(os.path.join(self.folder, "test.db"))
        models = [Recordings, Previews, ReviewSegment]
        self.db.bind(models)
        self.db.create_tables(models)
        self.addCleanup(self.db.close)
        self.journal = os.path.join(self.folder, "pending.jsonl")
        self.pending = PendingEntries(self.journal)

    def fill_disk(self):
        """Make SQLite answer like on a full disk: it may not grow any more."""
        self.db.execute_sql("PRAGMA max_page_count = 1")
        self.filled += 1
        # use up what is free inside the pages
        with self.assertRaises(OperationalError):
            for i in range(10000):
                name = f"fill{self.filled}-{i}"
                Recordings.insert(self.row(name, create=False)).execute()

    def free_disk(self):
        self.db.execute_sql("PRAGMA max_page_count = 1000000")

    def row(self, name, create=True, size=1.0):
        path = os.path.join(self.folder, f"{name}.mp4")
        if create:
            with open(path, "wb") as f:
                f.write(b"video")
        return {
            "id": name,
            "camera": "front_door",
            "stream_type": "main",
            "path": path,
            "start_time": 1000.0,
            "end_time": 1010.0,
            "duration": 10.0,
            "motion": 0,
            "objects": 0,
            "dBFS": 0,
            "segment_size": size,
            "motion_heatmap": {"4": 200},
            "keyframes": [0, 2000],
        }

    def stored(self):
        return {
            r.id for r in Recordings.select().where(~Recordings.id.startswith("fill"))
        }


class TestPendingEntries(PendingTestCase):
    def test_entries_survive_a_full_disk_and_a_restart(self):
        self.fill_disk()

        self.assertFalse(self.pending.insert("recordings", [self.row("a")]))
        self.assertFalse(self.pending.insert("recordings", [self.row("b")]))
        self.assertFalse(self.pending.store_all())
        self.assertEqual(self.stored(), set())

        self.free_disk()
        restarted = PendingEntries(self.journal)
        self.assertFalse(restarted.is_empty())
        self.assertTrue(restarted.store_all())

        self.assertEqual(self.stored(), {"a", "b"})
        row = Recordings.get_by_id("a")
        self.assertEqual(row.motion_heatmap, {"4": 200})
        self.assertEqual(row.keyframes, [0, 2000])
        self.assertFalse(os.path.exists(self.journal))

    def test_many_entries_are_stored_in_batches(self):
        self.fill_disk()
        self.pending.insert("recordings", [self.row(f"r{i}") for i in range(450)])
        self.free_disk()

        self.assertTrue(self.pending.store())
        self.assertEqual(len(self.stored()), 200)
        self.assertTrue(self.pending.store_all())
        self.assertEqual(len(self.stored()), 450)

    def test_entries_stored_before_a_restart_are_skipped(self):
        rows = [self.row("a"), self.row("b")]
        with open(self.journal, "w") as f:
            for row in rows:
                f.write(json.dumps({"table": "recordings", "row": row}) + "\n")
        Recordings.insert(rows[0]).execute()

        self.assertTrue(self.pending.store_all())
        self.assertEqual(self.stored(), {"a", "b"})

    def test_deleted_files_get_no_entry(self):
        self.fill_disk()
        self.pending.insert("recordings", [self.row("a"), self.row("b")])
        os.unlink(os.path.join(self.folder, "a.mp4"))
        self.free_disk()

        self.assertTrue(self.pending.store_all())
        self.assertEqual(self.stored(), {"b"})

    def test_half_a_line_after_a_power_cut_costs_only_itself(self):
        with open(self.journal, "w") as f:
            f.write('{"table": "recordings", "row": {"id": "x", "pa')
        self.fill_disk()
        self.pending.insert("recordings", [self.row("a")])
        self.free_disk()

        self.assertTrue(self.pending.store_all())
        self.assertEqual(self.stored(), {"a"})

    def test_entries_wait_in_memory_while_the_archive_disk_is_full_too(self):
        self.fill_disk()
        with patch.object(self.pending, "_append", side_effect=OSError(28, "full")):
            self.pending.insert("recordings", [self.row("a")])
        self.assertFalse(os.path.exists(self.journal))
        self.assertEqual(len(self.pending.paths()), 1)

        # there is room on the archive disk again
        self.assertFalse(self.pending.store())
        self.assertTrue(os.path.exists(self.journal))

        self.free_disk()
        self.assertTrue(self.pending.store_all())
        self.assertEqual(self.stored(), {"a"})

    def test_oldest_recordings_make_room_on_the_archive_disk(self):
        self.fill_disk()
        self.pending.insert(
            "recordings", [self.row(n, size=10.0) for n in ("a", "b", "c")]
        )

        deleted = []
        self.assertEqual(self.pending.delete_oldest(15, deleted), 20.0)
        self.assertEqual([row["id"] for row in deleted], ["a", "b"])
        self.assertEqual(self.pending.paths(), {os.path.join(self.folder, "c.mp4")})
        self.assertFalse(os.path.exists(os.path.join(self.folder, "a.mp4")))

        self.free_disk()
        self.assertTrue(self.pending.store_all())
        self.assertEqual(self.stored(), {"c"})

    def test_finished_part_of_a_long_file_is_removed(self):
        self.fill_disk()
        self.pending.insert("recordings", [self.row(f"r{i}") for i in range(300)])
        self.free_disk()
        size = os.path.getsize(self.journal)

        with patch.object(pending, "COMPACT_BYTES", 1):
            self.pending.store()

        self.assertLess(os.path.getsize(self.journal), size / 2)
        self.assertTrue(self.pending.store_all())
        self.assertEqual(len(self.stored()), 300)

    def test_an_exchanged_archive_disk_is_read_from_the_start(self):
        self.fill_disk()
        self.pending.insert("recordings", [self.row(f"r{i}") for i in range(250)])
        self.free_disk()
        self.pending.store()
        os.unlink(self.journal)
        self.assertTrue(self.pending.is_empty())

        self.fill_disk()
        self.pending.insert("recordings", [self.row("a")])
        self.free_disk()
        self.assertTrue(self.pending.store_all())
        self.assertIn("a", self.stored())

    def test_sync_does_not_delete_files_that_wait(self):
        waiting = self.row("waiting")["path"]
        self.row("orphan")
        for i in range(3):
            Recordings.insert(self.row(f"known{i}")).execute()

        with (
            patch.object(media, "RECORD_DIR", self.folder),
            patch.object(media, "PENDING_FILE", self.journal),
            patch.object(media, "pending_paths", lambda: {waiting}),
        ):
            result = media.sync_recordings(dry_run=True)

        self.assertNotIn(waiting, result.orphan_paths)
        self.assertIn(os.path.join(self.folder, "orphan.mp4"), result.orphan_paths)


class TestDispatcher(PendingTestCase):
    def setUp(self):
        super().setUp()
        journal = patch("frigate.comms.dispatcher.pending_entries", self.pending)
        journal.start()
        self.addCleanup(journal.stop)

        with (
            patch("frigate.comms.dispatcher.CameraActivityManager"),
            patch("frigate.comms.dispatcher.AudioActivityManager"),
        ):
            self.dispatcher = Dispatcher(MagicMock(), MagicMock(), MagicMock(), {}, [])

    def send(self, topic, payload):
        return self.dispatcher._receive(topic, payload)

    def test_recordings_previews_and_reviews_are_stored_later(self):
        self.fill_disk()
        review = {
            "id": "review",
            "camera": "front_door",
            "start_time": 1000.0,
            "end_time": None,
            "severity": "alert",
            "thumb_path": "x" * 5000,
            "data": {},
        }
        preview = {
            "id": "preview",
            "camera": "front_door",
            "path": self.row("preview")["path"],
            "start_time": 1000.0,
            "end_time": 1010.0,
            "duration": 10.0,
        }

        self.send(UPSERT_REVIEW_SEGMENT, review)
        self.send(UPSERT_REVIEW_SEGMENT, {**review, "end_time": 1010.0})
        self.assertEqual(
            self.send(INSERT_MANY_RECORDINGS, [self.row("a")]), ENTRIES_WAITING
        )
        with patch.object(Previews, "insert_many", side_effect=OperationalError):
            self.send(INSERT_PREVIEW, preview)
        self.assertEqual(self.send(INSERT_MANY_RECORDINGS, []), ENTRIES_WAITING)

        self.free_disk()

        # the maintainer sends its list every few seconds, also an empty one
        self.assertIsNone(self.send(INSERT_MANY_RECORDINGS, []))
        self.assertEqual(self.stored(), {"a"})
        self.assertEqual(Previews.select().count(), 1)
        self.assertEqual(ReviewSegment.get_by_id("review").end_time, 1010.0)


class TestHeldWrites(unittest.TestCase):
    def test_writes_wait_in_order_and_newer_ones_replace_older_ones(self):
        full = True
        done = []

        def write(name):
            def run():
                if full:
                    raise OperationalError("database or disk is full")
                done.append(name)

            return run

        held = HeldWrites("things")
        self.assertFalse(held.run("a", write("a1")))
        self.assertFalse(held.run("b", write("b")))
        self.assertFalse(held.run("a", write("a2")))
        self.assertEqual(len(held), 2)

        full = False
        self.assertTrue(held.retry())
        self.assertEqual(done, ["b", "a2"])

    def test_the_number_of_waiting_writes_is_limited(self):
        held = HeldWrites("things")
        refuse = MagicMock(side_effect=OperationalError("database or disk is full"))

        with patch("frigate.db.held_writes.MAX_HELD_WRITES", 3):
            for i in range(5):
                held.run(i, refuse)

        self.assertEqual(len(held), 3)

    def test_a_write_that_can_never_succeed_does_not_block_the_others(self):
        from peewee import ProgrammingError

        held = HeldWrites("things")
        good = MagicMock()
        self.assertTrue(held.run("bad", MagicMock(side_effect=ProgrammingError)))
        self.assertTrue(held.run("good", good))
        good.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
