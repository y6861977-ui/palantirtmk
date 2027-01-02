"""Tests for taking recordings without a database row back into the list."""

import datetime
import errno
import json
import os
import shutil
import subprocess as sp
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from frigate.config import FrigateConfig
from frigate.models import Previews, Recordings, ReviewSegment, UserReviewStatus
from frigate.notices.types import NOTICE_KINDS
from frigate.record import recover
from frigate.record.cleanup import RecordingCleanup
from frigate.record.pending import PendingEntries, archive_unsearched
from frigate.record.recover import RecordingRecovery, has_whole_mp4_structure
from frigate.util import media
from frigate.util.media import REMUX_FFMPEG_PATH

MODELS = [Previews, Recordings, ReviewSegment, UserReviewStatus]
HOUR = 60 * 60
DAY = 24 * HOUR
SEGMENT_LENGTH = 2


def make_config(cameras: tuple[str, ...], record: dict | None = None) -> FrigateConfig:
    return FrigateConfig(
        mqtt={"enabled": False},
        cameras={
            name: {
                "ffmpeg": {
                    "inputs": [{"path": "rtsp://10.0.0.1/v", "roles": ["detect"]}]
                },
                "record": record or {"enabled": True},
            }
            for name in cameras
        },
    )


class RecoveryTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.samples.cleanup)
        cls.sample = os.path.join(cls.samples.name, "sample.mp4")
        sp.run(
            [
                REMUX_FFMPEG_PATH,
                *("-loglevel", "error", "-f", "lavfi", "-i"),
                f"testsrc=size=64x48:rate=5:duration={SEGMENT_LENGTH}",
                *("-f", "lavfi", "-i", f"sine=sample_rate=16000:d={SEGMENT_LENGTH}"),
                *("-c:v", "mpeg4", "-c:a", "aac", "-movflags", "+faststart"),
                cls.sample,
            ],
            check=True,
        )
        with open(cls.sample, "rb") as f:
            cls.sound = f.read()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.record_dir = os.path.join(self.tmp, "recordings")
        os.mkdir(self.record_dir)

        # a file, since the recovery may also run in a thread of its own
        self.db = SqliteDatabase(
            os.path.join(self.tmp, "test.db"), pragmas={"journal_mode": "wal"}
        )
        self.enterContext(self.db.bind_ctx(MODELS))
        self.db.create_tables(MODELS)
        self.addCleanup(self.db.close)

        for name in ("raise_notice", "resolve_notice"):
            setattr(self, name, self.enterContext(patch.object(recover, name)))

        self.enterContext(patch.object(recover, "MIN_REST", 0))
        self.enterContext(patch.object(recover, "REST_FACTOR", 0))
        # a busy machine must not change what the tests see
        self.enterContext(patch.object(recover, "PROBE_TIMEOUT", 300))
        self.enterContext(patch.object(recover, "LONG_PROBE_TIMEOUT", 300))
        self.stop_event = threading.Event()
        self.addCleanup(archive_unsearched.clear)
        # whole hours keep a few segments in one folder
        self.now = datetime.datetime.now().timestamp() // HOUR * HOUR

    def recovery(self, *cameras: str) -> RecordingRecovery:
        holder = SimpleNamespace(
            config=SimpleNamespace(
                cameras=make_config(cameras or ("front",)).cameras,
                # the config only accepts the versions of the full image
                ffmpeg=SimpleNamespace(ffprobe_path=recover.FFPROBE_PATH),
                safe_mode=False,
            )
        )
        return RecordingRecovery(holder, self.stop_event, self.record_dir)

    def path_of(self, start: float, folder: str = "front") -> str:
        time = datetime.datetime.fromtimestamp(start, tz=datetime.UTC)
        return (
            f"{self.record_dir}/{time.strftime('%Y-%m-%d/%H')}/{folder}/"
            f"{time.strftime('%M.%S')}.mp4"
        )

    def add_file(
        self,
        start: float,
        folder: str = "front",
        content: bytes | None = None,
        modified: float | None = None,
    ) -> str:
        path = self.path_of(start, folder)
        os.makedirs(os.path.dirname(path), exist_ok=True)

        with open(path, "wb") as f:
            f.write(self.sound if content is None else content)

        modified = start if modified is None else modified
        os.utime(path, (modified, modified))
        return path

    def add_row(self, start: float, camera: str = "front", **changes) -> None:
        row = {
            "id": f"{start}-listed",
            "camera": camera,
            "path": self.path_of(start, camera),
            "start_time": start,
            "end_time": start + SEGMENT_LENGTH,
            "duration": SEGMENT_LENGTH,
            "motion": 0,
            "objects": 0,
            "dBFS": 0,
        }
        Recordings.create(**{**row, **changes})

    def listed(self) -> set[str]:
        return {path for (path,) in Recordings.select(Recordings.path).tuples()}


