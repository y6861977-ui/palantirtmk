"""Take recordings that the database does not know back into the list.

Recordings lie on the disk without a row after the system disk was lost, after
an older copy of the database was put back, or after a kill between writing a
file and storing its row. Nothing lists or expires such files, so without this
they use disk space for ever.

Sound files get a row, and the usual retention decides about them from then on.
Nothing else is remembered between runs, so a run can be interrupted anywhere:
the next one skips every file that has a row by then.
"""

import asyncio
import contextlib
import datetime
import errno
import logging
import os
import random
import re
import shutil
import stat
import string
import subprocess as sp
import threading
import time
from collections import deque
from collections.abc import Generator, Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from multiprocessing.synchronize import Event as MpEvent
from types import SimpleNamespace
from typing import Any, cast

from peewee import chunked

from frigate.config.holder import ConfigHolder
from frigate.const import (
    MAX_SEGMENT_DURATION,
    RECORD_DIR,
    REPLAY_CAMERA_PREFIX,
    STREAM_TYPE_MAIN,
    STREAM_TYPE_SUB,
    SUB_CACHE_TAG,
)
from frigate.models import Recordings
from frigate.notices import raise_notice, resolve_notice
from frigate.record.deleted_periods import note_returned
from frigate.record.pending import archive_unsearched, pending_paths
from frigate.util.media import FFPROBE_PATH, get_playback_index
from frigate.util.services import get_video_properties

logger = logging.getLogger(__name__)

FIRST_DELAY = 10 * 60  # seconds, leaves the start of the program alone
RUN_INTERVAL = 24 * 60 * 60  # seconds

# files younger than this may still be written or wait for their row
FRESH_AGE = 60 * 60  # seconds
DAMAGED_AGE = 24 * 60 * 60  # seconds, damaged files are kept this long

# rest for this multiple of the time each piece of work took
REST_FACTOR = 2
MIN_REST = 0.02  # seconds

# below this share of free space the oldest files come first and without rests:
# until they have rows, the storage cleanup can only delete newer recordings
LOW_SPACE = 0.05

PROBE_TIMEOUT = 6  # seconds
# for a file that a busy system could not probe in time
LONG_PROBE_TIMEOUT = 30  # seconds

READ_SIZE = 2**20  # bytes
MAX_UNREADABLE = 20  # files with bad sectors, with more the disk is failing
QUERY_BATCH = 500  # paths looked up at once
INSERT_BATCH = 50  # rows
NAMED_CAMERAS = 5  # unknown cameras named in the notice

NOTICE_KIND = "recordings_unknown_cameras"

DAY_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
HOUR_PATTERN = re.compile(r"[01]\d|2[0-3]")
FILE_PATTERN = re.compile(r"[0-5]\d\.[0-5]\d\.mp4")

# errors of one file. Any other error means the disk itself, which ends the run
FILE_ERRORS = {errno.EACCES, errno.ELOOP, errno.ENOENT, errno.ENXIO, errno.EPERM}


class Verdict(Enum):
    sound = "sound"
    damaged = "damaged"
    # not usable, but not provably damaged either, so nobody may delete it
    unclear = "unclear"


@dataclass
class RecoveryResult:
    """What one run did."""

    recovered: int = 0
    deleted: int = 0
    left: int = 0
    # an unlisted file that was left alone, as an example for the log
    left_example: str | None = None
    unknown_cameras: list[str] = field(default_factory=list)
    finished: bool = False


def has_whole_mp4_structure(fd: int) -> bool:
    """Whether an mp4 has its index and ends where its boxes say it does.

    ffprobe only reads the index, which kept segments have in front, so it calls
    a file sound whose video was cut off.
    """
    size = os.fstat(fd).st_size
    offset = 0
    has_index = False
    has_media = False

    while offset < size:
        header = os.pread(fd, 16, offset)

        if len(header) < 8:
            return False

        box_size = int.from_bytes(header[:4], "big")
        box_type = header[4:8]
        header_size = 8

        if box_size == 1:
            if len(header) < 16:
                return False

            box_size = int.from_bytes(header[8:16], "big")
            header_size = 16
        elif box_size == 0 and box_type == b"mdat":
            # reaches to the end of the file
            box_size = size - offset

        if box_size < header_size or offset + box_size > size:
            return False

        has_index = has_index or box_type == b"moov"
        has_media = has_media or box_type == b"mdat"
        offset += box_size

    return has_index and has_media


