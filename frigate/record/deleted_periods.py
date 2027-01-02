"""Remember which video was deleted before its retention ended, and why.

Without this nobody can tell a camera that was offline from video that was
deleted because the disk was full. The note is a convenience, so whoever deletes
video never waits for it and never fails because of it: note_deleted only
touches memory, and one thread of its own writes to the database. A crash can
lose the notes of the last seconds.

A period says that the video recorded in it was deleted, not that there was
video at every moment of it.
"""

import logging
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, cast

from frigate.config import CameraConfig, FrigateConfig
from frigate.config.camera.record import RecordConfig, RetainModeEnum
from frigate.const import STREAM_TYPE_SUB
from frigate.models import DeletedPeriod, ReviewSegment
from frigate.review.types import SeverityEnum

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86400

# Deleted segments closer than this share a period. Recording by motion leaves
# many short gaps, and one row for each segment would be far too many
MERGE_GAP = 3600  # seconds

# Missing files can come back with their disk, and then exactly their part of a
# period must go. So these only share a period when nothing lies between them
MISSING_MERGE_GAP = 5  # seconds

# rows kept for one camera, stream, and reason; the oldest go first
MAX_PERIODS = 500
MAX_MISSING_PERIODS = 5000

# a recording that comes back can start up to a second earlier than before,
# because the name of its file has no fraction of a second
RETURN_TOLERANCE = 1  # seconds

FLUSH_DELAY = 5  # seconds, collects the segments of one cleanup
RETRY_DELAY = 60  # seconds, after the database refused
PRUNE_INTERVAL = 3600  # seconds
STOP_TIMEOUT = 5  # seconds


class DeletionReason(StrEnum):
    """Why video was deleted before its retention ended."""

    # less than one hour of space was left
    disk_full = "disk_full"
    # the same, while something other than recordings keeps filling the disk
    disk_filled_by_others = "disk_filled_by_others"
    # an administrator deleted it
    administrator = "administrator"
    # the files were gone when the media sync looked for them, for example
    # because something deleted them outside the program or the disk was
    # replaced; only files that disappeared before their retention ended
    files_missing = "files_missing"


@dataclass
class _Period:
    start: float
    end: float
    deleted_at: float
    # rows of the database that this period replaces
    ids: list[int] = field(default_factory=list)
    changed: bool = False


# camera, stream type, reason
_Key = tuple[str, str, str]


def _limits(reason: str) -> tuple[float, int]:
    """Largest gap inside a period, and the number of periods to keep."""
    if reason == DeletionReason.files_missing:
        return MISSING_MERGE_GAP, MAX_MISSING_PERIODS

    return MERGE_GAP, MAX_PERIODS


def _merge(periods: Iterable[_Period], gap: float) -> list[_Period]:
    """Join periods that overlap or lie close together, oldest first."""
    merged: list[_Period] = []

    for period in sorted(periods, key=lambda p: p.start):
        last = merged[-1] if merged else None

        if last is None or period.start - last.end > gap:
            merged.append(
                _Period(
                    period.start,
                    period.end,
                    period.deleted_at,
                    list(period.ids),
                    not period.ids,
                )
            )
            continue

        # a repeated note of the same video changes nothing worth a write
        if not period.ids and period.end <= last.end and last.ids:
            continue

        last.end = max(last.end, period.end)
        last.deleted_at = max(last.deleted_at, period.deleted_at)
        last.ids.extend(period.ids)
        last.changed = True

    return merged


def _cut(periods: list[_Period], returned: list[_Period]) -> list[_Period]:
    """Take the parts out of the periods whose video is there again."""
    spans = _merge(returned, MISSING_MERGE_GAP)
    left = []
    first = 0

    for period in periods:
        # both lists are sorted
        while (
            first < len(spans) and spans[first].end + RETURN_TOLERANCE <= period.start
        ):
            first += 1

        pieces = []
        start = period.start

        for span in spans[first:]:
            if span.start - RETURN_TOLERANCE >= period.end:
                break

            pieces.append((start, span.start - RETURN_TOLERANCE))
            start = span.end + RETURN_TOLERANCE

        if not pieces:
            left.append(period)
            continue

        pieces.append((start, period.end))
        # what remains next to a returned segment is only the tolerance
        kept = [(a, b) for a, b in pieces if b - a > MISSING_MERGE_GAP]
        ids = period.ids

        for start, end in kept or [(period.start, period.start)]:
            left.append(_Period(start, end, period.deleted_at, ids, True))
            ids = []

    return left


