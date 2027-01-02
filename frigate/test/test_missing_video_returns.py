"""The disk goes away, the media sync notes its video as missing, it comes back."""

import os
from unittest.mock import patch

from frigate.models import DeletedPeriod, Recordings, RecordingsToDelete
from frigate.record.deleted_periods import DeletedPeriodRecorder, install_recorder
from frigate.test.test_recording_recovery import (
    DAY,
    SEGMENT_LENGTH,
    RecoveryTestCase,
    make_config,
)
from frigate.util.media import sync_recordings

MODELS = [DeletedPeriod, RecordingsToDelete]


class TestMissingVideoReturns(RecoveryTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(self.db.bind_ctx(MODELS))
        self.db.create_tables([DeletedPeriod])
        self.enterContext(patch("frigate.util.media.RECORD_DIR", self.record_dir))

        self.config = make_config(("front",))
        self.recorder = DeletedPeriodRecorder(self.config)
        install_recorder(self.recorder)
        self.addCleanup(install_recorder, None)

    def record(self, start: float, count: int) -> list[str]:
        """Add neighboring segments, whose starts have a fraction of a second."""
        paths = []

        for i in range(count):
            begin = start + i * SEGMENT_LENGTH
            paths.append(self.add_file(begin))
            self.add_row(
                begin, start_time=begin + 0.4, end_time=begin + 0.4 + SEGMENT_LENGTH
            )

        return paths

    def lose_disk(self) -> None:
        """Run a forced sync while the disk is away, and put it back."""
        away = f"{self.record_dir}.away"
        os.rename(self.record_dir, away)
        os.mkdir(self.record_dir)
        sync_recordings(force=True, cameras=self.config.cameras)
        os.rmdir(self.record_dir)
        os.rename(away, self.record_dir)
        self.recorder.flush()

    def spans(self) -> list[tuple[float, float]]:
        return list(
            DeletedPeriod.select(DeletedPeriod.start_time, DeletedPeriod.end_time)
            .order_by(DeletedPeriod.start_time)
            .tuples()
        )

    def test_the_whole_disk_is_back(self):
        paths = self.record(self.now - 2 * DAY, 5)
        # recorded by motion, with gaps of some minutes
        for minutes in (5, 12, 50):
            paths += self.record(self.now - 2 * DAY + minutes * 60, 4)
        paths += self.record(self.now - DAY, 3)

        self.lose_disk()
        self.assertEqual(Recordings.select().count(), 0)
        self.assertEqual(len(self.spans()), 5)

        self.recovery().recover()
        self.recorder.flush()

        self.assertEqual(self.listed(), set(paths))
        self.assertEqual(self.spans(), [])

    def test_a_part_stays_lost(self):
        start = self.now - 2 * DAY
        paths = self.record(start, 30)
        self.lose_disk()
        gone = paths[10:20]

        for path in gone:
            os.remove(path)

        self.recovery().recover()
        self.recorder.flush()

        self.assertEqual(self.listed(), set(paths) - set(gone))
        ((first, last),) = self.spans()
        self.assertAlmostEqual(first, start + 10 * SEGMENT_LENGTH, delta=2)
        self.assertAlmostEqual(last, start + 20 * SEGMENT_LENGTH, delta=2)
