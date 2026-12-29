"""Download logging for files handed out through nginx and the API.

The `/auth` subrequest runs before nginx serves a file from /exports,
/recordings, or /clips, so an entry written there means "delivery allowed
and started" (design section 1.1). Range requests follow design section 2:
a request without a Range header or starting at zero is always a new entry;
a Range that starts elsewhere counts as a continuation of a download the
same user made in the last ten minutes and adds no entry, otherwise it is a
new entry. Client headers cannot fake the address or the user: nginx builds
X-Forwarded-For itself and strips the client headers before the
subrequest.

Live and archive viewing through /auth stays with part 4; this module only
handles downloads.
"""

import logging
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlparse

from frigate.action_log import (
    ActionLogError,
    NewActionLogEntry,
)
from frigate.action_log.api import (
    ViewEvent,
    _view_group_entry,
    get_view_group_manager,
    request_ip,
)

logger = logging.getLogger(__name__)

# a Range that does not start at zero counts as a resume only within this
# window of the last full download of the same file (design section 2)
CONTINUATION_WINDOW_SECONDS = 600

_STRICT_DOWNLOADS = frozenset(
    {"download.export", "download.recording", "download.clip"}
)


@dataclass(frozen=True)
class MediaRequest:
    """A classified media download behind /auth."""

    action: str
    camera: str | None
    object_id: str | None
    strict: bool


def classify_media_url(original_url: str) -> MediaRequest | None:
    """Map an original request URL to its download event, None when it is
    not a download (live streams, archive, directory listings)."""
    if not original_url:
        return None

    path = unquote(urlparse(original_url).path)

    if path.startswith("/exports/"):
        name = os.path.basename(path)
        if not name or name == path:
            return None
        return MediaRequest("download.export", None, name, True)

    if path.startswith("/recordings/"):
        parts = path.split("/")
        name = os.path.basename(path)
        if len(parts) < 3 or not parts[2] or not name:
            # the directory listing itself, not a file
            return None
        return MediaRequest("download.recording", parts[2], name, True)

    if path.startswith("/live/"):
        # live video in every form (MSE, WebRTC, JSMPEG) goes through /auth
        parts = path.split("/")
        camera = parts[3] if len(parts) > 3 else None
        return MediaRequest("view.live", camera, None, False)

    if path.startswith("/stream/"):
        parts = path.split("/")
        camera = parts[2] if len(parts) > 2 else None
        return MediaRequest("view.live", camera, None, False)

    if path.startswith("/clips/"):
        name = os.path.basename(path)
        if not name or "." not in name:
            return None
        extension = name.rsplit(".", 1)[1].lower()
        camera = _clip_camera(name)
        if extension == "mp4":
            return MediaRequest("download.clip", camera, name, True)
        return MediaRequest("view.images", camera, name, False)

    return None


def _clip_camera(file_name: str) -> str | None:
    """Best-effort camera from a clip file name (camera-time-label.ext)."""
    stem = file_name.rsplit(".", 1)[0]
    parts = stem.split("-")
    if len(parts) < 2:
        return None
    return "-".join(parts[:-2]) or None


def range_starts_at_zero(range_header: str | None) -> bool:
    """Return True when there is no Range or it starts at zero."""
    if not range_header:
        return True

    unit, _, ranges = range_header.partition("=")
    if unit.strip().lower() != "bytes" or not ranges:
        return True

    first = ranges.split(",", 1)[0].split("-", 1)[0].strip()
    try:
        return int(first) == 0
    except ValueError:
        return True


class DownloadContinuation:
    """Tracks recent full downloads per user and file for Range resumes."""

    def __init__(self, window_seconds: int = CONTINUATION_WINDOW_SECONDS) -> None:
        self._window = window_seconds
        self._seen: dict[tuple, float] = {}

    def is_recent(self, key: tuple) -> bool:
        """Return True when the same user downloaded the file recently."""
        seen = self._seen.get(key)
        now = time.monotonic()
        if seen is not None and now - seen <= self._window:
            return True
        return False

    def record(self, key: tuple) -> None:
        """Mark a full download of the file by the user."""
        now = time.monotonic()
        self._seen[key] = now

        if len(self._seen) > 10000:
            self._seen = {
                k: v for k, v in self._seen.items() if now - v <= self._window
            }


