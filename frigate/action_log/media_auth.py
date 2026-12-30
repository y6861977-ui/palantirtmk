"""Action log entries for files nginx hands out itself.

nginx asks `/auth` before it serves anything from /exports, /recordings, or
/clips, so an entry written there means "allowed and started", not "received
completely" (design section 1.1). The clip and ZIP downloads of the API are
logged like every other strict route, see `frigate.action_log.api`.

Paths and cameras come from `frigate.api.media_auth`, the same code that
decides about access, so the log and the access check read a request the same
way nginx does.

Images and the timeline previews under /clips are viewing, which belongs to
part 4. Until then they are neither logged nor ever refused here.
"""

import logging
import os
import re
import stat
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import formatdate
from typing import Any

from fastapi import Request

from frigate.action_log import ActionLogError, NewActionLogEntry
from frigate.action_log.api import get_view_grouping, request_ip
from frigate.action_log.grouping import ViewGrouping
from frigate.api.media_auth import (
    normalize_request_path,
    resolve_media_uri,
    split_request_uri,
)
from frigate.config import FrigateConfig
from frigate.const import BASE_DIR

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_MEDIA_ROOTS = ("clips", "exports", "recordings")
# one plain range, the only form nginx always answers with just that part:
# several ranges, spaces, or signs can make it send the whole file
_PLAIN_RANGE = re.compile(r"bytes=([0-9]{1,18})-([0-9]{0,18})")


@dataclass(frozen=True)
class MediaDownload:
    """A file request that counts as a download."""

    action: str
    # the way nginx reads it: decoded, without double slashes or dots
    path: str
    camera: str | None
    object_id: str
    # start of the archive hour of a recording
    hour: datetime | None = None


def media_path(original_url: str | None) -> str | None:
    """Return the normalized path when it is under a media root."""
    if not original_url:
        return None
    path = normalize_request_path(split_request_uri(original_url)[0])
    return path if path.split("/")[1] in _MEDIA_ROOTS else None


def classify_download(path: str, config: FrigateConfig) -> MediaDownload | None:
    """Map a normalized media path to its download, None when it is viewing."""
    root, _, name = path.lstrip("/").partition("/")
    if not name:
        return None

    if root == "exports":
        action = "download.export"
    elif root == "recordings":
        action = "download.recording"
    elif name.startswith("previews/") or name.lower().endswith(_IMAGE_EXTENSIONS):
        return None
    else:
        action = "download.clip"

    return MediaDownload(
        action=action,
        path=path,
        camera=resolve_media_uri(path, config)[1],
        object_id=name,
        hour=_archive_hour(name) if root == "recordings" else None,
    )


def _archive_hour(name: str) -> datetime | None:
    """The hour of `YYYY-MM-DD/HH/camera/MM.SS.mp4`; the folders are in UTC."""
    try:
        return datetime.strptime("/".join(name.split("/")[:2]), "%Y-%m-%d/%H").replace(
            tzinfo=UTC
        )
    except ValueError:
        return None


def is_partial(headers: Mapping[str, str], file: os.stat_result | None) -> bool:
    """Whether nginx answers with a part that does not begin at byte zero.

    Everything unclear counts as a whole file, so it gets an entry.
    """
    match = _PLAIN_RANGE.fullmatch(headers.get("x-original-range") or "")
    if match is None or int(match[1]) == 0:
        return False

    # nginx ignores the range and sends everything when If-Range names another
    # version of the file
    if_range = headers.get("x-original-if-range")
    if not if_range:
        return True
    return file is not None and if_range in (
        f'"{int(file.st_mtime):x}-{file.st_size:x}"',
        formatdate(int(file.st_mtime), usegmt=True),
    )


def _range_details(headers: Mapping[str, str]) -> dict[str, Any] | None:
    """The requested bytes: "one byte" must not look like the whole file."""
    requested = headers.get("x-original-range")
    if not requested:
        return None
    match = _PLAIN_RANGE.fullmatch(requested)
    if match is None:
        return {"range": "unusual"}
    details = {"byte_start": int(match[1])}
    if match[2]:
        details["byte_end"] = int(match[2])
    return details


