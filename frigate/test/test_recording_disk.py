"""A missing disk for recordings is noticed, also right after the start."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from frigate.record.disk import RecordingDisk

SYSTEM = 1
CONFIG = 2
ARCHIVE = 3


class TestRecordingDisk(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.marker = Path(folder.name) / "marker"
        self.recording = Path(folder.name) / "recording.mp4"
        self.paths = [str(self.recording)]
        self.device = ARCHIVE

        def stat(path: str) -> MagicMock:
            devices = {"/": SYSTEM, "/config": CONFIG}
            return MagicMock(st_dev=devices.get(path, self.device))

        fake_os = MagicMock(wraps=os)
        fake_os.stat.side_effect = stat
        recordings = MagicMock()
        query = recordings.select.return_value.order_by.return_value.limit
        query.return_value.tuples.side_effect = lambda: [(p,) for p in self.paths]

        for name, value in (
            ("os", fake_os),
            ("Recordings", recordings),
            ("SEPARATE_DISK_MARKER", str(self.marker)),
        ):
            patcher = patch(f"frigate.record.disk.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_disk_missing_at_the_start(self) -> None:
        self.assertFalse(RecordingDisk().is_missing())
        self.assertTrue(self.marker.exists())

        for self.device in (SYSTEM, CONFIG):
            self.assertTrue(RecordingDisk().is_missing())

    def test_disk_that_goes_and_comes_back(self) -> None:
        disk = RecordingDisk()
        self.assertFalse(disk.is_missing())
        self.device = SYSTEM
        self.assertTrue(disk.is_missing())
        # a disk can come back under another number
        self.device = 9
        self.assertFalse(disk.is_missing())

    def test_one_disk_for_everything_is_never_missing(self) -> None:
        self.device = SYSTEM
        self.assertFalse(RecordingDisk().is_missing())
        self.assertFalse(self.marker.exists())

    def test_archive_moved_to_the_system_disk(self) -> None:
        RecordingDisk().is_missing()
        self.recording.touch()
        self.device = SYSTEM
        self.assertFalse(RecordingDisk().is_missing())
        self.assertFalse(self.marker.exists())

    def test_new_database_proves_nothing(self) -> None:
        RecordingDisk().is_missing()
        self.paths = []
        self.device = SYSTEM
        self.assertFalse(RecordingDisk().is_missing())

    def test_replaced_disk_is_not_missing(self) -> None:
        RecordingDisk().is_missing()
        self.device = 9
        self.assertFalse(RecordingDisk().is_missing())


if __name__ == "__main__":
    unittest.main()
