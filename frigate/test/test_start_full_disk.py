"""Starting on a full settings disk takes room from the action log reserve."""

import os
import tempfile
import unittest
from collections import namedtuple
from unittest.mock import MagicMock, patch

from frigate.action_log.reserve import Reserve
from frigate.app import DATABASE_START_BYTES, FrigateApp

Usage = namedtuple("Usage", "total used free")
MB = 2**20


class TestStartOnFullDisk(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = os.path.join(folder.name, "action_log")
        os.mkdir(self.log)
        self.reserve = Reserve(os.path.join(self.log, "reserve.bin"))

        self.app = FrigateApp.__new__(FrigateApp)
        self.app.config_holder = MagicMock()
        self.app.config.database.path = os.path.join(folder.name, "frigate.db")

    def _start(self, free: int) -> int:
        """Make room, with free bytes left besides the reserve."""
        before = self.reserve.current()

        def usage(_path):
            return Usage(0, 0, free + before - self.reserve.current())

        with (
            patch("frigate.app.shutil.disk_usage", usage),
            patch(
                "frigate.app.default_db_path",
                return_value=os.path.join(self.log, "action_log.db"),
            ),
        ):
            self.app._make_room_for_database()

        return self.reserve.current()

    def _fill_reserve(self, size: int) -> None:
        with open(self.reserve.path, "wb") as f:
            f.truncate(size)

    def test_only_what_is_needed_is_taken(self):
        self._fill_reserve(64 * MB)
        self.assertEqual(self._start(0), 64 * MB - DATABASE_START_BYTES)

    def test_nothing_is_taken_while_there_is_room(self):
        self._fill_reserve(64 * MB)
        self.assertEqual(self._start(DATABASE_START_BYTES), 64 * MB)

    def test_an_empty_or_missing_reserve_does_not_stop_the_start(self):
        self.assertEqual(self._start(0), 0)
        self._fill_reserve(4 * MB)
        self.assertEqual(self._start(0), 0)