class TestSoundFiles(RecoveryTestCase):
    def test_lost_database(self):
        main = self.add_file(self.now - 2 * DAY)
        sub = self.add_file(self.now - 2 * DAY, "front@sub")
        other = self.add_file(self.now - 3 * DAY, "back")

        result = self.recovery("front", "back").recover()

        self.assertEqual(self.listed(), {main, sub, other})
        self.assertEqual((result.recovered, result.deleted, result.left), (3, 0, 0))
        self.assertTrue(result.finished)

        row = Recordings.get(Recordings.path == main)
        self.assertEqual((row.camera, row.stream_type), ("front", "main"))
        self.assertEqual(row.start_time, self.now - 2 * DAY)
        self.assertAlmostEqual(row.duration, SEGMENT_LENGTH, delta=0.2)
        self.assertEqual(row.end_time, row.start_time + row.duration)
        self.assertEqual(row.video_codec, "mpeg4")
        self.assertEqual((row.has_audio, row.audio_rate), (True, 16000))
        self.assertEqual(row.keyframes[0], 0)
        self.assertIsNone(row.motion)
        self.assertIsNone(row.objects)

        row = Recordings.get(Recordings.path == sub)
        self.assertEqual((row.camera, row.stream_type), ("front", "sub"))

    def test_old_copy_of_the_database(self):
        self.add_file(self.now - 5 * DAY)
        self.add_row(self.now - 5 * DAY)
        lost = self.add_file(self.now - DAY)

        result = self.recovery().recover()

        self.assertEqual(result.recovered, 1)
        self.assertEqual(self.listed(), {self.path_of(self.now - 5 * DAY), lost})

        # nothing is left for the next run
        self.assertEqual(self.recovery().recover().recovered, 0)
        self.assertEqual(Recordings.select().count(), 2)

    def test_segment_starts_at_the_end_of_the_previous_one(self):
        start = self.now - 2 * DAY
        self.add_file(start)
        self.add_row(start, end_time=start + 2.4)
        self.add_file(start + 2)
        self.add_file(start + 4)

        self.recovery().recover()

        rows = list(Recordings.select().order_by(Recordings.start_time))
        self.assertEqual(rows[1].start_time, start + 2.4)
        self.assertEqual(rows[2].start_time, rows[1].end_time)

    def test_fresh_files_are_not_touched(self):
        now = datetime.datetime.now().timestamp()
        self.add_file(now - 600)
        self.add_file(now - 660, content=b"")
        # an old name on a file that is written right now, or a wrong clock
        self.add_file(self.now - 5 * DAY, modified=now)
        self.add_file(self.now + 5 * DAY, modified=now - 5 * DAY)

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.deleted, result.left), (0, 0, 0))

    def test_newest_first_unless_space_is_low(self):
        old = self.add_file(self.now - 5 * DAY)
        new = self.add_file(self.now - DAY)

        for free, expected in ((50, [new, old]), (1, [old, new])):
            Recordings.delete().execute()
            seen = []
            recovery = self.recovery()
            add_row = recovery._add_row

            def spy(*args, add_row=add_row, seen=seen):
                seen.append(args[2])
                add_row(*args)

            recovery._add_row = spy
            usage = SimpleNamespace(total=100, free=free)

            with patch.object(recover.shutil, "disk_usage", return_value=usage):
                recovery.recover()

            self.assertEqual(seen, expected)

    def test_interrupted_run_is_continued(self):
        for i in range(6):
            self.add_file(self.now - 2 * DAY + i * SEGMENT_LENGTH)

        recovery = self.recovery()
        add_row = recovery._add_row

        def stop_after_two(*args):
            add_row(*args)
            if len(recovery._rows) == 2:
                self.stop_event.set()

        recovery._add_row = stop_after_two
        result = recovery.recover()
        self.assertEqual((result.recovered, result.finished), (2, False))

        self.stop_event.clear()
        self.assertEqual(self.recovery().recover().recovered, 4)
        self.assertEqual(Recordings.select().count(), 6)

    def test_row_added_meanwhile_wins(self):
        start = self.now - 2 * DAY
        path = self.add_file(start)
        recovery = self.recovery()
        store = recovery._store_rows

        def add_first(result):
            if recovery._rows:
                self.add_row(start, motion=7)
            store(result)

        recovery._store_rows = add_first
        recovery.recover()

        self.assertEqual(Recordings.get(Recordings.path == path).motion, 7)
        self.assertEqual(Recordings.select().count(), 1)

    def test_database_error_changes_no_files(self):
        path = self.add_file(self.now - 5 * DAY, content=b"")
        self.db.execute_sql("ALTER TABLE recordings RENAME TO gone")

        with self.assertRaises(Exception):
            self.recovery().recover()

        self.assertTrue(os.path.exists(path))


