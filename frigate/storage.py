"""Handle storage retention and usage."""

import logging
import shutil
import sqlite3
import threading
from collections.abc import Iterable
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import Any, cast

from peewee import SQL, Case, PeeweeException, fn

from frigate import notices
from frigate.config import FrigateConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import (
    RECORD_DIR,
    REPLAY_CAMERA_PREFIX,
    STREAM_TYPE_MAIN,
    STREAM_TYPE_SUB,
)
from frigate.db.rows import iterate_and_close
from frigate.models import Event, Recordings
from frigate.util.builtin import clear_and_unlink

logger = logging.getLogger(__name__)
bandwidth_equation = Recordings.segment_size / (
    Recordings.end_time - Recordings.start_time
)

MAX_CALCULATED_BANDWIDTH = 10000  # 10Gb/hr
BANDWIDTH_SAMPLE_TARGET = 50


# database failures that must never end the maintainer thread
DATABASE_ERRORS = (PeeweeException, sqlite3.Error)


class StorageMaintainer(threading.Thread):
    """Maintain frigates recording storage."""

    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        super().__init__(name="storage_maintainer")
        self.config = config
        self.stop_event = stop_event
        self.camera_storage_stats: dict[str, dict] = {}

        # read by stats; true while maintenance has to delete retained recordings
        self.retention_unmet = False
        self._notices_checked = False
        self.config_subscriber = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [CameraConfigUpdateEnum.record],
        )

    def _recording_stream_types(self, camera: str) -> tuple[str, ...]:
        """Return the stream types the camera is currently recording."""
        camera_config = self.config.cameras.get(camera)

        if (
            camera_config is None
            or not camera_config.enabled
            or not camera_config.record.enabled
        ):
            return ()

        if camera_config.record.sub.enabled:
            return (STREAM_TYPE_MAIN, STREAM_TYPE_SUB)

        return (STREAM_TYPE_MAIN,)

    def expected_hourly_bandwidth(self) -> float:
        """Return the MB/hr the cameras are expected to write.

        Only the streams a camera currently records are counted, so toggling
        recording or sub stream recording is reflected without waiting for the
        existing segments of a stopped stream to expire.
        """
        total = 0.0

        for camera, stats in self.camera_storage_stats.items():
            stream_bandwidths = stats.get("bandwidth_by_stream", {})
            total += sum(
                stream_bandwidths.get(stream_type, 0)
                for stream_type in self._recording_stream_types(camera)
            )

        return round(total, 2)

    def _recent_stream_bandwidth(
        self, camera: str, stream_type: str, window: int
    ) -> float | None:
        """Average MB/s over a stream's most recent rows, or None if no sample.

        Zero-size rows are excluded inside the projection, not the WHERE
        clause: a segment_size predicate baits the planner into the
        (camera, segment_size) index plus a full sort of the camera's
        history instead of the time-ordered index.
        """
        recent = (
            Recordings.select(
                Case(
                    None,
                    [(Recordings.segment_size > 0, bandwidth_equation)],
                    None,
                ).alias("bw")
            )
            .where(
                Recordings.camera == camera,
                Recordings.stream_type == stream_type,
            )
            .order_by(Recordings.start_time.desc())
            .limit(window)
            .alias("recent")
        )
        avg: float | None = Recordings.select(fn.AVG(SQL("bw"))).from_(recent).scalar()
        return avg

    def _stream_sample_count(self, camera: str, stream_type: str) -> int:
        """Count a stream's non-zero segments, stopping at the sample target."""
        count: int = (
            Recordings.select(Recordings.id)
            .where(
                Recordings.camera == camera,
                Recordings.stream_type == stream_type,
                Recordings.segment_size > 0,
            )
            .limit(BANDWIDTH_SAMPLE_TARGET)
            .count()
        )
        return count

    def _needs_refresh(self, camera: str) -> bool:
        """Return whether a stream the camera records still lacks samples.

        Counted per stream rather than per camera: a stream that starts
        recording later has no samples of its own yet, and a camera-wide count
        would report it settled on the strength of another stream's history.
        """
        return any(
            self._stream_sample_count(camera, stream_type) < BANDWIDTH_SAMPLE_TARGET
            for stream_type in self._recording_stream_types(camera)
        )

    def calculate_camera_bandwidth(self) -> None:
        """Calculate an average MB/hr for each camera."""
        for camera in list(self.config.cameras):
            # Skip replay cameras
            if camera.startswith(REPLAY_CAMERA_PREFIX):
                continue

            if not self.camera_storage_stats.get(camera, {}).get("needs_refresh", True):
                continue

            # calculate MB/hr from the last 100 segments of each stream
            # type and sum the rates; mixing streams would average small
            # sub segments against large main segments and underestimate
            # the true write rate
            bandwidth_by_stream: dict[str, float] = {}
            for stream_type in (STREAM_TYPE_MAIN, STREAM_TYPE_SUB):
                avg_bw = self._recent_stream_bandwidth(camera, stream_type, 100)
                if avg_bw is None:
                    # the recent window can be all zero-size ingest
                    # glitches; look further back before concluding
                    # the stream writes nothing
                    avg_bw = self._recent_stream_bandwidth(camera, stream_type, 1000)
                if avg_bw is not None:
                    bandwidth_by_stream[stream_type] = round(avg_bw * 3600, 2)

            bandwidth = round(sum(bandwidth_by_stream.values()), 2)

            if bandwidth > MAX_CALCULATED_BANDWIDTH:
                logger.warning(
                    f"{camera} has a bandwidth of {bandwidth} MB/hr which exceeds the expected maximum. This typically indicates an issue with the cameras recordings."
                )
                # scale each stream so the per stream values still sum to
                # the clamped total the UI displays alongside them
                scale = MAX_CALCULATED_BANDWIDTH / bandwidth
                bandwidth_by_stream = {
                    stream_type: round(value * scale, 2)
                    for stream_type, value in bandwidth_by_stream.items()
                }
                bandwidth = MAX_CALCULATED_BANDWIDTH

            self.camera_storage_stats[camera] = {
                "needs_refresh": self._needs_refresh(camera),
                "bandwidth": bandwidth,
                "bandwidth_by_stream": bandwidth_by_stream,
            }
            logger.debug(f"{camera} has a bandwidth of {bandwidth} MiB/hr.")

    def calculate_camera_usages(self) -> dict[str, dict]:
        """Calculate the storage usage of each camera."""
        usages: dict[str, dict] = {}

        for camera in list(self.config.cameras):
            # Skip replay cameras
            if camera.startswith(REPLAY_CAMERA_PREFIX):
                continue

            stream_usages = {
                row["stream_type"]: row["usage"] or 0
                for row in cast(
                    Iterable[dict[str, Any]],
                    Recordings.select(
                        Recordings.stream_type,
                        fn.SUM(Recordings.segment_size).alias("usage"),
                    )
                    .where(Recordings.camera == camera, Recordings.segment_size != 0)
                    .group_by(Recordings.stream_type)
                    .dicts(),
                )
            }
            stream_bandwidths = self.camera_storage_stats.get(camera, {}).get(
                "bandwidth_by_stream", {}
            )

            usages[camera] = {
                "usage": sum(stream_usages.values()),
                "bandwidth": self.camera_storage_stats.get(camera, {}).get(
                    "bandwidth", 0
                ),
                # only streams with segments on disk are reported, so a camera
                # keeps its sub entry until sub retention expires those segments.
                # bandwidth is null rather than 0 when the cache holds no sample
                # for the stream, since 0 would claim it writes nothing
                "streams": {
                    stream_type: {
                        "usage": stream_usages[stream_type],
                        "bandwidth": stream_bandwidths.get(stream_type),
                    }
                    for stream_type in (STREAM_TYPE_MAIN, STREAM_TYPE_SUB)
                    if stream_usages.get(stream_type)
                },
            }

        return usages

    def check_storage_needs_cleanup(self, free_mb: float | None = None) -> bool:
        """Return if storage needs cleanup."""
        # currently runs cleanup if less than 1 hour of space is left
        # disk_usage should not spin up disks
        hourly_bandwidth = self.expected_hourly_bandwidth()

        if free_mb is None:
            free_mb = round(shutil.disk_usage(RECORD_DIR).free / pow(2, 20), 1)

        logger.debug(
            f"Storage cleanup check: {hourly_bandwidth} hourly with remaining storage: {free_mb}."
        )
        return free_mb < float(hourly_bandwidth)

    def configured_retention_days(self) -> float:
        """The longest retention any recording camera asks of the disk.

        Continuous and motion retention keep every matching segment; alerts
        and detections keep the segments of their events. The disk must hold
        whichever of them runs longest, or video is deleted before its time.
        """
        days = [
            max(
                camera.record.continuous.days,
                camera.record.motion.days,
                camera.record.alerts.retain.days,
                camera.record.detections.retain.days,
            )
            for camera in self.config.cameras.values()
            if camera.record.enabled
        ]
        return max(
            days,
            default=max(
                self.config.record.continuous.days,
                self.config.record.motion.days,
                self.config.record.alerts.retain.days,
                self.config.record.detections.retain.days,
            ),
        )

    def _update_storage_notices(self, free_mb: float, hourly_bandwidth: float) -> None:
        """Raise or resolve the retention fit warning.

        The first tick resolves rows a previous run left behind, so a fixed
        disk goes quiet without waiting for the condition to repeat.
        """
        if not self._notices_checked:
            notices.resolve_kind("storage_space_low")
            notices.resolve_kind("storage_retention_short")
            self._notices_checked = True

        if hourly_bandwidth <= 0:
            # no rate sample yet, so hours and days of headroom are unknown
            return

        # the disk holds what is free plus the archive already on it: a disk
        # that rotates a small full archive is large enough, an empty small
        # disk is not
        used_mb = (
            Recordings.select(fn.SUM(Recordings.segment_size)).scalar() or 0
        )
        days_fit = (free_mb + used_mb) / hourly_bandwidth / 24
        days_configured = self.configured_retention_days()

        if days_fit < days_configured:
            notices.raise_notice(
                "storage_retention_short",
                params={
                    "days": round(days_fit, 1),
                    "configured": days_configured,
                },
            )
        else:
            notices.resolve_notice("storage_retention_short")

    def _update_space_low_notice(self, free_mb: float, hourly_bandwidth: float) -> None:
        """Raise the space warning only when cleanup cannot keep up.

        A full archive always dips below one hour of free space before its
        rotation, so the bare threshold would flap in normal use. The warning
        means the cleanup ran and still could not free an hour of recordings.
        """
        if self.retention_unmet and hourly_bandwidth > 0:
            notices.raise_notice(
                "storage_space_low",
                params={
                    "hours": round(max(free_mb / hourly_bandwidth, 0.1), 1),
                    "free": round(free_mb),
                },
            )
        else:
            notices.resolve_notice("storage_space_low")

    def reduce_storage_consumption(self) -> None:
        """Remove oldest hour of recordings."""
        logger.debug("Starting storage cleanup.")
        deleted_segments_size = 0
        hourly_bandwidth = self.expected_hourly_bandwidth()

        recordings = iterate_and_close(
            Recordings.select(
                Recordings.id,
                Recordings.camera,
                Recordings.start_time,
                Recordings.end_time,
                Recordings.segment_size,
                Recordings.path,
            )
            .order_by(Recordings.start_time.asc())
            .namedtuples()
        )

        deleted_recordings = []
        failed_deletes = 0
        delete_error: OSError | None = None
        for recording in recordings:
            # check if 1 hour of storage has been reclaimed
            if deleted_segments_size > hourly_bandwidth:
                break

            try:
                clear_and_unlink(Path(recording.path), missing_ok=False)
                deleted_recordings.append(recording)
                deleted_segments_size += recording.segment_size
            except FileNotFoundError:
                # this file was not found so we must assume no space was cleaned up
                pass
            except OSError as e:
                # skip it: ending the thread or stopping at the oldest file would
                # end every later cleanup too, and recording once the disk is full
                failed_deletes += 1
                delete_error = e

        # an open query would hide newer recordings from the next cleanup
        recordings.close()

        if delete_error is not None:
            logger.error(
                "Unable to delete %s recordings, last error: %s",
                failed_deletes,
                delete_error,
            )

        if deleted_segments_size < hourly_bandwidth:
            logger.error(
                f"Could not clear {hourly_bandwidth} MB, currently {deleted_segments_size:.2f} MB have been cleared."
            )
            self.retention_unmet = True
        else:
            logger.info(f"Cleaned up {deleted_segments_size:.2f} MB of recordings")
            self.retention_unmet = False

        logger.debug(f"Expiring {len(deleted_recordings)} recordings")
        # delete up to 100,000 at a time
        max_deletes = 100000

        # Update has_clip for events that overlap with deleted recordings
        if deleted_recordings:
            # Group deleted recordings by camera
            camera_recordings = {}
            for recording in deleted_recordings:
                if recording.camera not in camera_recordings:
                    camera_recordings[recording.camera] = {
                        "min_start": recording.start_time,
                        "max_end": recording.end_time,
                    }
                else:
                    camera_recordings[recording.camera]["min_start"] = min(
                        camera_recordings[recording.camera]["min_start"],
                        recording.start_time,
                    )
                    camera_recordings[recording.camera]["max_end"] = max(
                        camera_recordings[recording.camera]["max_end"],
                        recording.end_time,
                    )

            # Find all events that overlap with deleted recordings time range per camera
            events_to_update = []
            for camera, time_range in camera_recordings.items():
                overlapping_events = Event.select(Event.id).where(
                    Event.camera == camera,
                    Event.has_clip == True,
                    Event.start_time < time_range["max_end"],
                    Event.end_time > time_range["min_start"],
                )

                for event in overlapping_events:
                    events_to_update.append(event.id)

            # Update has_clip to False for overlapping events
            if events_to_update:
                try:
                    for i in range(0, len(events_to_update), max_deletes):
                        batch = events_to_update[i : i + max_deletes]
                        Event.update(has_clip=False).where(Event.id << batch).execute()
                    logger.debug(
                        f"Updated has_clip to False for {len(events_to_update)} events"
                    )
                except DATABASE_ERRORS as e:
                    logger.error(f"Unable to update events of deleted recordings: {e}")

        deleted_recordings_list = [r.id for r in deleted_recordings]
        try:
            for i in range(0, len(deleted_recordings_list), max_deletes):
                Recordings.delete().where(
                    Recordings.id << deleted_recordings_list[i : i + max_deletes]
                ).execute()
        except DATABASE_ERRORS as e:
            # the files are gone; a database that refuses the delete must not
            # kill the maintainer thread. the rows are revisited next cycle:
            # their files are already missing, so they cost one pass each
            logger.error(f"Unable to remove deleted recordings from the database: {e}")

    def run(self) -> None:
        """Check every 5 minutes if storage needs to be cleaned up."""
        if self.config.safe_mode:
            logger.info("Safe mode enabled, skipping storage maintenance")
            self.config_subscriber.stop()
            return

        self.calculate_camera_bandwidth()
        while not self.stop_event.wait(300):
            self._maintain_once()

        self.config_subscriber.stop()
        logger.info("Exiting storage maintainer...")

    def _maintain_once(self) -> None:
        updated_topics = self.config_subscriber.check_for_updates()

        for camera in updated_topics.get(CameraConfigUpdateEnum.record.name, []):
            if camera in self.camera_storage_stats:
                self.camera_storage_stats[camera]["needs_refresh"] = True

        if not self.camera_storage_stats or True in [
            r["needs_refresh"] for r in self.camera_storage_stats.values()
        ]:
            self.calculate_camera_bandwidth()
            logger.debug(f"Default camera bandwidths: {self.camera_storage_stats}.")

        hourly_bandwidth = self.expected_hourly_bandwidth()

        try:
            free_mb = round(shutil.disk_usage(RECORD_DIR).free / pow(2, 20), 1)
        except (FileNotFoundError, OSError):
            # without the recordings directory there is nothing to write to
            free_mb = 0.0

        self._update_storage_notices(free_mb, hourly_bandwidth)

        if self.check_storage_needs_cleanup(free_mb):
            logger.info(
                "Less than 1 hour of recording space left, running storage maintenance..."
            )
            self.reduce_storage_consumption()
        else:
            self.retention_unmet = False

        self._update_space_low_notice(free_mb, hourly_bandwidth)
