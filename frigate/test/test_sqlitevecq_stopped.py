"""Tests for writes that arrive when the queue database has been stopped.

The writer thread is gone then, and sqliteq lets the caller wait for it for
ever. On shutdown that caller can be the thread that serves the other
processes, which the program joins before it ends.
"""

import os
import tempfile
import threading
import unittest
from collections.abc import Callable
from unittest.mock import patch

from peewee import OperationalError

from frigate.comms.inter_process import InterProcessCommunicator, InterProcessRequestor
from frigate.const import UPDATE_REVIEW_DESCRIPTION
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.models import (
    DeletedPeriod,
    Event,
    Previews,
    Recordings,
    Regions,
    ReviewSegment,
    Timeline,
    Trigger,
)
from frigate.util.camera_cleanup import cleanup_camera_db

LIMIT = 10


class TestStoppedDatabase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.db = SqliteVecQueueDatabase(os.path.join(tmp.name, "test.db"))
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.stop)
        self.enterContext(self.db.bind_ctx([Regions]))
        self.db.create_tables([Regions])

    def finish(self, call: Callable[[], object]) -> BaseException | None:
        """Run it in a thread, so a call that never returns is a failure."""
        caught: list[BaseException] = []

        def run() -> None:
            try:
                call()
            except Exception as e:
                caught.append(e)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(LIMIT)
        self.assertFalse(thread.is_alive(), "the call waits for ever")
        return caught[0] if caught else None

    def delete(self) -> None:
        Regions.delete().where(Regions.camera == "door").execute()

    def test_write_after_the_stop_is_refused(self) -> None:
        self.assertIsNone(self.finish(self.delete))
        self.db.stop()
        self.assertIsInstance(self.finish(self.delete), OperationalError)
        # reading needs no writer
        self.assertEqual(Regions.select().count(), 0)

        self.db.start()
        self.assertIsNone(self.finish(self.delete))

    def test_writes_during_the_stop_all_get_an_answer(self) -> None:
        answers: list[str] = []

        def write() -> None:
            while True:
                try:
                    self.delete()
                except OperationalError:
                    answers.append("refused")
                    return

        threads = [threading.Thread(target=write, daemon=True) for _ in range(8)]
        for thread in threads:
            thread.start()
        self.db.stop()
        for thread in threads:
            thread.join(LIMIT)
        self.assertEqual(answers, ["refused"] * len(threads))

    def test_camera_cleanup_ends(self) -> None:
        self.db.stop()
        models = [
            DeletedPeriod,
            Event,
            Previews,
            Recordings,
            Regions,
            ReviewSegment,
            Timeline,
            Trigger,
        ]
        with (
            self.db.bind_ctx(models),
            self.assertLogs("frigate.util.camera_cleanup", "ERROR") as logs,
        ):
            self.assertIsNone(self.finish(lambda: cleanup_camera_db("door")))
        self.assertEqual(len(logs.records), len(models))

    def test_late_message_of_another_process_does_not_block_the_exit(self) -> None:
        """FrigateApp.stop() stops the database first and this thread later."""
        address = f"ipc://{self.folder}/comms"
        with patch("frigate.comms.inter_process.SOCKET_REP_REQ", address):
            communicator = InterProcessCommunicator()
            communicator.subscribe(lambda topic, payload: self.delete())
            communicator.start()
            assert communicator.reader_thread is not None
            requestor = InterProcessRequestor()

        self.db.stop()
        with self.assertLogs("frigate.comms.inter_process", "ERROR"):
            self.assertIsNone(
                self.finish(lambda: requestor.send_data(UPDATE_REVIEW_DESCRIPTION, {}))
            )
        requestor.stop()
        self.assertIsNone(self.finish(communicator.stop))