class TestWaitingEntries(RecoveryTestCase):
    """With a full settings disk, rows wait in a file, see record/pending.py."""

    def setUp(self):
        super().setUp()
        self.journal = os.path.join(self.record_dir, ".pending_entries.jsonl")
        self.pending = PendingEntries(self.journal)
        self.enterContext(patch.object(recover, "pending_paths", self.pending.paths))

    def wait(self, start: float) -> None:
        row = {
            "id": f"{start}-waits",
            "camera": "front",
            "path": self.path_of(start),
            "start_time": start,
            "end_time": start + SEGMENT_LENGTH,
            "duration": SEGMENT_LENGTH,
            "motion": 7,
        }
        with open(self.journal, "a") as f:
            f.write(json.dumps({"table": "recordings", "row": row}) + "\n")

    def test_waiting_files_are_neither_listed_nor_deleted(self):
        sound = self.add_file(self.now - 2 * DAY)
        damaged = self.add_file(self.now - 2 * DAY + 5, content=b"")
        lost = self.add_file(self.now - 2 * DAY + 10)
        self.wait(self.now - 2 * DAY)
        self.wait(self.now - 2 * DAY + 5)

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.deleted, result.left), (1, 0, 0))
        self.assertEqual(self.listed(), {lost})
        self.assertTrue(os.path.exists(damaged))

        # the waiting row is stored with what it knows about the recording
        self.assertTrue(self.pending.store_all())
        self.assertEqual(Recordings.get(Recordings.path == sound).motion, 7)
        self.assertEqual(Recordings.select().count(), 3)

    def test_row_stored_while_the_waiting_ones_are_read(self):
        start = self.now - 2 * DAY
        path = self.add_file(start, content=b"")

        def stored_just_before():
            if not self.listed():
                self.add_row(start)
            return set()

        with patch.object(recover, "pending_paths", stored_just_before):
            self.assertEqual(self.recovery().recover().deleted, 0)

        self.assertTrue(os.path.exists(path))

    def test_row_that_appears_during_the_check(self):
        start = self.now - 2 * DAY
        path = self.add_file(start, content=b"")
        recovery = self.recovery()

        def check(fd, fd_path):
            self.wait(start)
            return recover.Verdict.damaged, {}

        with patch.object(recovery, "_check", check):
            self.assertEqual(recovery.recover().deleted, 0)

        self.assertTrue(os.path.exists(path))

    def test_file_deleted_before_its_row_is_stored(self):
        path = self.add_file(self.now - 2 * DAY)
        recovery = self.recovery()
        add_row = recovery._add_row

        def add_and_delete(*args):
            add_row(*args)
            os.unlink(path)

        recovery._add_row = add_and_delete

        self.assertEqual(recovery.recover().recovered, 0)
        self.assertEqual(self.listed(), set())


