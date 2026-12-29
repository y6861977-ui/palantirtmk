"""Reading and exporting the action log (design section 6)."""

import csv
import io
import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from tzlocal import get_localzone

from frigate.action_log import ActionLog, ActionLogError, NewActionLogEntry
from frigate.action_log.check import IntegrityChecker
from frigate.action_log.reader import (
    ActionLogFilter,
    ActionLogReader,
    ActionLogSummary,
    safe_text,
)
from frigate.api.auth import get_remote_addr
from frigate.api.defs.query.action_log_query_parameters import (
    ActionLogExportParams,
    ActionLogFilterParams,
    ActionLogListParams,
)
from frigate.api.defs.response.action_log_response import (
    ActionLogListResponse,
    ActionLogStatusResponse,
)
from frigate.api.defs.tags import Tags
from frigate.config import FrigateConfig
from frigate.util.time import TIMEZONE_CASEFOLD_INDEX, get_normalized_tz_name

logger = logging.getLogger(__name__)

# reading is recorded once until this much silence (design section 2)
VIEW_WINDOW_SECONDS = 600

EXPORT_CHUNK_ENTRIES = 1000
EXPORT_COLUMNS = (
    "seq",
    "time",
    "utc_offset",
    "actor_kind",
    "actor",
    "role",
    "ip",
    "via",
    "action",
    "phase",
    "result",
    "camera",
    "object_id",
    "range_start",
    "range_end",
    "request_id",
    "details",
)

# a cell that starts like a formula, also in its full-width form
_FORMULA = re.compile(r"^\s*[=+\-@\uff1d\uff0b\uff0d\uff20]")
# the same after a separator, for a program that splits at the other one
_INNER_FORMULA = re.compile(r"([;,][\s\"']*)(?=[=+\-@\uff1d\uff0b\uff0d\uff20])")


async def require_action_log_reader(request: Request) -> None:
    """Allow signed-in administrators only.

    The internal port has the admin role without a sign-in, so the global admin
    check is not enough: nobody could tell who read the log.
    """
    username = request.headers.get("remote-user")
    if (
        request.headers.get("remote-role") != "admin"
        or not username
        or username == "anonymous"
    ):
        raise HTTPException(
            status_code=403,
            detail="Access denied. Sign in as an administrator to read the log.",
        )


router = APIRouter(
    tags=[Tags.action_log], dependencies=[Depends(require_action_log_reader)]
)


class _ViewGroups:
    """Remembers who is reading the log, so paging does not flood it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_seen: dict[tuple[str | None, str | None], float] = {}

    def is_new(self, reader: tuple[str | None, str | None]) -> bool:
        now = time.monotonic()
        with self._lock:
            self._last_seen = {
                key: seen
                for key, seen in self._last_seen.items()
                if now - seen < VIEW_WINDOW_SECONDS
            }
            new = reader not in self._last_seen
            self._last_seen[reader] = now
            return new

    def forget(self, reader: tuple[str | None, str | None]) -> None:
        with self._lock:
            self._last_seen.pop(reader, None)


_state_lock = threading.Lock()


def _app_state(request: Request, name: str, factory: type) -> Any:
    """Return one shared object per app, created on first use."""
    with _state_lock:
        value = getattr(request.app.state, name, None)
        if value is None:
            value = factory()
            setattr(request.app.state, name, value)
        return value


def _installation_timezone(config: FrigateConfig) -> tuple[tzinfo, str | None]:
    """Return the configured time zone, else the one of the server."""
    if config.ui.timezone:
        try:
            name = get_normalized_tz_name(config.ui.timezone)
            return ZoneInfo(name), name
        except (ValueError, ZoneInfoNotFoundError):
            logger.warning("Unknown time zone %s in ui.timezone", config.ui.timezone)
    try:
        local = get_localzone()
    except (ValueError, ZoneInfoNotFoundError):
        return UTC, "UTC"
    return local, TIMEZONE_CASEFOLD_INDEX.get(str(local).casefold())


def _local(ts_ms: int | None, tz: tzinfo) -> datetime | None:
    if ts_ms is None:
        return None
    try:
        return datetime.fromtimestamp(ts_ms / 1000, tz=tz)
    except (OverflowError, ValueError, OSError):
        return None


def _iso(ts_ms: int | None, tz: tzinfo) -> str | None:
    moment = _local(ts_ms, tz)
    return moment.isoformat(timespec="milliseconds") if moment else None


def _parse_time(value: str | None, tz: tzinfo, end: bool = False) -> int | None:
    """Convert a query value to milliseconds; a day as end is included whole."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"-?[0-9]{1,15}", value):
            return int(value)
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            day = date.fromisoformat(value)
            if end:
                day += timedelta(days=1)
            moment = datetime(day.year, day.month, day.day, tzinfo=tz)
        else:
            # an unescaped "+" of the offset arrives as a space
            moment = datetime.fromisoformat(re.sub(r" (?=\d\d:\d\d$)", "+", value))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=tz)
        return round(moment.timestamp() * 1000)
    except (ValueError, OverflowError) as err:
        raise HTTPException(
            status_code=400, detail="from and to must be a day or a moment"
        ) from err