def ffprobe_finds_video(path: str) -> bool | None:
    """Whether ffprobe finds a video track, None if it gave no clear answer."""
    try:
        result = sp.run(
            [
                FFPROBE_PATH,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "csv=p=0",
                path,
            ],
            capture_output=True,
            timeout=LONG_PROBE_TIMEOUT,
        )
    except (OSError, sp.SubprocessError):
        return None

    if result.returncode < 0:
        return None

    if result.returncode == 0:
        if b"video" in result.stdout:
            return True

        # no track at all and no complaint: the index is there but worthless
        return None if result.stdout or result.stderr else False

    # any other message can be about the disk, the memory or the rights
    return False if b"Invalid data found" in result.stderr else None


class RecordingRecovery(threading.Thread):
    """Looks for recordings without a row, slowly and in the background."""

    def __init__(
        self,
        config_holder: ConfigHolder,
        stop_event: MpEvent,
        record_dir: str = RECORD_DIR,
    ) -> None:
        # daemon, because a disk that hangs must not keep the program from ending
        super().__init__(name="recording_recovery", daemon=True)
        self.config_holder = config_holder
        self.stop_event = stop_event
        self.record_dir = record_dir

        # rows that wait for the next batch
        self._rows: list[dict[str, Any]] = []
        # end of the latest recovered segment of (camera, stream type)
        self._last_end: dict[tuple[str, str], float] = {}
        # whether ffprobe has recognized a sound file during this run
        self._ffprobe_works = False
        # whether it gave no answer about any recording, until it gives one
        self._ffprobe_broken = False
        # files of this run that the disk could not read
        self._unreadable = 0

    def run(self) -> None:
        if self.config_holder.config.safe_mode:
            logger.info("Safe mode enabled, skipping the search for lost recordings")
            return

        archive_unsearched.set()

        # on Linux this only concerns this thread and the programs it starts
        with contextlib.suppress(OSError, AttributeError):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)

        delay = FIRST_DELAY

        while not self.stop_event.wait(delay):
            delay = RUN_INTERVAL

            try:
                self.recover()
            except Exception:
                logger.exception("The search for lost recordings was interrupted")

    def recover(self) -> RecoveryResult:
        """Look through the whole archive once."""
        result = RecoveryResult()
        self._rows = []
        self._last_end = {}
        self._ffprobe_works = False
        self._ffprobe_broken = False
        self._unreadable = 0

        try:
            hours = deque(self._hours())
        except FileNotFoundError:
            return result

        known = self._known_cameras()
        unknown = self._find_unknown_cameras(hours, known)

        if unknown is None:
            return result

        if unknown:
            archive_unsearched.set()
            result.unknown_cameras = sorted(unknown)
            names = ", ".join(result.unknown_cameras[:NAMED_CAMERAS])

            if len(unknown) > NAMED_CAMERAS:
                names += ", …"

            logger.warning(
                "The recordings folder holds video of cameras that this system "
                f"does not know: {names}. Recordings missing from the database "
                "are left as they are"
            )
            raise_notice(NOTICE_KIND, params={"cameras": names})
            return result

        resolve_notice(NOTICE_KIND)

        while hours:
            low_space = self._is_space_low()
            hour = hours.popleft() if low_space else hours.pop()

            for camera, stream_type, folder in self._camera_folders(hour):
                if camera not in known:
                    continue

                if not self._recover_folder(
                    camera, stream_type, folder, low_space, result
                ):
                    self._store_rows(result)
                    return result

            if self._rest(0, low_space):
                self._store_rows(result)
                return result

        self._store_rows(result)
        result.finished = True
        archive_unsearched.clear()
        self._log_result(result)
        return result

    @staticmethod
    def _log_result(result: RecoveryResult) -> None:
        if result.recovered or result.deleted:
            logger.info(
                f"Took {result.recovered} recordings back into the list and "
                f"deleted {result.deleted} damaged ones"
            )

        if result.left:
            logger.warning(
                f"{result.left} files in the recordings folder are incomplete or "
                f"could not be checked and were left alone, e.g. {result.left_example}"
            )

    def _known_cameras(self) -> set[str]:
        """Cameras of the config, and removed ones that still have recordings."""
        known = set(self.config_holder.config.cameras)
        last = ""

        # one index seek for each camera
        while True:
            camera = (
                Recordings.select(Recordings.camera)
                .where(Recordings.camera > last)
                .order_by(Recordings.camera.asc())
                .limit(1)
                .scalar()
            )

            if camera is None:
                return known

            known.add(camera)
            last = camera

    def _find_unknown_cameras(
        self, hours: deque[str], known: set[str]
    ) -> set[str] | None:
        """Cameras with files here that this system does not know, None if stopped."""
        unknown: set[str] = set()

        for hour in hours:
            started = time.monotonic()

            for camera, _, folder in self._camera_folders(hour):
                if camera in known or camera in unknown:
                    continue

                with self._open_folder(folder) as fd:
                    if fd is not None and next(self._file_names(fd), None):
                        unknown.add(camera)

            if self._rest(time.monotonic() - started):
                return None

        return unknown

    def _rest(self, worked: float, low_space: bool = False) -> bool:
        """Leave the disk to others for a while. Returns whether to stop."""
        if low_space:
            return self.stop_event.is_set()

        return self.stop_event.wait(max(MIN_REST, worked * REST_FACTOR))

    def _is_space_low(self) -> bool:
        usage = shutil.disk_usage(self.record_dir)
        return usage.free < usage.total * LOW_SPACE

    # Folders and files are opened below the open recordings folder one by one
    # and never through a link, so nothing outside of it can be reached

    @contextlib.contextmanager
    def _open_folder(self, folder: str) -> Iterator[int | None]:
        """Open a folder below the recordings folder, None if it is not one."""
        fd = os.open(self.record_dir, os.O_RDONLY | os.O_DIRECTORY)

        try:
            for name in folder.split("/") if folder else ():
                try:
                    child = os.open(
                        name,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                        dir_fd=fd,
                    )
                except OSError as e:
                    if e.errno not in FILE_ERRORS | {errno.ENOTDIR}:
                        raise

                    yield None
                    return

                os.close(fd)
                fd = child

            yield fd
        finally:
            os.close(fd)

    def _folder_names(self, folder: str) -> list[str]:
        with self._open_folder(folder) as fd:
            if fd is None:
                return []

            with os.scandir(fd) as entries:
                return sorted(
                    entry.name
                    for entry in entries
                    if entry.is_dir(follow_symlinks=False)
                )

    def _hours(self) -> list[str]:
        """The hour folders, oldest first."""
        return [
            f"{day}/{hour}"
            for day in self._folder_names("")
            if DAY_PATTERN.fullmatch(day)
            for hour in self._folder_names(day)
            if HOUR_PATTERN.fullmatch(hour)
        ]

    def _camera_folders(self, hour: str) -> Generator[tuple[str, str, str], None, None]:
        """Yield camera, stream type and folder of each stream in an hour."""
        for name in self._folder_names(hour):
            if name.startswith(REPLAY_CAMERA_PREFIX):
                continue

            if name.endswith(SUB_CACHE_TAG):
                camera, stream_type = name[: -len(SUB_CACHE_TAG)], STREAM_TYPE_SUB
            else:
                camera, stream_type = name, STREAM_TYPE_MAIN

            yield camera, stream_type, f"{hour}/{name}"

    @staticmethod
    def _file_names(fd: int) -> Generator[str, None, None]:
        """Yield names the recorder gives; there are only 3600 in a folder."""
        with os.scandir(fd) as entries:
            for entry in entries:
                if FILE_PATTERN.fullmatch(entry.name):
                    yield entry.name

    def _recover_folder(
        self,
        camera: str,
        stream_type: str,
        folder: str,
        low_space: bool,
        result: RecoveryResult,
    ) -> bool:
        """Handle the files of one stream in one hour. Returns False to stop."""
        started = time.monotonic()

        with self._open_folder(folder) as fd:
            if fd is None:
                return True

            missing: list[str] = []

            for names in chunked(sorted(self._file_names(fd)), QUERY_BATCH):
                paths = {f"{self.record_dir}/{folder}/{name}": name for name in names}
                lost = self._without_entry(paths)
                missing += [name for path, name in paths.items() if path in lost]

            if self._rest(time.monotonic() - started, low_space):
                return False

            for name in missing:
                started = time.monotonic()

                try:
                    self._recover_file(fd, camera, stream_type, folder, name, result)
                except OSError as e:
                    if e.errno != errno.EIO or self._unreadable == MAX_UNREADABLE:
                        raise

                    # the next run would end here as well, before older files
                    self._unreadable += 1
                    self._leave(f"{self.record_dir}/{folder}/{name}", result)

                if len(self._rows) >= INSERT_BATCH:
                    self._store_rows(result)

                if self._rest(time.monotonic() - started, low_space):
                    return False

        return True

    @staticmethod
    def _without_entry(paths: Iterable[str]) -> set[str]:
        """The paths that have no row and do not wait for one either.

        With a full settings disk, the rows of new recordings wait in a file. A
        row can move from there to the database at any time, so the database is
        asked again after that file was read.
        """
        lost = set(paths)

        for waiting in (set, pending_paths):
            lost -= waiting()

            if not lost:
                break

            rows = (
                Recordings.select(Recordings.path)
                .where(Recordings.path.in_(list(lost)))
                .tuples()
            )
            lost -= {path for (path,) in cast(Iterable[tuple[str]], rows)}

        return lost

    def _recover_file(
        self,
        folder_fd: int,
        camera: str,
        stream_type: str,
        folder: str,
        name: str,
        result: RecoveryResult,
    ) -> None:
        path = f"{self.record_dir}/{folder}/{name}"
        day, hour, _ = folder.split("/")

        try:
            start_time = (
                datetime.datetime.strptime(
                    f"{day} {hour}.{name}", "%Y-%m-%d %H.%M.%S.mp4"
                )
                .replace(tzinfo=datetime.UTC)
                .timestamp()
            )
            # O_NONBLOCK so that a pipe with this name cannot block the thread
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd
            )
        except ValueError:
            # a day like 2026-02-31
            self._leave(path, result)
            return
        except OSError as e:
            if e.errno not in FILE_ERRORS:
                raise

            # cleanup may have deleted it since the folder was read
            if e.errno != errno.ENOENT:
                self._leave(path, result)

            return

        try:
            info = os.fstat(fd)

            if not stat.S_ISREG(info.st_mode):
                self._leave(path, result)
                return

            age = time.time() - max(start_time, info.st_mtime)

            if age < FRESH_AGE:
                return

            # the open file is probed, not whatever has its name by then
            fd_path = f"/proc/{os.getpid()}/fd/{fd}"
            verdict, properties = self._check(fd, fd_path)

            if verdict == Verdict.sound:
                keyframes, audio_duration = asyncio.run(
                    get_playback_index(
                        fd_path,
                        PROBE_TIMEOUT if self._ffprobe_broken else LONG_PROBE_TIMEOUT,
                    )
                )
                self._add_row(
                    camera,
                    stream_type,
                    path,
                    start_time,
                    info.st_size,
                    properties,
                    keyframes,
                    audio_duration,
                )
            elif verdict == Verdict.unclear:
                self._leave(path, result)
            elif (
                age >= DAMAGED_AGE
                and self._without_entry([path])
                and self._is_unchanged(folder_fd, name, info)
            ):
                self._delete_damaged(folder_fd, name, path, info.st_size, result)
        finally:
            os.close(fd)

    def _check(self, fd: int, fd_path: str) -> tuple[Verdict, dict[str, Any]]:
        if os.fstat(fd).st_size == 0:
            return Verdict.damaged, {}

        if not has_whole_mp4_structure(fd):
            # a video that was cut off still plays up to there, and one with
            # something behind its end plays as a whole
            return self._check_damage(fd, fd_path), {}

        properties = self._probe(
            self.config_holder.config.ffmpeg, fd_path, PROBE_TIMEOUT
        )

        if properties is None:
            # a busy or broken system looks the same as a damaged file up to here
            return self._check_damage(fd, fd_path), {}

        if properties.get("video_codec") or self._ffprobe_broken:
            return Verdict.sound, properties

        # Only the stand-in of ffprobe answered, which knows neither codec nor
        # sound. Next to others, such a row can break playback or cost the sound
        # of an export, and nothing would ever complete it
        complete = self._probe(
            SimpleNamespace(ffprobe_path=FFPROBE_PATH), fd_path, LONG_PROBE_TIMEOUT
        )

        if complete is not None and complete.get("video_codec"):
            return Verdict.sound, complete

        if ffprobe_finds_video(fd_path) is not False:
            if self._does_ffprobe_work():
                # the next run tries again
                return Verdict.unclear, {}

            # an incomplete row is better than none
            self._ffprobe_broken = True
            logger.warning(
                "ffprobe does not work, so recordings are taken back into the "
                "list without their codecs"
            )

        return Verdict.sound, properties

    def _probe(self, ffmpeg: Any, path: str, timeout: float) -> dict[str, Any] | None:
        """What is known about a file, None if it would be no valid new segment."""
        properties = asyncio.run(
            get_video_properties(ffmpeg, path, get_duration=True, timeout=timeout)
        )

        if (
            not properties.get("has_valid_video")
            or not 0 < float(properties.get("duration", -1)) < MAX_SEGMENT_DURATION
        ):
            return None

        # codecs are only known if ffprobe itself answered
        if properties.get("video_codec"):
            self._ffprobe_works = True
            self._ffprobe_broken = False

        return properties

    def _check_damage(self, fd: int, fd_path: str) -> Verdict:
        """Whether a file certainly holds no video that anybody could watch."""
        # ffprobe calls a file invalid that a bad sector keeps it from reading,
        # here the same sector raises an error
        offset = 0

        while chunk := os.pread(fd, READ_SIZE, offset):
            offset += len(chunk)

        if ffprobe_finds_video(fd_path) is False and self._does_ffprobe_work():
            return Verdict.damaged

        return Verdict.unclear

    def _does_ffprobe_work(self) -> bool:
        """Whether ffprobe finds the video of a recording known to be sound."""
        if not self._ffprobe_works:
            recent = (
                Recordings.select(Recordings.path)
                .order_by(Recordings.start_time.desc())
                .limit(5)
                .tuples()
            )
            self._ffprobe_works = any(
                ffprobe_finds_video(path) is True
                for (path,) in cast(Iterable[tuple[str]], recent)
            )

        return self._ffprobe_works

    def _add_row(
        self,
        camera: str,
        stream_type: str,
        path: str,
        start_time: float,
        size: int,
        properties: dict[str, Any],
        keyframes: list[int] | None,
        audio_duration: float | None,
    ) -> None:
        duration = float(properties["duration"])
        start_time = self._resolve_start(camera, stream_type, start_time)
        self._last_end[(camera, stream_type)] = start_time + duration
        rand_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))

        # motion, objects, regions and dBFS stay NULL: they were only in the lost
        # row, and zeros would claim that nothing happened
        self._rows.append(
            {
                Recordings.id.name: f"{start_time}-{rand_id}",
                Recordings.camera.name: camera,
                Recordings.stream_type.name: stream_type,
                Recordings.path.name: path,
                Recordings.start_time.name: start_time,
                Recordings.end_time.name: start_time + duration,
                Recordings.duration.name: duration,
                Recordings.segment_size.name: round(size / pow(2, 20), 2),
                Recordings.has_audio.name: properties.get("has_audio"),
                Recordings.audio_rate.name: properties.get("audio_rate"),
                Recordings.audio_codec.name: properties.get("audio_codec"),
                Recordings.video_codec.name: properties.get("video_codec"),
                Recordings.keyframes.name: keyframes,
                Recordings.audio_duration.name: audio_duration,
            }
        )

    def _resolve_start(self, camera: str, stream_type: str, name_time: float) -> float:
        """The start of a segment, whose name leaves out the fraction of a second.

        Segments follow each other without a gap, so one whose name is less than
        a second before the end of the previous segment starts at that end.
        """
        ends = [self._last_end.get((camera, stream_type))]
        ends.append(
            Recordings.select(Recordings.end_time)
            .where(
                Recordings.camera == camera,
                Recordings.stream_type == stream_type,
                Recordings.start_time > name_time - MAX_SEGMENT_DURATION,
                Recordings.start_time < name_time,
            )
            .order_by(Recordings.start_time.desc())
            .limit(1)
            .scalar()
        )

        for end in ends:
            if end is not None and 0 <= end - name_time < 1:
                return float(end)

        return name_time

    def _store_rows(self, result: RecoveryResult) -> None:
        # the rows waited for their batch, so some files may be gone or listed
        lost = self._without_entry(row["path"] for row in self._rows)
        rows = [
            r for r in self._rows if r["path"] in lost and os.path.exists(r["path"])
        ]
        self._rows = []

        if rows:
            Recordings.insert_many(rows).on_conflict_ignore().execute()
            result.recovered += len(rows)

            # the media sync may have noted them as missing
            for row in rows:
                note_returned(
                    row["camera"],
                    row["stream_type"],
                    row["start_time"],
                    row["end_time"],
                )

    @staticmethod
    def _is_unchanged(folder_fd: int, name: str, before: os.stat_result) -> bool:
        """Whether the name still belongs to the file that was checked."""
        try:
            now = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False

        return (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) == (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )

    @staticmethod
    def _delete_damaged(
        folder_fd: int, name: str, path: str, size: int, result: RecoveryResult
    ) -> None:
        try:
            os.unlink(name, dir_fd=folder_fd)
        except OSError as e:
            logger.error(f"Unable to delete the damaged recording {path}: {e}")
            return

        result.deleted += 1
        logger.warning(f"Deleted the damaged recording {path} ({size} bytes)")

    @staticmethod
    def _leave(path: str, result: RecoveryResult) -> None:
        result.left += 1
        result.left_example = result.left_example or path
