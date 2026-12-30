"""Estimate how much disk the configured retention needs."""

from collections.abc import Iterable
from typing import cast

from peewee import Case, fn

from frigate.config import CameraConfig, RetainModeEnum
from frigate.const import STREAM_TYPE_SUB
from frigate.models import Recordings, ReviewSegment
from frigate.review.types import SeverityEnum

SECONDS_PER_DAY = 86400

# recent days that are measured; a week holds both working days and days off
SAMPLE_DAYS = 7

# days of recordings needed before the estimate says anything. Continuous video
# has a steady rate, motion and events differ a lot between days
MIN_CONTINUOUS_SAMPLE_DAYS = 1.0
MIN_ACTIVITY_SAMPLE_DAYS = 3.0

# enough when the cleanup already had to delete video before its time
MIN_PROVEN_SAMPLE_DAYS = 1 / 24


class StreamRetention:
    """Retention days of one recorded stream of a camera."""

    def __init__(self, camera: CameraConfig, stream_type: str) -> None:
        record = camera.record

        if stream_type == STREAM_TYPE_SUB:
            self.continuous = record.sub.continuous.days
            self.motion = record.sub.motion.days
            alerts, detections = record.sub.alerts, record.sub.detections
        else:
            self.continuous = record.continuous.days
            self.motion = record.motion.days
            alerts, detections = record.alerts.retain, record.detections.retain

        self.events = {
            "alert": (alerts.days, alerts.mode),
            "detection": (detections.days, detections.mode),
        }

    @property
    def certain_days(self) -> float:
        """Days for which every stored segment has to stay on the disk.

        Older recordings are thinned out by retention, so only this period
        shows how much the stream writes.
        """
        if self.continuous > 0:
            return self.continuous

        if self.motion > 0:
            return self.motion

        return min((days for days, _ in self.events.values() if days > 0), default=0)


def _merged_seconds(
    intervals: Iterable[tuple[float, float]], begin: float, end: float
) -> float:
    """Length covered by the intervals between begin and end, counted once."""
    total = 0.0
    covered_until = begin

    for start, stop in sorted(intervals):
        start = max(start, covered_until)
        stop = min(stop, end)

        if stop > start:
            total += stop - start
            covered_until = stop

    return total


def estimate_stream_mb(
    camera: CameraConfig, stream_type: str, now: float, proven_short: bool = False
) -> float | None:
    """MB a stream occupies once its retention is filled, or None if unknown.

    Each kind of retention is weighted with its real share of the stream's
    recent recordings: alerts kept for 30 days are usually a small part of the
    video, and counting all video for 30 days would warn nearly everyone.
    """
    retention = StreamRetention(camera, stream_type)
    certain_days = retention.certain_days

    if certain_days <= 0:
        return None

    stream = (Recordings.camera == camera.name, Recordings.stream_type == stream_type)
    begin = now - min(SAMPLE_DAYS, certain_days) * SECONDS_PER_DAY
    oldest = (
        Recordings.select(fn.MIN(Recordings.start_time))
        .where(*stream, Recordings.start_time >= begin)
        .scalar()
    )

    if oldest is None:
        return None

    # a camera that recorded before the period has data for all of it, even if
    # it was off at the start
    recorded_before = (
        Recordings.select(Recordings.id)
        .where(*stream, Recordings.start_time < begin)
        .limit(1)
        .scalar()
    )
    if recorded_before is None:
        begin = oldest

    sample_days = (now - begin) / SECONDS_PER_DAY

    if proven_short:
        min_days = MIN_PROVEN_SAMPLE_DAYS
    elif retention.continuous > 0:
        min_days = MIN_CONTINUOUS_SAMPLE_DAYS
    else:
        min_days = MIN_ACTIVITY_SAMPLE_DAYS

    # shorter retention never offers a longer sample; the last segments are
    # still on their way to the database
    if sample_days < min(min_days, certain_days) * 0.98:
        return None

    size = Recordings.segment_size
    has_motion = (Recordings.motion > 0) | (Recordings.dBFS != 0)
    has_objects = Recordings.objects > 0
    row = (
        Recordings.select(
            fn.SUM(size),
            fn.SUM(Case(None, [(has_motion, size)], 0)),
            fn.SUM(Case(None, [(has_objects, size)], 0)),
            fn.SUM(Recordings.duration),
        )
        .where(*stream, Recordings.start_time >= begin)
        .scalar(as_tuple=True)
    )
    all_mb, motion_mb, objects_mb, seconds = (float(value or 0) for value in row)

    if all_mb <= 0 or seconds <= 0:
        return None

    base_days = max(retention.continuous, retention.motion)
    needed = all_mb * retention.continuous
    activity = motion_mb * (base_days - retention.continuous)

    kept_by_mode = {
        RetainModeEnum.all: all_mb,
        RetainModeEnum.motion: min(all_mb, motion_mb + objects_mb),
        RetainModeEnum.active_objects: objects_mb,
    }
    intervals: dict[str, list[tuple[float, float]]] = {"alert": [], "detection": []}
    reviews = cast(
        Iterable[tuple[str, float, float | None]],
        ReviewSegment.select(
            ReviewSegment.severity, ReviewSegment.start_time, ReviewSegment.end_time
        )
        .where(
            ReviewSegment.camera == camera.name,
            (ReviewSegment.end_time >= begin) | ReviewSegment.end_time.is_null(),
        )
        .tuples(),
    )
    for severity, start, end in reviews:
        if severity in intervals:
            intervals[severity].append(
                (
                    start
                    - camera.record.get_review_pre_capture(SeverityEnum(severity)),
                    (end or now)
                    + camera.record.get_review_post_capture(SeverityEnum(severity)),
                )
            )

    def event_mb(*severities: str) -> float:
        covered = _merged_seconds(
            (i for severity in severities for i in intervals[severity]), begin, now
        )
        limit = max(kept_by_mode[retention.events[s][1]] for s in severities)
        return min(all_mb / seconds * covered, limit)

    # both kinds of events share video, so while both are kept it counts once
    shorter, longer = sorted(retention.events, key=lambda s: retention.events[s][0])
    shorter_days = max(retention.events[shorter][0], base_days)
    longer_days = max(retention.events[longer][0], shorter_days)
    activity += event_mb(shorter, longer) * (shorter_days - base_days)
    activity += event_mb(longer) * (longer_days - shorter_days)

    # a day of continuous video says little about the days with motion
    if (
        proven_short
        or sample_days >= min(MIN_ACTIVITY_SAMPLE_DAYS, certain_days) * 0.98
    ):
        needed += activity

    return needed / sample_days
