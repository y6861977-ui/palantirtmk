"""Action log entries for files nginx hands out itself.

nginx asks `/auth` before it serves anything from /exports, /recordings, or
/clips, so an entry written there means "allowed and started", not "received
completely" (design section 1.1). The clip and ZIP downloads of the API are
logged like every other strict route, see `frigate.action_log.api`.

The same goes for live video: MSE, WebRTC, JSMPEG, and HLS never reach the
API, so `/auth` is the only place that sees them begin. When they end is not
known, so they get no `finish`.

Paths and cameras come from `frigate.api.media_auth`, the same code that
decides about access, so the log and the access check read a request the same
way nginx does.

Downloads are strict: without an entry nginx sends nothing. Pictures, folder
lists, live video, and refusals go through ViewRecorder, which neither waits
for the log nor fails because of it.
"""

import logging
import os
import re
import stat
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import formatdate
from typing import Any
from urllib.parse import parse_qs

from fastapi import Request

from frigate.action_log import ActionLogError, NewActionLogEntry
from frigate.action_log.api import (
    camera_is_silent,
    get_view_grouping,
    get_view_recorder,
    is_download_flag,
    request_ip,
)
from frigate.action_log.grouping import HOUR_MS, ViewGrouping
from frigate.api.media_auth import (
    check_camera_access,
    is_role_restricted,
    normalize_request_path,
    resolve_media_uri,
    split_request_uri,
)
from frigate.config import FrigateConfig
from frigate.const import BASE_DIR
from frigate.util.live_streams import is_transcode_stream_name

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_MEDIA_ROOTS = ("clips", "exports", "recordings")
# how live video is shown, by the nginx location that serves it
_LIVE_KINDS = (
    ("/live/mse/api/ws", "mse"),
    ("/live/webrtc/api/ws", "webrtc"),
    ("/api/go2rtc/webrtc", "webrtc"),
    ("/live/jsmpeg/", "jsmpeg"),
    ("/stream/", "hls"),
)
BIRDSEYE = "birdseye"
# one plain range, the only form nginx always answers with just that part:
# several ranges, spaces, or signs can make it send the whole file
_PLAIN_RANGE = re.compile(r"bytes=([0-9]{1,18})-([0-9]{0,18})")


@dataclass(frozen=True)
class MediaDownload:
    """A file request, a view or a download."""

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


def classify_file(
    path: str,
    config: FrigateConfig,
    *,
    download: bool = False,
    played: bool = False,
) -> MediaDownload | None:
    """Map a normalized media path to what is done with the file.

    The action is `view.images` for pictures and the timeline previews, except
    for a picture asked for as a download. None when no file is named.

    Args:
        played: The browser says that a page plays the file. It leaves the
            system all the same, so `play.export` is as strict as a download.
    """
    root, _, name = path.lstrip("/").partition("/")
    if not name:
        return None

    if root == "exports":
        action = "play.export" if played else "download.export"
    elif root == "recordings":
        action = "download.recording"
    elif name.startswith("previews/") or name.lower().endswith(_IMAGE_EXTENSIONS):
        action = "download.image" if download else "view.images"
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


def _entry(
    request: Request,
    *,
    actor_kind: str,
    actor: str | None,
    role: str | None,
    action: str,
    result: str,
    camera: str | None = None,
    object_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> NewActionLogEntry:
    return NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=request_ip(request),
        via="nginx",
        action=action,
        phase="single",
        result=result,
        camera=camera,
        object_id=object_id,
        details=details,
    )


