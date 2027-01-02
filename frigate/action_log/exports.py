"""Exports in the action log, from the request to the end of the job.

An export runs in the background and ends long after the request, so its job
carries the `start` entry and writes the `finish` from it: same person, same
way in, same camera and range, and the export number as `request_id` (design
sections 1.2 and 1.3). What was still waiting or running when the program
stopped gets its `finish` at the next start, also after a crash.
"""

import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from fastapi import Request
from peewee import PeeweeException

from frigate.action_log import ActionLogError, NewActionLogEntry
from frigate.action_log.api import request_entry, seconds_to_ms, write_before_action
from frigate.action_log.storage import clean_text
from frigate.models import Export

logger = logging.getLogger(__name__)

ACTION = "export.create"


@dataclass(frozen=True)
class LoggedExport:
    """The recorded start of an export, carried by its job."""

    log: Any
    start: NewActionLogEntry

    def finish(self, result: str, details: dict[str, Any] | None = None) -> None:
        """Write how the export ended; never raises because of the log."""
        entry = replace(
            self.start,
            ts_ms=int(time.time() * 1000),
            phase="finish",
            result=result,
            details=details,
        )
        try:
            self.log.append(entry)
        except ActionLogError as err:
            # the next start of the program writes it
            logger.error("Unable to write the end of an export: %s", err)


def log_exports(
    request: Request,
    jobs: Sequence[Any],
    *,
    via: str = "web",
    impossible: Iterable[Any] = (),
) -> None:
    """Record the exports a request is about to queue, all or none.

    Raises HTTPException 503 when that is not possible; nothing may be queued
    then. Call it before anything is changed.

    Args:
        jobs: The export jobs; each gets its `logged` record.
        impossible: Items of a batch, with a camera, start_time, and end_time,
            that will not be exported.
    """
    starts = [
        request_entry(
            request,
            ACTION,
            via=via,
            phase="start",
            camera=job.camera,
            object_id=job.id,
            range_start=seconds_to_ms(job.request_start_time),
            range_end=seconds_to_ms(job.request_end_time),
            request_id=job.id,
            details=_job_details(job),
        )
        for job in jobs
    ]
    failed = [
        request_entry(
            request,
            ACTION,
            via=via,
            result="error",
            camera=item.camera,
            range_start=seconds_to_ms(item.start_time),
            range_end=seconds_to_ms(item.end_time),
        )
        for item in impossible
    ]
    write_before_action(request, *starts, *failed)
    for job, start in zip(jobs, starts, strict=True):
        job.logged = LoggedExport(request.app.action_log, start)


def _job_details(job: Any) -> dict[str, Any] | None:
    details: dict[str, Any] = {}
    if job.name:
        details["name"] = clean_text(job.name)
    if job.export_case_id:
        details["case"] = job.export_case_id
    if job.ffmpeg_output_args is not None:
        details["custom"] = True
    return details or None


def close_unfinished_exports(log: Any) -> None:
    """Write the `finish` of exports that an earlier run left open.

    Call it at the start of the program, while no export runs and before
    reap_stale_exports() changes the records of interrupted exports.
    """
    try:
        starts = log.unfinished(ACTION)
    except ActionLogError as err:
        logger.error("Unable to look for unfinished exports: %s", err)
        return

    for start in starts:
        try:
            export = Export.get_or_none(Export.id == start.request_id)
        except PeeweeException as err:
            logger.error("Unable to look up export %s: %s", start.request_id, err)
            return
        logged = LoggedExport(log, start)
        if export is not None and not export.in_progress:
            # it was done, only the entry is missing
            logged.finish("ok")
        else:
            logged.finish("error", {"interrupted": True})