class TestDamagedFiles(RecoveryTestCase):
    def damaged(self) -> dict[str, bytes]:
        index = self.sound.index(b"moov")
        broken_index = bytearray(self.sound)
        broken_index[index + 4 : index + 600] = bytes(596)
        return {
            "empty": b"",
            "zeros": bytes(len(self.sound)),
            "no index": self.sound[: index - 4],
            "broken index": bytes(broken_index),
        }

    def test_deleted_after_a_day_and_named(self):
        self.add_file(self.now - DAY)

        for i, (name, content) in enumerate(self.damaged().items()):
            with self.subTest(name):
                path = self.add_file(self.now - 2 * DAY + i, content=content)

                with self.assertLogs(recover.logger, "WARNING") as logs:
                    result = self.recovery().recover()

                self.assertEqual((result.deleted, result.left), (1, 0))
                self.assertFalse(os.path.exists(path))
                self.assertIn(path, logs.output[0])

    def test_usable_video_is_never_deleted(self):
        self.add_file(self.now - DAY)
        audio = os.path.join(self.tmp, "audio.mp4")
        sp.run(
            [
                REMUX_FFMPEG_PATH,
                *("-loglevel", "error", "-i", self.sample, "-vn", "-c", "copy", audio),
            ],
            check=True,
        )
        with open(audio, "rb") as f:
            only_audio = f.read()

        contents = {
            "cut off": self.sound[:-100],
            "zeros behind the end": self.sound + bytes(4096),
            "only audio": only_audio,
        }

        for i, (name, content) in enumerate(contents.items()):
            with self.subTest(name):
                path = self.add_file(self.now - 9 * DAY + i, content=content)
                result = self.recovery().recover()
                self.assertEqual((result.deleted, result.left), (0, i + 1))
                self.assertTrue(os.path.exists(path))

    def test_bad_sector_is_not_taken_for_damage(self):
        self.add_file(self.now - DAY)
        path = self.add_file(self.now - 2 * DAY, content=self.damaged()["broken index"])
        pread = os.pread

        def bad_sector(fd, length, offset):
            if offset + length > self.sound.index(b"moov") + 100 and length > 16:
                raise OSError(errno.EIO, "")
            return pread(fd, length, offset)

        with patch.object(recover.os, "pread", bad_sector):
            try:
                self.recovery().recover()
            except OSError as e:
                self.assertEqual(e.errno, errno.EIO)

        self.assertTrue(os.path.exists(path))

    def test_kept_for_a_day(self):
        for i, content in enumerate(self.damaged().values()):
            self.add_file(self.now - 20 * HOUR + i, content=content)

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.deleted), (0, 0))

    def test_listed_files_are_never_deleted(self):
        path = self.add_file(self.now - 5 * DAY, content=b"")
        self.add_row(self.now - 5 * DAY)

        self.assertEqual(self.recovery().recover().deleted, 0)
        self.assertTrue(os.path.exists(path))

    def test_broken_ffprobe_deletes_nothing(self):
        sound = self.add_file(self.now - 3 * DAY)
        broken = self.add_file(
            self.now - 2 * DAY, content=self.damaged()["broken index"]
        )

        async def nothing(*args, **kwargs):
            return {"has_valid_video": False}

        cases = {
            "missing": {"side_effect": FileNotFoundError},
            "slow": {"side_effect": sp.TimeoutExpired("ffprobe", 30)},
            "killed": {"return_value": sp.CompletedProcess("", -9, b"", b"")},
            "bad disk": {
                "return_value": sp.CompletedProcess("", 1, b"", b"Input/output error")
            },
            # claims that every file is damaged, sound ones as well
            "useless": {
                "return_value": sp.CompletedProcess(
                    "", 1, b"", b"Invalid data found when processing input"
                )
            },
        }

        for name, behavior in cases.items():
            with (
                self.subTest(name),
                patch.object(recover, "get_video_properties", nothing),
                patch.object(recover.sp, "run", **behavior),
            ):
                result = self.recovery().recover()
                self.assertEqual((result.deleted, result.left), (0, 2))

        self.assertTrue(os.path.exists(sound))
        self.assertTrue(os.path.exists(broken))

    def test_disk_error_ends_the_run(self):
        paths = [self.add_file(self.now - i * DAY, content=b"x" * 99) for i in (3, 4)]

        with (
            patch.object(recover, "MAX_UNREADABLE", 1),
            patch.object(recover.os, "pread", side_effect=OSError(errno.EIO, "")),
            self.assertRaises(OSError),
        ):
            self.recovery().recover()

        self.assertTrue(all(map(os.path.exists, paths)))

    def test_one_bad_sector_does_not_hide_older_recordings(self):
        older = self.add_file(self.now - 3 * DAY)
        bad = self.add_file(self.now - 2 * DAY, content=self.sound + b"bad")
        pread = os.pread

        def bad_sector(fd, *args):
            if os.fstat(fd).st_size == len(self.sound) + 3:
                raise OSError(errno.EIO, "")
            return pread(fd, *args)

        with patch.object(recover.os, "pread", bad_sector):
            result = self.recovery().recover()

        self.assertEqual((result.recovered, result.left), (1, 1))
        self.assertTrue(result.finished)
        self.assertEqual(self.listed(), {older})
        self.assertTrue(os.path.exists(bad))

    def test_file_replaced_during_the_check_is_kept(self):
        path = self.add_file(self.now - 2 * DAY, content=b"")
        recovery = self.recovery()

        def replace(fd, fd_path):
            os.unlink(path)
            shutil.copy(self.sample, path)
            return recover.Verdict.damaged, {}

        with patch.object(recovery, "_check", replace):
            recovery.recover()

        self.assertTrue(os.path.exists(path))

    def test_structure(self):
        def check(content: bytes) -> bool:
            with tempfile.TemporaryFile() as f:
                f.write(content)
                f.flush()
                return has_whole_mp4_structure(f.fileno())

        self.assertTrue(check(self.sound))
        moov = b"\0\0\0\x08moov"
        self.assertTrue(check(moov + b"\0\0\0\0mdatabc"))
        self.assertTrue(check(moov + b"\0\0\0\x01mdat" + (17).to_bytes(8) + b"a"))
        self.assertFalse(check(moov + b"\0\0\0\x01mdat" + (18).to_bytes(8) + b"a"))
        self.assertFalse(check(moov))
        self.assertFalse(check(moov + b"\0\0\0\x08mdat\0"))
        self.assertFalse(check(moov + b"\0\0\0\x01mdat"))


