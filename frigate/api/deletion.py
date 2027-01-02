"""Delete recordings, or refuse before a video is gone.

The entry in the database goes first and the file after it. A full settings disk
refuses the first step, so the video is still there and the answer can say so.
"""

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from peewee import OperationalError

from frigate.config import CameraConfig
from frigate.models import Export, Recordings
from frigate.record.deleted_periods import DeletionReason, note_if_deleted_early
from frigate.record.pending import pending_entries

logger = logging.getLogger(__name__)

# rows deleted together; a refusal between two groups leaves the rest untouched
GROUP_SIZE = 500


def _refusal(error: OperationalError, deleted: int) -> HTTPException:
    logger.error("Refused a deletion, the database cannot be written: %s", error)
    reason = (
        "The settings disk is full"
        if "full" in str(error)
        else "The database cannot be written"
    )
    done = f"only {deleted} recordings were deleted" if deleted else "nothing deleted"
    return HTTPException(
        status_code=503, detail=f"{reason}, {done}. Free some space and try again"
    )


@contextmanager
def refuse_if_unwritable() -> Iterator[None]:
    """Turn a write the database refuses into a plain 503.

    Only for statements that run before any file is deleted.
    """
    try:
        yield
    except OperationalError as error:
        raise _refusal(error, 0) from error


def store_waiting_entries() -> None:
    """Make sure a deletion finds every recording, or refuse it.

    A recording that waits for its entry is not in the database. Without this,
    it would outlive the deletion and appear in the archive afterwards.
    """
    if not pending_entries.store_all():
        raise _refusal(OperationalError("database or disk is full"), 0)


def delete_export(export: Export) -> None:
    """Delete an export. Raises before anything is gone if it can't be done."""
    with refuse_if_unwritable():
        export.delete_instance()

    try:
        Path(export.video_path).unlink(missing_ok=True)

        if export.thumb_path:
            Path(export.thumb_path).unlink(missing_ok=True)
    except OSError as error:
        logger.error("Failed to delete export %s: %s", export.id, error)
        # a file that is still there keeps its entry
        export.save(force_insert=True)
        raise HTTPException(
            status_code=500, detail="The file of an export cannot be deleted"
        ) from error


class RecordingDeletion:
    """Deletes recordings group by group and counts what is done.

    Args:
        cameras: Their retention decides which deletions are remembered as early
    """

    def __init__(self, cameras: Mapping[str, CameraConfig]) -> None:
        self.cameras = cameras
        self.deleted = 0
        self.failed = 0

    def run(self, recording_ids: list[str]) -> None:
        """Delete recordings. Raises a 503 when the database refuses a group.

        Everything counted in `deleted` is gone completely then, and all other
        recordings are still complete.
        """
        for start in range(0, len(recording_ids), GROUP_SIZE):
            group = Recordings.id << recording_ids[start : start + GROUP_SIZE]
            rows = list(Recordings.select().where(group).dicts())

            try:
                Recordings.delete().where(group).execute()
            except OperationalError as error:
                raise _refusal(error, self.deleted) from error

            kept = []

            for row in rows:
                try:
                    Path(row["path"]).unlink(missing_ok=True)
                    self.deleted += 1
                except OSError as e:
                    logger.error(f"Failed to delete recording file {row['path']}: {e}")
                    self.failed += 1
                    kept.append(row)
                    continue

                # only now: a refused deletion must not be remembered as one
                note_if_deleted_early(
                    DeletionReason.administrator, self.cameras, SimpleNamespace(**row)
                )

            # a file that is still there keeps its entry
            pending_entries.insert("recordings", kept)