def _filter(params: ActionLogFilterParams, tz: tzinfo) -> ActionLogFilter:
    return ActionLogFilter(
        from_ms=_parse_time(params.from_time, tz),
        to_ms=_parse_time(params.to_time, tz, end=True),
        actors=tuple(params.actor),
        actor_kinds=tuple(params.actor_kind),
        actions=tuple(params.action),
        cameras=tuple(params.camera),
        results=tuple(params.result),
    )


def _filter_details(entry_filter: ActionLogFilter) -> dict[str, Any]:
    """The filters that were set, as they are recorded and exported."""
    return {
        name: list(value) if isinstance(value, tuple) else value
        for name, value in asdict(entry_filter).items()
        if value not in (None, ())
    }


def _own_entry(
    request: Request, action: str, result: str, details: dict[str, Any]
) -> NewActionLogEntry:
    return NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind="user",
        actor=request.headers.get("remote-user"),
        role=request.headers.get("remote-role"),
        ip=get_remote_addr(request),
        via="web",
        action=action,
        phase="single",
        result=result,
        details=details,
    )


def _record_view(
    log: ActionLog,
    entry: NewActionLogEntry,
    groups: _ViewGroups,
    reader: tuple[str | None, str | None],
) -> None:
    try:
        log.append(entry)
    except ActionLogError as err:
        # the next request tries again
        groups.forget(reader)
        logger.error("Unable to write action log entry: %s", err)


def _unavailable(err: ActionLogError) -> JSONResponse:
    logger.error("Unable to read the action log: %s", err)
    return JSONResponse(
        content={
            "success": False,
            "message": "The action log cannot be read",
            "cause": str(err.cause),
        },
        status_code=503,
    )


@router.get(
    "/action_log",
    response_model=ActionLogListResponse,
    summary="List action log entries",
    description="""Returns entries of the action log, newest first.
    Only signed-in administrators can read it; the internal port cannot.
    Reading is recorded in the log itself as log.view.""",
)
def list_action_log(
    request: Request,
    background: BackgroundTasks,
    params: Annotated[ActionLogListParams, Query()],
):
    log: ActionLog = request.app.action_log
    tz, tz_name = _installation_timezone(request.app.frigate_config)
    entry_filter = _filter(params, tz)

    try:
        page = ActionLogReader(log).page(entry_filter, params.limit, params.before_seq)
    except ActionLogError as err:
        return _unavailable(err)

    entry = _own_entry(
        request, "log.view", "ok", {"filters": _filter_details(entry_filter)}
    )
    groups: _ViewGroups = _app_state(request, "action_log_readers", _ViewGroups)
    reader = (entry.actor, entry.ip)
    if groups.is_new(reader):
        # after the answer: a log that cannot be written can still be read
        background.add_task(_record_view, log, entry, groups, reader)

    for row in page.entries:
        for half in (row, row["pair"]):
            if half is not None:
                half["time"] = _iso(half["ts_ms"], tz)

    return {
        "timezone": tz_name,
        "entries": page.entries,
        "next_before_seq": page.next_before_seq,
        "head_seq": page.head_seq,
    }


@router.get(
    "/action_log/status",
    response_model=ActionLogStatusResponse,
    summary="Get the state of the action log",
    description="""Returns the newest entry, the size, recorded losses, and the last
    integrity check. The check runs in the background: it starts when there is no
    result from the last 24 hours, or with check=true. Answers also when the log
    itself is unavailable.""",
)
def action_log_status(
    request: Request,
    check: Annotated[
        bool, Query(description="Start a new check unless one is running.")
    ] = False,
):
    log: ActionLog = request.app.action_log
    tz, tz_name = _installation_timezone(request.app.frigate_config)
    reader = ActionLogReader(log)
    checker: IntegrityChecker = _app_state(
        request, "action_log_checker", IntegrityChecker
    )

    summary = ActionLogSummary()
    cause = str(log.cause) if log.cause else None
    readable = log.available
    if readable:
        try:
            summary = reader.summary()
        except ActionLogError as err:
            logger.error("Unable to read the action log: %s", err)
            readable = False
            cause = str(err.cause)
        else:
            checker.start_if_due(
                log._db_path, summary.head[0] if summary.head else None, check
            )

    running_since_ms, last = checker.state()
    write_failed = log.available and log.last_write_error is not None

    if not readable:
        state = "unavailable"
    elif write_failed:
        state = "not_writing"
    elif last is not None and last.status == "tampered":
        state = "tampered"
    elif last is not None and last.status != "intact":
        state = "check_error"
    elif summary.loss_count:
        state = "losses"
    elif last is None:
        state = "not_checked"
    else:
        state = "ok"

    return {
        "state": state,
        "available": readable,
        "cause": cause,
        "last_write_failed": write_failed,
        "timezone": tz_name,
        "head": {
            "seq": summary.head[0],
            "ts_ms": summary.head[1],
            "time": _iso(summary.head[1], tz),
            "hash": summary.head[2],
        }
        if summary.head
        else None,
        "size_bytes": reader.size_bytes(),
        "recorded_losses": [
            {**asdict(loss), "time": _iso(loss.ts_ms, tz)} for loss in summary.losses
        ],
        "recorded_loss_count": summary.loss_count,
        "kept_files": [
            {"name": name, "size_bytes": size} for name, size in reader.kept_files()
        ],
        "check": {
            "running": running_since_ms is not None,
            "running_since_ms": running_since_ms,
            "last": {**asdict(last), "time": _iso(last.checked_ms, tz)}
            if last
            else None,
        },
        "filters": {
            "actors": summary.actors,
            "actions": summary.actions,
            "cameras": summary.cameras,
        },
    }


