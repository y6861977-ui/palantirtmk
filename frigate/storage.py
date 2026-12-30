"""Handle storage retention and usage."""

import logging
import shutil
import threading
import time
from collections.abc import Iterable
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import Any, cast

from peewee import SQL, Case, fn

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
from frigate.record.deleted_periods import (
    DeletionReason,
    is_deleted_early,
    note_deleted,
)
from frigate.util.builtin import clear_and_unlink

logger = logging.getLogger(__name__)
bandwidth_equation = Recordings.segment_size / (
    Recordings.end_time - Recordings.start_time
)

MAX_CALCULATED_BANDWIDTH = 10000  # 10Gb/hr
BANDWIDTH_SAMPLE_TARGET = 50

MAINTENANCE_INTERVAL = 300  # seconds between regular maintenance runs
SPACE_CHECK_INTERVAL = 10  # seconds between checks for a nearly full disk

# Regular runs keep an hour free, so an early cleanup means that something other
# than recording fills the disk. Without a limit it could use up the archive
EARLY_CLEANUP_LIMIT = 4
EARLY_CLEANUP_WINDOW = 3600  # seconds


class StorageMaintainer(threading.Thread):
    """Maintain frigates recording storage."""

    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        super().__init__(name="storage_maintainer")
        self.config = config
        self.stop_event = stop_event
        self.camera_storage_stats: dict[str, dict] = {}

        # read by stats; true while maintenance has to delete retained recordings
        self.retention_unmet = False

        # when the latest early cleanups ran, and whether they hit the limit
        self.early_cleanups: list[float] = []
        self.early_cleanups_paused = False
        self.config_subscriber = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [CameraConfigUpdateEnum.record],
        )

    def _recording_stream_types(self, camera: str) -> tuple[str, ...]:
        """Return the stream types the camera is currently recording."""
        camera_config = self.config.cameras.get(camera)

        if camera_config is None or not camera_config.record.enabled:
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

    def check_storage_needs_cleanup(self) -> bool:
        """Return if storage needs cleanup."""
        # currently runs cleanup if less than 1 hour of space is left
        # disk_usage should not spin up disks
        hourly_bandwidth = self.expected_hourly_bandwidth()
        remaining_storage = round(shutil.disk_usage(RECORD_DIR).free / pow(2, 20), 1)
        logger.debug(
            f"Storage cleanup check: {hourly_bandwidth} hourly with remaining storage: {remaining_storage}."
        )
        return remaining_storage < float(hourly_bandwidth)

    def reduce_storage_consumption(self) -> None:
        """Remove oldest hour of recordings."""
        logger.debug("Starting storage cleanup.")
        deleted_segments_size = 0
        hourly_bandwidth = self.expected_hourly_bandwidth()

        recordings = iterate_and_close(
            Recordings.select(
                Recordings.id,
                Recordings.camera,
                Recordings.stream_type,
                Recordings.start_time,
                Recordings.end_time,
                Recordings.segment_size,
                Recordings.path,
                Recordings.motion,
                Recordings.dBFS,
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
                "Unable to delete %s recordings, last error: %r",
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

        try:
            self._note_early_deletions(deleted_recordings)
        except Exception:
            # an explanation for users is not worth a failed cleanup
            logger.exception("Unable to note early deletions")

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
                for i in range(0, len(events_to_update), max_deletes):
                    batch = events_to_update[i : i + max_deletes]
                    Event.update(has_clip=False).where(Event.id << batch).execute()
                logger.debug(
                    f"Updated has_clip to False for {len(events_to_update)} events"
                )

        deleted_recordings_list = [r.id for r in deleted_recordings]
        for i in range(0, len(deleted_recordings_list), max_deletes):
            Recordings.delete().where(
                Recordings.id << deleted_recordings_list[i : i + max_deletes]
            ).execute()

    def _note_early_deletions(self, recordings: list[Any]) -> None:
        """Remember the deleted recordings that retention still wanted to keep."""
        now = time.time()
        others_fill_disk = (
            self.early_cleanups_paused
            and self.early_cleanups[-1] > time.monotonic() - EARLY_CLEANUP_WINDOW
        )
        reason = (
            DeletionReason.disk_filled_by_others
            if others_fill_disk
            else DeletionReason.disk_full
        )

        for recording in recordings:
            camera = self.config.cameras.get(recording.camera)

            if camera is not None and is_deleted_early(camera, recording, now):
                note_deleted(
                    reason,
                    recording.camera,
                    recording.stream_type,
                    recording.start_time,
                    recording.end_time,
                )

    def run(self) -> None:
        """Clean up storage every 5 minutes, or at once if the disk is nearly full."""
        if self.config.safe_mode:
            logger.info("Safe mode enabled, skipping storage maintenance")
            self.config_subscriber.stop()
            return

        self.calculate_camera_bandwidth()
        next_run = time.monotonic() + MAINTENANCE_INTERVAL
        cleanup_fell_short = False

        while True:
            nearly_full = self._is_nearly_full()

            # a cleanup that did not help is not repeated early: the disk may
            # hold nothing to delete, or may not free what is deleted (snapshots)
            if not nearly_full:
                cleanup_fell_short = False

            run_early = (
                nearly_full and not cleanup_fell_short and self._early_cleanup_allowed()
            )

            if run_early or time.monotonic() >= next_run:
                if run_early:
                    logger.warning("Less than 5 minutes of recording space left")
                    self.early_cleanups.append(time.monotonic())

                self._maintain_once()
                next_run = time.monotonic() + MAINTENANCE_INTERVAL
                still_full = self._is_nearly_full()

                if still_full and not cleanup_fell_short:
                    logger.error(
                        "Recording disk is still nearly full after cleanup, "
                        "trying again every 5 minutes"
                    )

                cleanup_fell_short = still_full

            if self.stop_event.wait(SPACE_CHECK_INTERVAL):
                break

        self.config_subscriber.stop()
        logger.info("Exiting storage maintainer...")

    def _early_cleanup_allowed(self) -> bool:
        """Return if another early cleanup may run, and report the first refusal.

        Once the limit is reached, only the regular runs clean up until the
        whole window has passed without an early cleanup.
        """
        window_start = time.monotonic() - EARLY_CLEANUP_WINDOW

        if self.early_cleanups_paused:
            if self.early_cleanups[-1] > window_start:
                return False

            self.early_cleanups_paused = False

        self.early_cleanups = [t for t in self.early_cleanups if t > window_start]

        if len(self.early_cleanups) < EARLY_CLEANUP_LIMIT:
            return True

        self.early_cleanups_paused = True
        self._report_disk_filled_by_others()
        return False

    def _report_disk_filled_by_others(self) -> None:
        """Tell the admin that something other than recordings fills the disk."""
        # answered from the index on camera and segment_size
        recordings_mb = Recordings.select(fn.SUM(Recordings.segment_size)).scalar() or 0

        try:
            used_mb = shutil.disk_usage(RECORD_DIR).used / pow(2, 20)
        except OSError:
            used_mb = 0

        params = {
            "recordings_gb": round(recordings_mb / 1024, 1),
            "used_gb": round(used_mb / 1024, 1),
        }
        logger.error(
            "Something other than recordings is filling the recordings disk: "
            "%(used_gb)s GB are used, but only %(recordings_gb)s GB are recordings. "
            "To protect older video, space is now freed only every 5 minutes for "
            "about an hour, and recording can have gaps. Remove the other files or "
            "stop the program that writes them",
            params,
        )

    def _is_nearly_full(self) -> bool:
        """Return if less than 5 minutes of recording space is left.

        Runs every few seconds, so it only uses the bandwidth already measured
        and never queries the database.
        """
        try:
            free = shutil.disk_usage(RECORD_DIR).free / pow(2, 20)
        except OSError:
            return False

        return free < self.expected_hourly_bandwidth() * MAINTENANCE_INTERVAL / 3600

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

        if self.check_storage_needs_cleanup():
            logger.info(
                "Less than 1 hour of recording space left, running storage maintenance..."
            )
            self.reduce_storage_consumption()
        else:
            self.retention_unmet = False