class TestSlowProbe(RecoveryTestCase):
    """ffprobe gives no answer, and its stand-in knows neither codec nor sound."""

    def setUp(self):
        super().setUp()
        self.probed: list[tuple[str, float]] = []

    def answer(self, *silent: str, patience: float = float("inf")):
        """Let ffprobe stay silent about some files, unless it gets enough time."""
        silent_files = {os.stat(path).st_ino for path in silent}

        async def probe(ffmpeg, url, get_duration=False, timeout=6):
            silence = os.stat(url).st_ino in silent_files and timeout < patience
            self.probed.append((url, timeout))
            return {
                "has_valid_video": True,
                "duration": SEGMENT_LENGTH,
                "video_codec": None if silence else "h264",
                "has_audio": None if silence else True,
                "audio_rate": None if silence else 16000,
                "audio_codec": None if silence else "aac",
            }

        def run(cmd, **kwargs):
            if os.stat(cmd[-1]).st_ino in silent_files:
                raise sp.TimeoutExpired("ffprobe", 30)
            return sp.CompletedProcess(cmd, 0, b"video\n", b"")

        self.enterContext(patch.object(recover, "PROBE_TIMEOUT", 6))
        self.enterContext(patch.object(recover, "LONG_PROBE_TIMEOUT", 30))
        self.enterContext(patch.object(recover, "get_video_properties", probe))
        self.enterContext(patch.object(recover.sp, "run", run))

    def test_gets_more_time(self):
        path = self.add_file(self.now - DAY)
        self.answer(path, patience=30)

        self.assertEqual(self.recovery().recover().recovered, 1)

        row = Recordings.get()
        self.assertEqual(
            (row.video_codec, row.has_audio, row.audio_rate, row.audio_codec),
            ("h264", True, 16000, "aac"),
        )
        self.assertEqual([timeout for _, timeout in self.probed], [6, 30])

    def test_waits_for_the_next_run(self):
        slow = self.add_file(self.now - DAY)
        other = self.add_file(self.now - 2 * DAY)

        # the newest file comes first, so only the listed recording can show
        # that ffprobe works
        listed = self.add_file(self.now - HOUR * 2)
        self.add_row(self.now - HOUR * 2)

        with self.subTest("no answer"):
            self.answer(slow)
            result = self.recovery().recover()
            self.assertEqual((result.recovered, result.left), (1, 1))
            self.assertEqual(self.listed(), {listed, other})
            self.assertTrue(os.path.exists(slow))

        with self.subTest("answer in the next run"):
            self.answer()
            self.assertEqual(self.recovery().recover().recovered, 1)
            self.assertEqual(Recordings.get(path=slow).video_codec, "h264")

    def test_broken_ffprobe_does_not_keep_the_archive_away(self):
        listed = self.add_file(self.now - HOUR * 2)
        self.add_row(self.now - HOUR * 2)
        lost = [self.add_file(self.now - i * DAY) for i in (1, 2, 3)]
        self.answer(listed, *lost)

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.left), (3, 0))
        self.assertEqual(self.listed(), {listed, *lost})
        # the long wait is not repeated for every file
        self.assertEqual([timeout for _, timeout in self.probed], [6, 30, 6, 6])

    def test_ffprobe_recovers_during_the_run(self):
        # without a listed recording, nothing shows that ffprobe works
        first, second, third = (self.add_file(self.now - i * DAY) for i in (1, 2, 3))
        self.answer(first, third)

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.left), (2, 1))
        self.assertEqual(self.listed(), {first, second})
        self.assertEqual(Recordings.get(path=second).video_codec, "h264")

    def test_missing_ffprobe(self):
        path = self.add_file(self.now - DAY)
        recovery = self.recovery()
        nowhere = os.path.join(self.tmp, "ffprobe")
        recovery.config_holder.config.ffmpeg.ffprobe_path = nowhere

        with (
            patch.object(recover, "FFPROBE_PATH", nowhere),
            patch.object(media, "FFPROBE_PATH", nowhere),
        ):
            self.assertEqual(recovery.recover().recovered, 1)

        row = Recordings.get(path=path)
        self.assertAlmostEqual(row.duration, SEGMENT_LENGTH, delta=0.2)
        self.assertIsNone(row.video_codec)
        self.assertIsNone(row.has_audio)