def _cell(value: str | None) -> str:
    """Return text that a spreadsheet shows and never calculates."""
    if value is None:
        return ""
    value = _INNER_FORMULA.sub(r"\1'", value)
    return f"'{value}" if _FORMULA.match(value) else value


def _csv_time(ts_ms: int | None, tz: tzinfo) -> str:
    moment = _local(ts_ms, tz)
    return moment.strftime("%Y-%m-%d %H:%M:%S") if moment else ""


def _csv_row(entry: dict[str, Any], tz: tzinfo) -> list[str | int]:
    moment = _local(entry["ts_ms"], tz)
    generated: dict[str, str | int] = {
        "seq": entry["seq"],
        "time": _csv_time(entry["ts_ms"], tz),
        "utc_offset": f"UTC{moment.isoformat()[-6:]}" if moment else "",
        "range_start": _csv_time(entry["range_start"], tz),
        "range_end": _csv_time(entry["range_end"], tz),
    }
    details = entry["details"]
    if details is not None:
        entry = {**entry, "details": json.dumps(details, ensure_ascii=False)}
    return [
        generated[name] if name in generated else _cell(entry[name])
        for name in EXPORT_COLUMNS
    ]


def _csv_lines(
    chunks: Iterator[list[dict[str, Any]]],
    closing: list[tuple[str, str | int]],
    tz: tzinfo,
    separator: str,
) -> Iterator[bytes]:
    """Yield the file in pieces; the closing lines show that it is complete."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=separator, quoting=csv.QUOTE_ALL)

    def drain() -> bytes:
        data = buffer.getvalue().encode("utf-8")
        buffer.seek(0)
        buffer.truncate()
        return data

    # Excel recognizes UTF-8 by the byte order mark
    buffer.write("\ufeff")
    writer.writerow(EXPORT_COLUMNS)
    yield drain()

    for entries in chunks:
        writer.writerows(_csv_row(entry, tz) for entry in entries)
        yield drain()

    for name, value in closing:
        writer.writerow((f"# {name}", value))
    yield drain()


@router.get(
    "/action_log/export",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}}},
    summary="Download the action log as CSV",
    description="""Returns the entries that match the filters, oldest first, as CSV in
    UTF-8. The last lines hold the number and the hash of the newest log entry; a
    file without them is not complete. The export is recorded as log.export before
    the first byte is sent, and refused when it cannot be recorded.""",
)
def export_action_log(
    request: Request, params: Annotated[ActionLogExportParams, Query()]
):
    log: ActionLog = request.app.action_log
    tz, tz_name = _installation_timezone(request.app.frigate_config)
    entry_filter = _filter(params, tz)
    filters = _filter_details(entry_filter)
    reader = ActionLogReader(log)

    try:
        matches, up_to_seq = reader.count(entry_filter)
    except ActionLogError as err:
        return _unavailable(err)

    try:
        recorded = log.append(
            _own_entry(
                request, "log.export", "issued", {"filters": filters, "rows": matches}
            )
        )
    except ActionLogError as err:
        logger.error("Unable to write action log entry: %s", err)
        return JSONResponse(
            content={
                "success": False,
                "message": "Action log unavailable, action cancelled",
                "cause": str(err.cause),
            },
            status_code=503,
        )

    closing: list[tuple[str, str | int]] = [
        ("timezone", tz_name or ""),
        ("filters", _cell(safe_text(json.dumps(filters, ensure_ascii=False)))),
        ("rows", matches),
        ("last_exported_seq_limit", up_to_seq),
        # the entry about this export: its hash covers everything before it
        ("log_head_seq", recorded.seq),
        ("log_head_hash", recorded.hash),
    ]
    created = datetime.now(tz).strftime("%Y-%m-%d_%H%M")
    return StreamingResponse(
        _csv_lines(
            reader.chunks(entry_filter, up_to_seq, EXPORT_CHUNK_ENTRIES),
            closing,
            tz,
            ";" if params.separator == "semicolon" else ",",
        ),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="action-log_{created}.csv"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