def log_media_request(
    request: Request, *, actor_kind: str, actor: str | None, role: str | None
) -> int | None:
    """Record a file or live video that `/auth` is about to allow.

    Recordings are grouped by person, address, camera, and archive hour, with
    a `finish` that counts the files. An export or clip gets an entry for
    every download; only a request for a later part of a file that the same
    person got from the same address in the last ten minutes adds none (design
    section 2). Views are grouped by camera.

    Returns:
        403 when the entry of a download cannot be stored, so that nginx sends
        nothing (it knows only 2xx, 401, and 403 from a subrequest), else
        None. A view is never refused.
    """
    # HEAD hands out nothing
    method = request.headers.get("x-original-method", "GET")
    if method == "HEAD":
        return None

    path = media_path(request.headers.get("x-original-url"))
    if path is None:
        _log_live_view(request, actor_kind=actor_kind, actor=actor, role=role)
        return None

    # nginx answers other methods with 405
    if method != "GET":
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

    config = request.app.frigate_config
    if file is not None and stat.S_ISDIR(file.st_mode):
        _record_view(
            request,
            _entry(
                request,
                actor_kind=actor_kind,
                actor=actor,
                role=role,
                action="view.files",
                result="ok",
                camera=_known_camera(resolve_media_uri(path, config)[1], config),
                details={"path": path},
            ),
            resource=path.split("/")[1],
        )
        return None

    query = split_request_uri(request.headers.get("x-original-url", ""))[1]
    flags = parse_qs(query, keep_blank_values=True).get("download", [])
    download = classify_file(
        path,
        config,
        download=is_download_flag(flags),
        played=request.headers.get("x-original-fetch-dest") == "video",
    )
    if download is None:
        return None

    entry = _entry(
        request,
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        action=download.action,
        result="error" if missing else "issued",
        camera=download.camera,
        object_id=download.object_id,
        details=_range_details(request.headers),
    )
    if download.action == "view.images":
        if not missing:
            _record_view(
                request,
                # the entry stands for all pictures of the camera
                replace(entry, result="ok", object_id=None, details=None),
            )
        return None

    if download.hour is not None:
        hour_ms = int(download.hour.timestamp() * 1000)
        entry = replace(entry, range_start=hour_ms, range_end=hour_ms + HOUR_MS)
    return _log_download(request, download, entry, file, missing=missing)


def _log_download(
    request: Request,
    download: MediaDownload,
    entry: NewActionLogEntry,
    file: os.stat_result | None,
    *,
    missing: bool,
) -> int | None:
    """Store the entry of a download now; 403 when that is impossible."""
    log = request.app.action_log
    person = (entry.actor_kind, entry.actor, entry.ip, entry.action)
    groups: ViewGrouping
    key: tuple
    grouped_file = None
    if missing:
        # nginx may still hold a file deleted a moment ago, so the attempt is
        # recorded, but not as handed out
        groups = get_view_grouping(request.app)
        key = (*person, "missing", download.path)
    elif download.hour is not None and download.camera is not None:
        groups = get_view_grouping(request.app)
        key = (*person, download.camera, download.hour)
        grouped_file = download.path
        entry = replace(entry, phase="start", request_id=uuid.uuid4().hex)
    else:
        groups = request.app.state.action_log_downloads
        key = (*person, download.path)
        if not is_partial(request.headers, file):
            # always a new entry, which later parts then belong to
            groups.cancel(key)

    if not groups.begin(key, entry=entry, file=grouped_file):
        if log.writable:
            return None
        # without a working log not even a known group may go on
        groups.end(key)
        groups.begin(key, entry=entry, file=grouped_file)

    try:
        log.append(entry)
    except ActionLogError as err:
        groups.cancel(key, entry=entry)
        logger.error("Refusing %s, it cannot be logged: %s", download.action, err)
        return 403
    if entry.phase == "start":
        get_view_recorder(request.app).watch(entry)
    return None


def _record_view(
    request: Request, entry: NewActionLogEntry, resource: str | None = None
) -> None:
    get_view_recorder(request.app).record(entry, resource=resource)


def _known_camera(camera: str | None, config: FrigateConfig) -> str | None:
    """The camera if it exists: the rest of an address is whatever was typed."""
    return camera if camera in config.cameras or camera == BIRDSEYE else None