def _get_continuation(request: Any) -> DownloadContinuation:
    tracker = getattr(request.app.state, "action_log_downloads", None)
    if tracker is None:
        tracker = DownloadContinuation()
        request.app.state.action_log_downloads = tracker
    return tracker


def client_address_from_headers(headers: Any) -> str | None:
    """Return the client address from the nginx-built X-Forwarded-For.

    nginx appends the real peer to whatever a client sent, so the last entry
    is the one nginx saw; earlier entries cannot be trusted.
    """
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip() or None
    return None


def log_media_auth(
    request: Any,
    media: MediaRequest,
    *,
    actor_kind: str,
    actor: str | None,
    role: str | None,
) -> int | None:
    """Write the download entry for an authorized media request.

    Returns a status code to answer instead of 202 when a strict download
    cannot be logged (nginx understands only 2xx, 401 and 403 from the
    subrequest, so the refusal is 403 and no byte is sent), else None.
    Mild downloads are logged best effort and never block the delivery.
    """
    original_url = request.headers.get("x-original-url") or ""
    path = unquote(urlparse(original_url).path)
    key = (actor, path)

    range_header = request.headers.get("x-original-range")
    if not range_starts_at_zero(range_header) and _get_continuation(request).is_recent(
        key
    ):
        # a resumed download of a file the same user got in the window
        return None

    entry = NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=request_ip(request),
        via="nginx",
        action=media.action,
        phase="single",
        result="issued",
        camera=media.camera,
        object_id=media.object_id,
    )

    if media.action.startswith("view."):
        # live viewing through nginx: grouped like the API-side views, and
        # never refused because of the log
        manager = get_view_group_manager(request)
        events = manager.record(
            actor_kind=actor_kind,
            actor=actor,
            role=role,
            ip=request_ip(request),
            via="nginx",
            action=media.action,
            camera=media.camera,
            range_start=None,
            range_end=None,
        )
        written: list[ViewEvent] = []
        for event in events:
            try:
                request.app.action_log.append(
                    _view_group_entry(event.group, event.phase, int(time.time() * 1000))
                )
                written.append(event)
            except ActionLogError as err:
                logger.error("Unable to write action log entry: %s", err)
                break
        if len(written) != len(events):
            manager.rollback(events[len(written) :])
        return None

    try:
        # the /auth handler is sync and runs in the thread pool
        request.app.action_log.append(entry)
    except ActionLogError as err:
        if media.strict:
            logger.error(
                "Refusing %s: the download cannot be logged: %s",
                media.action,
                err,
            )
            return 403
        logger.error("Unable to write action log entry: %s", err)
        return None

    _get_continuation(request).record(key)
    return None


async def log_api_download(
    request: Any,
    action: str,
    *,
    camera: str | None = None,
    object_id: str | None = None,
    range_start: int | None = None,
    range_end: int | None = None,
) -> Any:
    """Record an API download after the permission check, before the bytes.

    Returns a 503 JSONResponse when the strict entry cannot be stored, so
    the handler answers it and sends nothing; returns None on success.
    """
    from fastapi.responses import JSONResponse

    try:
        await request.app.action_log.append_async(
            NewActionLogEntry(
                ts_ms=int(time.time() * 1000),
                actor_kind="user",
                actor=request.headers.get("remote-user"),
                role=request.headers.get("remote-role"),
                ip=None,
                via="web",
                action=action,
                phase="single",
                result="issued",
                camera=camera,
                object_id=object_id,
                range_start=range_start,
                range_end=range_end,
            )
        )
    except ActionLogError:
        logger.error("Refusing %s: the download cannot be logged", action)
        return JSONResponse(
            content={
                "success": False,
                "message": "Action log unavailable, download cancelled",
            },
            status_code=503,
        )

    return None


__all__ = [
    "MediaRequest",
    "classify_media_url",
    "range_starts_at_zero",
    "DownloadContinuation",
    "client_address_from_headers",
    "log_media_auth",
    "log_api_download",
]