class TestLimits(RecoveryTestCase):
    def test_never_through_links_or_outside(self):
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        start = self.now - 5 * DAY
        os.makedirs(os.path.join(outside, "10", "front"))
        os.mkdir(os.path.join(outside, "front"))

        for folder in ("", "front", "10/front"):
            with open(os.path.join(outside, folder, "00.00.mp4"), "wb"):
                pass

        for folder in ("", "front", "10/front"):
            os.utime(os.path.join(outside, folder, "00.00.mp4"), (start, start))

        # a link in place of the day, the hour, the camera and the file
        os.symlink(outside, os.path.join(self.record_dir, "2020-01-01"))
        os.mkdir(os.path.join(self.record_dir, "2020-01-02"))
        os.symlink(outside, os.path.join(self.record_dir, "2020-01-02", "10"))
        os.makedirs(os.path.join(self.record_dir, "2020-01-03", "10", "front"))
        os.symlink(
            outside, os.path.join(self.record_dir, "2020-01-03", "10", "stranger")
        )
        link = os.path.join(self.record_dir, "2020-01-03", "10", "front", "00.00.mp4")
        os.symlink(os.path.join(outside, "00.00.mp4"), link)
        pipe = os.path.join(self.record_dir, "2020-01-03", "10", "front", "00.01.mp4")
        os.mkfifo(pipe)

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.deleted), (0, 0))
        self.assertEqual((result.left, result.unknown_cameras), (2, []))
        self.assertTrue(os.path.islink(link))

        for folder in ("", "front", "10/front"):
            self.assertTrue(os.path.exists(os.path.join(outside, folder, "00.00.mp4")))

    def test_other_names_are_ignored(self):
        paths = [
            "notes.mp4",
            "2020-01-01/00.00.mp4",
            "2020-01-01/24/front/00.00.mp4",
            "2020-01-01/10/front/60.00.mp4",
            "2020-01-01/10/front/00.00.mp4.part",
            "2020-01-01/10/front/deep/00.00.mp4",
            "backup/10/front/00.00.mp4",
            "2020-02-31/10/front/00.00.mp4",
            "2020-01-01/10/_replay_front/00.00.mp4",
        ]

        for path in paths:
            path = os.path.join(self.record_dir, path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").close()
            os.utime(path, (0, 0))

        result = self.recovery().recover()

        self.assertEqual((result.recovered, result.deleted), (0, 0))
        self.assertTrue(result.finished)
        for path in paths:
            self.assertTrue(os.path.exists(os.path.join(self.record_dir, path)))

    def test_archive_of_another_installation(self):
        paths = [
            self.add_file(self.now - 3 * DAY),
            self.add_file(self.now - 3 * DAY, "warehouse"),
            self.add_file(self.now - 3 * DAY + 5, "warehouse@sub", content=b""),
            self.add_file(self.now - 3 * DAY + 5, content=b""),
        ]

        with self.assertLogs(recover.logger, "WARNING"):
            result = self.recovery().recover()

        self.assertEqual(result.unknown_cameras, ["warehouse"])
        self.assertEqual(self.listed(), set())
        self.assertTrue(all(map(os.path.exists, paths)))
        self.raise_notice.assert_called_once_with(
            "recordings_unknown_cameras", params={"cameras": "warehouse"}
        )
        self.resolve_notice.assert_not_called()

        # the owner adds the camera
        result = self.recovery("front", "warehouse").recover()
        self.assertEqual((result.recovered, result.deleted), (2, 2))
        self.resolve_notice.assert_called_once_with("recordings_unknown_cameras")

    def test_hidden_notice_returns_with_the_next_strange_archive(self):
        self.assertTrue(NOTICE_KINDS[recover.NOTICE_KIND].acknowledgeable)

    def test_removed_camera_with_rows_is_known(self):
        self.add_row(self.now - 3 * DAY, "old")
        path = self.add_file(self.now - 2 * DAY, "old")
        # an empty folder says nothing about the archive
        os.makedirs(os.path.dirname(self.path_of(self.now - DAY, "stranger")))

        self.assertEqual(self.recovery().recover().unknown_cameras, [])
        self.assertIn(path, self.listed())

    def test_missing_folder_and_safe_mode(self):
        os.rmdir(self.record_dir)
        self.assertFalse(self.recovery().recover().finished)

        recovery = self.recovery()
        recovery.config_holder.config.safe_mode = True
        recovery.recover = MagicMock()
        with patch.object(recover, "FIRST_DELAY", 0):
            recovery.run()
        recovery.recover.assert_not_called()

    def test_thread_waits_survives_errors_and_stops(self):
        recovery = self.recovery()
        called = threading.Event()

        def fail():
            called.set()
            raise RuntimeError

        recovery.recover = fail

        with patch.object(recover, "FIRST_DELAY", 0.2):
            recovery.start()
            self.assertFalse(called.is_set())
            with self.assertLogs(recover.logger, "ERROR"):
                self.assertTrue(called.wait(5))
                recovery.join(0.5)

            self.assertTrue(recovery.is_alive())
            self.stop_event.set()
            recovery.join(5)

        self.assertFalse(recovery.is_alive())


class TestManualSync(RecoveryTestCase):
    """The media sync deletes files without a row, see util/media.py."""

    def sync(self, **options):
        with patch.object(media, "RECORD_DIR", self.record_dir):
            return media.sync_recordings(**options)

    def start_and_stop(self, recovery: RecordingRecovery) -> None:
        """Run the thread until its first search is over."""
        recover_once = recovery.recover

        def search():
            try:
                return recover_once()
            finally:
                self.stop_event.set()

        recovery.recover = search
        with patch.object(recover, "FIRST_DELAY", 0):
            recovery.run()
        self.stop_event.clear()

    def test_sync_waits_for_the_search(self):
        # most of the archive is listed again, so the threshold does not help
        for i in range(3):
            self.add_file(self.now - DAY + i * 5)
            self.add_row(self.now - DAY + i * 5)

        lost = self.add_file(self.now - 2 * DAY)
        self.stop_event.set()
        self.recovery().run()
        self.stop_event.clear()

        for options in ({}, {"dry_run": True}):
            result = self.sync(**options)
            self.assertTrue(result.aborted)
            self.assertIn("has not finished", result.error)
            self.assertEqual(result.orphan_paths, [lost])
            self.assertTrue(os.path.exists(lost))

        self.start_and_stop(self.recovery())
        orphan = os.path.join(self.record_dir, "orphan.mp4")
        open(orphan, "wb").close()
        result = self.sync()

        self.assertFalse(result.aborted)
        self.assertTrue(os.path.exists(lost))
        self.assertFalse(os.path.exists(orphan))

    def test_sync_leaves_the_archive_of_another_installation(self):
        for i in range(3):
            self.add_file(self.now - DAY + i * 5)
            self.add_row(self.now - DAY + i * 5)

        foreign = self.add_file(self.now - DAY, "warehouse")
        self.start_and_stop(self.recovery())

        self.assertTrue(self.sync().aborted)
        self.assertTrue(os.path.exists(foreign))

        self.sync(force=True)
        self.assertFalse(os.path.exists(foreign))


class TestRetention(RecoveryTestCase):
    def remaining(self, record: dict) -> set[str]:
        config = make_config(("front",), {"enabled": True, **record})
        RecordingCleanup(config, MagicMock()).expire_recordings()
        return self.listed()

    def test_recovered_recordings_use_the_longest_period(self):
        ages = {age: self.add_file(self.now - age * DAY) for age in (2, 12, 20)}
        sub = self.add_file(self.now - 12 * DAY, "front@sub")
        self.recovery().recover()

        remaining = self.remaining(
            {
                "alerts": {"retain": {"days": 15}},
                "detections": {"retain": {"days": 5}},
                "sub": {"alerts": {"days": 8}, "detections": {"days": 3}},
            }
        )

        self.assertEqual(remaining, {ages[2], ages[12]})
        self.assertFalse(os.path.exists(ages[20]))
        self.assertFalse(os.path.exists(sub))

    def test_known_recordings_expire_as_before(self):
        self.add_row(self.now - 2 * DAY)
        self.add_row(self.now - 3 * DAY, motion=5)

        self.assertEqual(self.remaining({"alerts": {"retain": {"days": 15}}}), set())


if __name__ == "__main__":
    unittest.main()