class DeletedPeriodRecorder(threading.Thread):
    """Merges notes of deleted video in memory and writes them to the database."""

    def __init__(self, config: FrigateConfig) -> None:
        super().__init__(name="deleted_periods", daemon=True)
        self.config = config
        self._lock = threading.Lock()
        self._pending: dict[_Key, list[_Period]] = {}
        # recordings that are there again, for the same keys
        self._returned: dict[_Key, list[_Period]] = {}
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._failed = False

    def note(
        self,
        reason: DeletionReason,
        camera: str,
        stream_type: str,
        start: float,
        end: float,
    ) -> None:
        """Remember one deleted segment. Only touches memory."""
        self._add(self._pending, (camera, stream_type, str(reason)), start, end)

    def note_returned(
        self, camera: str, stream_type: str, start: float, end: float
    ) -> None:
        """Remember that a missing segment is there again. Only touches memory."""
        key = (camera, stream_type, str(DeletionReason.files_missing))
        self._add(self._returned, key, start, end)

    def _add(
        self, notes: dict[_Key, list[_Period]], key: _Key, start: float, end: float
    ) -> None:
        now = time.time()
        gap, _ = _limits(key[2])

        with self._lock:
            periods = notes.setdefault(key, [])
            last = periods[-1] if periods else None

            if last is not None and start - last.end <= gap and last.start - end <= gap:
                last.start = min(last.start, start)
                last.end = max(last.end, end)
                last.deleted_at = now
            else:
                periods.append(_Period(start, end, now))
                self._limit(key, periods)

        self._wake.set()

    @staticmethod
    def _limit(key: _Key, periods: list[_Period]) -> None:
        """Keep the notes small while the database cannot take them."""
        gap, most = _limits(key[2])

        if len(periods) > most:
            periods[:] = _merge(periods, gap)[-most // 2 :]

    def run(self) -> None:
        """Write notes shortly after they arrive, and drop old ones hourly."""
        next_prune = time.monotonic()

        while not self._stopping.is_set():
            if time.monotonic() >= next_prune:
                self._guard(self._prune)
                next_prune = time.monotonic() + PRUNE_INTERVAL

            if not self._wake.wait(max(0.0, next_prune - time.monotonic())):
                continue

            self._stopping.wait(RETRY_DELAY if self._failed else FLUSH_DELAY)

            if not self._stopping.is_set():
                self.flush()

        self.flush()

    def stop(self) -> None:
        """Write what is left, but do not hold up the shutdown for long."""
        self._stopping.set()
        self._wake.set()

        if self.is_alive():
            self.join(timeout=STOP_TIMEOUT)

    def flush(self) -> None:
        """Write all notes; those that could not be written are kept."""
        self._wake.clear()

        with self._lock:
            taken, self._pending = self._pending, {}
            returned, self._returned = self._returned, {}

        for key in taken.keys() | returned.keys():
            periods, back = taken.get(key, []), returned.get(key, [])

            if self._guard(self._write, key, periods, back):
                continue

            with self._lock:
                for notes, old in ((self._pending, periods), (self._returned, back)):
                    if old:
                        kept = old + notes.get(key, [])
                        self._limit(key, kept)
                        notes[key] = kept

            self._wake.set()

    def _guard(self, action: Any, *args: Any) -> bool:
        """Run a database action, and report only the first of its failures."""
        try:
            action(*args)
        except Exception as e:
            if not self._failed:
                logger.warning("Unable to remember deleted recordings: %r", e)

            self._failed = True
            return False

        self._failed = False
        return True

    @staticmethod
    def _write(key: _Key, periods: list[_Period], returned: list[_Period]) -> None:
        """Merge notes into the rows of one camera, stream, and reason.

        The queue database has no transactions. A row is extended before the
        rows it replaces are deleted, so an interruption leaves an overlap that
        the next merge removes, never a hole. For the same reason the pieces of
        a period that was cut are stored before it is shortened.
        """
        camera, stream_type, reason = key
        gap, most = _limits(reason)
        rows = cast(
            list[tuple[int, float, float, float]],
            list(
                DeletedPeriod.select(
                    DeletedPeriod.id,
                    DeletedPeriod.start_time,
                    DeletedPeriod.end_time,
                    DeletedPeriod.deleted_at,
                )
                .where(
                    DeletedPeriod.camera == camera,
                    DeletedPeriod.stream_type == stream_type,
                    DeletedPeriod.reason == reason,
                )
                .tuples()
            ),
        )
        merged = _merge(
            [_Period(start, end, at, [row_id]) for row_id, start, end, at in rows]
            + periods,
            gap,
        )

        if returned:
            # an empty period is one whose video is all there again
            cut = _cut(merged, returned)
            gone = [p for p in cut if p.end <= p.start]
            merged = [p for p in cut if p.end > p.start]
        else:
            gone = []

        obsolete = [row_id for period in merged for row_id in period.ids[1:]]
        obsolete += [row_id for period in merged[:-most] for row_id in period.ids[:1]]
        obsolete += [row_id for period in gone for row_id in period.ids]

        for period in sorted(merged[-most:], key=lambda p: bool(p.ids)):
            if not period.changed:
                continue

            values = {
                "camera": camera,
                "stream_type": stream_type,
                "reason": reason,
                "start_time": period.start,
                "end_time": period.end,
                "deleted_at": period.deleted_at,
            }

            if period.ids:
                DeletedPeriod.update(values).where(
                    DeletedPeriod.id == period.ids[0]
                ).execute()
            else:
                DeletedPeriod.insert(values).execute()

        if obsolete:
            DeletedPeriod.delete().where(DeletedPeriod.id << obsolete).execute()

    def _prune(self) -> None:
        """Forget periods whose video would be gone by now in any case."""
        now = time.time()
        rows = cast(
            list[tuple[int, str, str, float, float]],
            list(
                DeletedPeriod.select(
                    DeletedPeriod.id,
                    DeletedPeriod.camera,
                    DeletedPeriod.stream_type,
                    DeletedPeriod.start_time,
                    DeletedPeriod.end_time,
                ).tuples()
            ),
        )
        expired = []

        for row_id, camera, stream_type, start, end in rows:
            camera_config = self.config.cameras.get(camera)
            record = camera_config.record if camera_config else self.config.record
            horizon = now - _longest_days(record, stream_type) * SECONDS_PER_DAY

            if end < horizon:
                expired.append(row_id)
            elif start < horizon - SECONDS_PER_DAY:
                # a disk that is always full extends one period forever
                DeletedPeriod.update(start_time=horizon).where(
                    DeletedPeriod.id == row_id
                ).execute()

        if expired:
            DeletedPeriod.delete().where(DeletedPeriod.id << expired).execute()


def _longest_days(record: RecordConfig, stream_type: str) -> float:
    """Days after which retention has deleted every segment of a stream."""
    if stream_type == STREAM_TYPE_SUB:
        days = (
            record.sub.continuous.days,
            record.sub.motion.days,
            record.sub.alerts.days,
            record.sub.detections.days,
        )
    else:
        days = (
            record.continuous.days,
            record.motion.days,
            record.alerts.retain.days,
            record.detections.retain.days,
        )

    return max(1, *days)


def _expired_since(camera: CameraConfig, recording: Any, now: float) -> float:
    """Seconds since retention stopped keeping a recording that has no event."""
    record = camera.record

    if recording.motion is None and recording.objects is None:
        # taken back by recover.py: nobody knows what it shows, so it is kept as
        # long as any recording of the stream
        longest = _longest_days(record, recording.stream_type)
        return float(now - longest * SECONDS_PER_DAY - recording.end_time)

    if recording.stream_type == STREAM_TYPE_SUB:
        continuous, motion = record.sub.continuous.days, record.sub.motion.days
    else:
        continuous, motion = record.continuous.days, record.motion.days

    # the same choice as in RecordingCleanup
    is_still = recording.motion == 0 and recording.dBFS == 0
    days = continuous if is_still else max(continuous, motion)
    return float(now - days * SECONDS_PER_DAY - recording.end_time)


def _removal_delay(record: RecordConfig) -> float:
    """Seconds an expired segment may wait for the next run of the retention."""
    return 2 * record.expire_interval * 60


def is_deleted_early(camera: CameraConfig, recording: Any, now: float) -> bool:
    """Whether retention still wanted to keep a recording that is on the disk.

    Retention removes expired segments once per expire_interval, so one that is
    still there long after a limit was kept on purpose, for motion or an event.
    Only one that passed a limit a short time ago may be waiting for its removal.
    Past the longest limit there is no purpose left.
    """
    expired_since = _expired_since(camera, recording, now)

    if expired_since <= 0:
        return True

    longest = _longest_days(camera.record, recording.stream_type) * SECONDS_PER_DAY
    return bool(
        expired_since > _removal_delay(camera.record)
        and recording.end_time >= now - longest
    )


def _is_kept_for_event(camera: CameraConfig, recording: Any, now: float) -> bool:
    """Whether a review item keeps a recording, as in RecordingCleanup."""
    record = camera.record

    if recording.stream_type == STREAM_TYPE_SUB:
        alerts = record.sub.alerts.days, record.sub.alerts.mode
        detections = record.sub.detections.days, record.sub.detections.mode
    else:
        alerts = record.alerts.retain.days, record.alerts.retain.mode
        detections = record.detections.retain.days, record.detections.retain.mode

    for severity, (days, mode) in (
        (SeverityEnum.alert, alerts),
        (SeverityEnum.detection, detections),
    ):
        if mode == RetainModeEnum.active_objects and recording.objects == 0:
            continue

        if (
            mode == RetainModeEnum.motion
            and recording.motion == 0
            and recording.objects == 0
            and recording.dBFS == 0
        ):
            continue

        reaches_from = recording.end_time + record.get_review_pre_capture(severity)
        reaches_to = recording.start_time - record.get_review_post_capture(severity)

        if (
            ReviewSegment.select()
            .where(
                ReviewSegment.camera == recording.camera,
                ReviewSegment.severity == severity.value,
                ReviewSegment.start_time <= reaches_from,
                ReviewSegment.end_time.is_null()
                | (
                    (ReviewSegment.end_time >= reaches_to)
                    & (ReviewSegment.end_time >= now - days * SECONDS_PER_DAY)
                ),
            )
            .exists()
        ):
            return True

    return False


def note_if_deleted_early(
    reason: DeletionReason, cameras: Mapping[str, CameraConfig], recording: Any
) -> None:
    """Remember a deleted recording if retention still wanted it. Never raises.

    Looks for a review item when nothing else tells whether a segment was only
    waiting for its removal. So it is not for the cleanup of a full disk, and
    review items must be deleted after their recordings.
    """
    if _recorder is None:
        return

    camera = cameras.get(recording.camera)

    if camera is None:
        return

    try:
        now = time.time()
        is_waiting = (
            0 < _expired_since(camera, recording, now) <= _removal_delay(camera.record)
        )

        if is_deleted_early(camera, recording, now) or (
            is_waiting and _is_kept_for_event(camera, recording, now)
        ):
            note_deleted(
                reason,
                recording.camera,
                recording.stream_type,
                recording.start_time,
                recording.end_time,
            )
    except Exception:
        logger.exception("Unable to tell whether a recording was deleted early")


_recorder: DeletedPeriodRecorder | None = None


def install_recorder(recorder: DeletedPeriodRecorder | None) -> None:
    """Set the recorder of the main process, where all video is deleted."""
    global _recorder
    _recorder = recorder


def note_deleted(
    reason: DeletionReason,
    camera: str,
    stream_type: str,
    start: float,
    end: float,
) -> None:
    """Remember that a segment was deleted early. Never waits, never raises."""
    if _recorder is None:
        return

    try:
        _recorder.note(reason, camera, stream_type, start, end)
    except Exception:
        logger.exception("Unable to note a deleted recording")


def note_returned(camera: str, stream_type: str, start: float, end: float) -> None:
    """Forget that a segment was missing, its file is there again.

    For whoever lists a file again, for example after its disk was away for a
    while. Never waits, never raises.
    """
    if _recorder is None:
        return

    try:
        _recorder.note_returned(camera, stream_type, start, end)
    except Exception:
        logger.exception("Unable to note a recording that is there again")
