"""Tell whether recordings land on their own disk or on the system disk."""

import logging
import os
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import cast

from peewee import PeeweeException

from frigate.const import CONFIG_DIR, RECORD_DIR
from frigate.models import Recordings

logger = logging.getLogger(__name__)

# exists while recordings are kept on a disk of their own. It is in the config
# directory because it has to be readable while that disk is missing
SEPARATE_DISK_MARKER = os.path.join(CONFIG_DIR, ".recordings_on_separate_disk")

# oldest recordings whose files are looked up at startup
STARTUP_SAMPLE = 20


class RecordingDisk:
    """Notices when the disk for recordings is missing.

    Without its disk RECORD_DIR is an ordinary folder on the system disk, where
    recording goes on without any error until the system disk is full.

    The system disk is the filesystem of / or of the config directory, so a
    missing disk stays unnoticed if RECORD_DIR falls back to a third one.
    """

    def __init__(self) -> None:
        # whether recordings belong on a separate disk, None until it is known
        self._separate: bool | None = None

    def is_missing(self) -> bool:
        """Whether recordings belong on a separate disk that is not there."""
        try:
            device = os.stat(RECORD_DIR).st_dev
        except OSError:
            return False

        if device not in self._system_devices():
            if not self._separate:
                self._separate = True
                self._write_marker()

            return False

        if self._separate is None:
            self._separate = self._was_separate()

        return bool(self._separate)

    @staticmethod
    def _system_devices() -> set[int]:
        devices = set()

        for path in ("/", CONFIG_DIR):
            try:
                devices.add(os.stat(path).st_dev)
            except OSError:
                continue

        return devices

    @staticmethod
    def _write_marker() -> None:
        try:
            Path(SEPARATE_DISK_MARKER).touch()
        except OSError as e:
            logger.warning(f"Unable to remember the disk for recordings: {e}")

    @staticmethod
    def _was_separate() -> bool | None:
        """Whether an earlier run recorded to a disk that is now missing.

        The marker alone is not enough: the owner may have moved the archive to
        the system disk or started a new one. Only recordings that are in the
        database while none of their files exist prove that the disk is gone.
        """
        if not os.path.exists(SEPARATE_DISK_MARKER):
            return False

        try:
            paths = [
                path
                for (path,) in cast(
                    Iterable[tuple[str]],
                    Recordings.select(Recordings.path)
                    .order_by(Recordings.start_time.asc())
                    .limit(STARTUP_SAMPLE)
                    .tuples(),
                )
            ]
        except (PeeweeException, sqlite3.Error) as e:
            logger.warning(f"Unable to check for a missing recordings disk: {e}")
            return None

        if paths and not any(os.path.exists(path) for path in paths):
            logger.error(
                "The disk for recordings is missing, recordings are written to "
                "the system disk"
            )
            return True

        try:
            os.unlink(SEPARATE_DISK_MARKER)
        except OSError as e:
            logger.warning(f"Unable to forget the disk for recordings: {e}")

        return False