def _live_kind(path: str) -> str | None:
    for prefix, kind in _LIVE_KINDS:
        if path.startswith(prefix):
            return kind
    return None


def _live_streams(
    path: str, kind: str, query: str, config: FrigateConfig
) -> list[tuple[str | None, str | None]]:
    """The (camera, stream) pairs a live address names.

    A stream that belongs to no camera has the camera None. The name of such a
    stream is not trustworthy here: it can be the address of a camera.
    """
    if kind in ("jsmpeg", "hls"):
        # /live/jsmpeg/{camera} and /stream/{camera}/...
        name = path.split("/")[3 if kind == "jsmpeg" else 2]
        return [(_known_camera(name, config), None)]

    found: list[tuple[str | None, str | None]] = []
    for stream in parse_qs(query, keep_blank_values=True).get("src", []):
        camera = _known_camera(stream, config) or next(
            (
                name
                for name, camera_config in config.cameras.items()
                if stream in camera_config.live.streams.values()
                or is_transcode_stream_name(name, stream)
            ),
            None,
        )
        found.append((camera, stream))
    return found or [(None, None)]


def _log_live_view(
    request: Request, *, actor_kind: str, actor: str | None, role: str | None
) -> None:
    """Record that live video begins, once per person, camera, and kind."""
    url = request.headers.get("x-original-url") or ""
    raw_path, query = split_request_uri(url)
    path = normalize_request_path(raw_path)
    kind = _live_kind(path)
    if kind is None or (kind == "hls" and not os.path.isfile("/tmp" + path)):
        return

    config = request.app.frigate_config
    for camera, stream in _live_streams(path, kind, query, config):
        details: dict[str, Any] = {"kind": kind}
        if stream:
            # `/auth` let only existing streams through
            details["stream"] = stream
        if camera_is_silent(request.app, camera):
            details["no_signal"] = True
        if kind == "jsmpeg" and not _may_see(role, camera, config):
            # nginx connects, but the server of the pictures sends none
            log_media_denial(request, actor_kind=actor_kind, actor=actor, role=role)
            continue
        _record_view(
            request,
            _entry(
                request,
                actor_kind=actor_kind,
                actor=actor,
                role=role,
                action="view.live",
                result="ok",
                camera=camera,
                details=details,
            ),
        )


def _may_see(role: str | None, camera: str | None, config: FrigateConfig) -> bool:
    """The rule of frigate/output/ws_auth.py for a single role."""
    if role is None or not is_role_restricted(role, config):
        return True
    return camera is not None and check_camera_access(role, camera, config)


def log_media_denial(
    request: Request, *, actor_kind: str, actor: str | None, role: str | None
) -> None:
    """Record that `/auth` refused a file or live video.

    One entry per person, kind, and camera. Without a valid session there is
    one per address and kind, whatever was asked for: that is only what
    somebody typed.
    """
    url = request.headers.get("x-original-url") or ""
    raw_path, query = split_request_uri(url)
    path = normalize_request_path(raw_path)
    config = request.app.frigate_config

    kind = _live_kind(path)
    cameras: list[str | None]
    object_id = None
    if kind is not None:
        resource = f"/live/{kind}"
        cameras = [camera for camera, _ in _live_streams(path, kind, query, config)]
    elif media_path(url) is not None:
        root, _, name = path.lstrip("/").partition("/")
        resource = f"/{root}"
        cameras = [_known_camera(resolve_media_uri(path, config)[1], config)]
        object_id = name or None
    else:
        return

    if actor_kind == "unknown":
        cameras, object_id = [None], None

    for camera in dict.fromkeys(cameras):
        _record_view(
            request,
            _entry(
                request,
                actor_kind=actor_kind,
                actor=actor,
                role=role,
                action="access.denied",
                result="denied",
                camera=camera,
                object_id=object_id,
                details={"resource": resource},
            ),
            resource=resource,
        )