def log_media_download(
    request: Request, *, actor_kind: str, actor: str | None, role: str | None
) -> int | None:
    """Record a download that `/auth` is about to allow.

    Recordings are grouped by person, address, camera, and archive hour. An
    export or clip gets an entry for every download; only a request for a
    later part of a file that the same person got from the same address in the
    last ten minutes adds none (design section 2).

    Returns:
        403 when the entry cannot be stored, so that nginx sends nothing (it
        knows only 2xx, 401, and 403 from a subrequest), else None.
    """
    # HEAD hands out nothing, and nginx answers other methods with 405
    if request.headers.get("x-original-method", "GET") != "GET":
        return None

    path = media_path(request.headers.get("x-original-url"))
    if path is None:
        return None

    file = None
    missing = False
    try:
        file = os.stat(BASE_DIR + path)
    except (FileNotFoundError, NotADirectoryError):
        missing = True
    except (OSError, ValueError) as err:
        # unreadable for us does not mean unreadable for nginx
        logger.debug("Unable to check a requested file: %s", err)
    if file is not None and stat.S_ISDIR(file.st_mode):
        return None

    download = classify_download(path, request.app.frigate_config)
    if download is None:
        return None

    log = request.app.action_log
    ip = request_ip(request)
    person = (actor_kind, actor, ip, download.action)
    groups: ViewGrouping
    key: tuple
    if missing:
        # nginx may still hold a file deleted a moment ago, so the attempt is
        # recorded, but not as handed out
        groups = get_view_grouping(request.app)
        key = (*person, "missing", path)
    elif download.hour is not None and download.camera is not None:
        groups = get_view_grouping(request.app)
        key = (*person, download.camera, download.hour)
    else:
        groups = request.app.state.action_log_downloads
        key = (*person, path)
        if not is_partial(request.headers, file):
            # always a new entry, which later parts then belong to
            groups.cancel(key)

    # without a working log not even a known group may go on
    if not groups.begin(key) and log.available:
        return None

    hour_ms = int(download.hour.timestamp() * 1000) if download.hour else None
    entry = NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=ip,
        via="nginx",
        action=download.action,
        phase="single",
        result="error" if missing else "issued",
        camera=download.camera,
        object_id=download.object_id,
        range_start=hour_ms,
        range_end=(
            None
            if hour_ms is None
            else hour_ms + int(timedelta(hours=1).total_seconds() * 1000)
        ),
        details=_range_details(request.headers),
    )
    try:
        log.append(entry)
    except ActionLogError as err:
        groups.cancel(key)
        logger.error("Refusing %s, it cannot be logged: %s", download.action, err)
        return 403
    return None


def log_media_denial(
    request: Request, *, actor_kind: str, actor: str | None, role: str | None
) -> None:
    """Record that `/auth` refused a file, once per person, kind, and camera."""
    path = media_path(request.headers.get("x-original-url"))
    if path is None:
        return

    root, _, name = path.lstrip("/").partition("/")
    camera = resolve_media_uri(path, request.app.frigate_config)[1]
    ip = request_ip(request)
    # like the denials of the API: one per person, whatever the address
    key = (
        actor_kind,
        actor,
        None if actor else ip,
        "access.denied",
        f"/{root}",
        camera,
        "denied",
    )
    groups = get_view_grouping(request.app)
    if not groups.begin(key):
        return

    try:
        request.app.action_log.append(
            NewActionLogEntry(
                ts_ms=int(time.time() * 1000),
                actor_kind=actor_kind,
                actor=actor,
                role=role,
                ip=ip,
                via="nginx",
                action="access.denied",
                phase="single",
                result="denied",
                camera=camera,
                object_id=name or None,
                details={"resource": f"/{root}"},
            )
        )
    except ActionLogError as err:
        groups.cancel(key)
        logger.error("Unable to write action log entry: %s", err)
