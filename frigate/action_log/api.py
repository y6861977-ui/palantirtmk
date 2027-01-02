"""FastAPI integration for the action log.

The dependency runs first among the app dependencies, right after routing, so
the route template is known (`request.scope["route"]`). For a strict action
(design type С) it checks the caller's rights, writes a `start` entry, and
refuses with 503 when that entry cannot be stored. The middleware then
appends the `finish` entry with the result, also when the handler raised.
Mild actions (type М) run regardless and get their entry after the response.

A request that is refused for missing rights gets one entry with result
`denied`: a strict action under its own name, everything else as
`access.denied`. Views and denials are grouped, see ViewGrouping.

Some handlers write their entries themselves, because only they know what will
happen: one request can start several exports, and a chat message can call any
tool. They use write_before_action() or its async form write_before_tool(). A
request that ends before that gets its entry here.

Viewing (`view.*`) is written in the background by ViewRecorder, so it never
waits for the log. A picture asked for with `download=true` is a download:
strict, and never part of a viewing group.

What an entry takes from a request is listed in the catalogue and put
together in one place, _request_details. Handlers add what only they know
with set_finish_details and record_config_change.

The client address is worked out once per request and reused by the
middleware, which runs outside the forwarded-for context.
"""

import asyncio
import ipaddress
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from itertools import islice
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from peewee import PeeweeException

from frigate.action_log import ActionLogError, NewActionLogEntry
from frigate.action_log.catalogue import (
    FROM_EVENT,
    FROM_EXPORT,
    FROM_REVIEW,
    MILD,
    SPECIAL_CHAT,
    STRICT,
    ActionSpec,
    lookup,
)
from frigate.action_log.command_values import command_value
from frigate.action_log.config_changes import (
    camera_changes,
    camera_name_in,
    changed_paths,
    field_details,
)
from frigate.action_log.grouping import (
    FAILED_LOGIN_INDIVIDUAL_LIMIT,
    FailedLoginGrouping,
    ViewGrouping,
)
from frigate.action_log.own_reads import is_own_read
from frigate.action_log.storage import (
    INT64_MAX,
    INT64_MIN,
    add_to_details,
    clean_camera_name,
    clean_text,
)
from frigate.action_log.views import ViewRecorder, group_key
from frigate.models import Event, Export, ReviewSegment

logger = logging.getLogger(__name__)

SPEC_STATE_KEY = "action_log_spec"
PENDING_STATE_KEY = "action_log_pending"
WRITTEN_STATE_KEY = "action_log_written"
IP_STATE_KEY = "action_log_ip"
BODY_STATE_KEY = "action_log_body"
CAMERA_STATE_KEY = "action_log_camera"
RANGE_STATE_KEY = "action_log_range"
PICTURES_STATE_KEY = "action_log_pictures"
DENIED_STATE_KEY = "action_log_denied"
NO_PICTURE_STATE_KEY = "action_log_no_picture"
FINISH_DETAILS_STATE_KEY = "action_log_finish_details"
CAMERA_CHANGES_STATE_KEY = "action_log_camera_changes"
RESTART_LOGGED_STATE_KEY = "action_log_restart_logged"

# the camera wizard tries out an address with a stream of this name
WIZARD_STREAM_PREFIX = "wizard_"
# without a new frame for this long a camera counts as silent
SILENT_SECONDS = 10.0
SKIP = "skip"

# at most this many ids are stored, with the total always included
IDS_IN_DETAILS_LIMIT = 100
# at most this many cameras or other values of a list are stored
VALUES_IN_DETAILS_LIMIT = 20

# one code covers many routes here, so the entry has to name the route
_ACTIONS_WITH_RESOURCE = (
    "access.denied",
    "camera.probe",
    "config.read",
    "other.change",
)

# what `download` may say to mean "no"; the routes accept these words too
_NO_DOWNLOAD = frozenset({"", "0", "false", "f", "no", "n", "off"})

# request fields whose name would not say much in the log
_DETAIL_NAMES = {"username": "user", "feature": "function"}

_CAMERA_SOURCES: dict[str, Any] = {
    FROM_EVENT: Event,
    FROM_EXPORT: Export,
    FROM_REVIEW: ReviewSegment,
}

# raises HTTPException when the route's own rights checks refuse the caller
RightsCheck = Callable[[Request], Awaitable[None]]


def actor_from_request(request: Request) -> tuple[str, str | None, str | None]:
    """Return (actor_kind, actor, role) for the authenticated caller.

    The headers are set by nginx from the verified auth subrequest; on the
    internal port they are anonymous.
    """
    return actor_from_headers(
        request.headers.get("remote-user"), request.headers.get("remote-role")
    )


def actor_from_headers(
    username: str | None, role: str | None
) -> tuple[str, str | None, str | None]:
    """The same from the values of the two headers."""
    if not username or username == "anonymous":
        return "internal_port", None, None

    return "user", username, role


def get_remote_addr(request: Request) -> str:
    """Return the client address, for the log, sign-in, and the rate limit.

    Starts from the entry nginx appended and skips configured trusted
    proxies; anything that is not an IP address is ignored, so a client
    cannot choose the address.
    """
    return client_address(
        request.headers.get("x-forwarded-for"),
        request.client.host if request.client else None,
        request.app.frigate_config.auth.trusted_proxies,
    )


def client_address(
    forwarded_for: str | None, direct_addr: str | None, proxies: Iterable[str]
) -> str:
    """The same from the header, the direct TCP peer, and the settings."""
    # fall back to the direct TCP peer when no proxy chain is present
    if not forwarded_for:
        return direct_addr or "127.0.0.1"

    trusted_proxies = [ipaddress.ip_network(proxy, strict=False) for proxy in proxies]

    # return the first remote address that is not trusted
    for addr in reversed(forwarded_for.split(",")):
        try:
            ip = ipaddress.ip_address(addr.strip())
        except ValueError:
            logger.debug("Invalid address in X-Forwarded-For header")
            return direct_addr or "127.0.0.1"

        if not any(_is_in_network(ip, proxy) for proxy in trusted_proxies):
            return str(ip)

    # every hop in the route was trusted, so fall back to the direct peer
    return direct_addr or "127.0.0.1"


def _is_in_network(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    network: ipaddress.IPv4Network | ipaddress.IPv6Network,
) -> bool:
    if isinstance(network, ipaddress.IPv4Network):
        # a dual-stack proxy writes IPv4 addresses as ::ffff:10.0.0.2
        ipv4 = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else ip
        return ipv4 is not None and ipv4 in network
    return isinstance(ip, ipaddress.IPv6Address) and ip in network


def is_head_request(request: Request) -> bool:
    """Whether the client gets only the headers.

    The cache of nginx turns HEAD into GET, so the real method is in a header.
    """
    return request.headers.get("x-original-method") == "HEAD"


def request_ip(request: Request) -> str:
    """The address worked out by the dependency, or computed on the spot."""
    ip = getattr(request.state, IP_STATE_KEY, None)
    if ip is None:
        ip = get_remote_addr(request)
        setattr(request.state, IP_STATE_KEY, ip)
    return str(ip)


def set_finish_details(request: Request, details: dict[str, Any]) -> None:
    """Let a handler say what it did; stored with the `finish` entry."""
    setattr(request.state, FINISH_DETAILS_STATE_KEY, details)


def set_video_range(request: Request, start_ts: float, end_ts: float) -> None:
    """Tell the log which video an address without times stands for."""
    setattr(
        request.state, RANGE_STATE_KEY, (seconds_to_ms(start_ts), seconds_to_ms(end_ts))
    )


def set_request_camera(request: Request, camera: str) -> None:
    """Tell the log the camera when only the handler can work it out."""
    setattr(request.state, CAMERA_STATE_KEY, camera)


def note_pictures(request: Request, events: Iterable[dict[str, Any]]) -> None:
    """Record that a list of events hands out pictures of their cameras."""
    cameras = {event["camera"] for event in events if event.get("thumbnail")}
    setattr(request.state, PICTURES_STATE_KEY, cameras)


def is_download_flag(values: Iterable[str]) -> bool:
    """Whether the values of a `download` parameter ask for a download.

    Everything that is not a clear "no" counts, so an odd spelling cannot hide
    a download in a viewing group.
    """
    return any(value.strip().lower() not in _NO_DOWNLOAD for value in values)


def _as_download(request: Request, spec: ActionSpec) -> ActionSpec:
    """The spec of a view, or of a download when the request is flagged as one.

    A playlist cannot be downloaded with the flag: its handler ignores it, and
    every segment would count as a file.
    """
    if (
        not spec.action.startswith("view.")
        or _route_path(request).startswith("/vod/")
        or not is_download_flag(request.query_params.getlist("download"))
    ):
        return spec
    action = "download.clip" if spec.action == "view.archive" else "download.image"
    return replace(spec, action=action, type=STRICT, kind=None)


def _as_probe(request: Request, spec: ActionSpec) -> ActionSpec:
    """The spec of a stream, or of a probe for a trial stream of the wizard."""
    name = request.path_params.get("stream_name")
    if (
        spec.action != "config.change"
        or not isinstance(name, str)
        or not name.startswith(WIZARD_STREAM_PREFIX)
    ):
        return spec
    return replace(spec, action="camera.probe")


def camera_is_silent(app: Any, camera: str | None) -> bool:
    """Whether the program gets no new frames from a camera right now.

    False when that is not known, for example for birdseye.
    """
    config = app.frigate_config.cameras.get(camera)
    processor = getattr(app, "detected_frames_processor", None)
    if config is None or processor is None:
        return False
    last = processor.get_current_frame_time(camera)
    if not isinstance(last, (int, float)):
        return False
    allowed = max(SILENT_SECONDS, float(config.ffmpeg.retry_interval or 0))
    return time.time() > last + allowed


def mark_no_picture(request: Request) -> None:
    """Record a view as failed: a notice was shown instead of a picture."""
    setattr(request.state, NO_PICTURE_STATE_KEY, True)


def camera_details(cameras: Any) -> list[str]:
    """Camera names for entry details: sorted, once each, a limited number."""
    return sorted({str(camera) for camera in cameras})[:VALUES_IN_DETAILS_LIMIT]


def mark_denied(request: Request) -> None:
    """Record the request as refused although its status is not 401 or 403."""
    setattr(request.state, DENIED_STATE_KEY, True)


def record_config_change(
    request: Request,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    *,
    saved: bool = True,
) -> None:
    """Note which settings changed; call it once the change is in effect.

    Args:
        before: Settings before the change, None when they were unreadable.
        after: Settings after the change.
        saved: False when only the running settings changed, not the file.
    """
    if before is None or after is None:
        # comparing is impossible, and a guess must not enter the log
        set_finish_details(request, {"fields_unknown": True})
        return

    paths = changed_paths(before, after)
    details = field_details(paths)
    if not saved:
        details["saved"] = False
    set_finish_details(request, details)
    setattr(
        request.state,
        CAMERA_CHANGES_STATE_KEY,
        [
            (
                action,
                camera,
                # a removed camera is known only to the settings before
                add_to_details(
                    field_details(paths_), {"camera_name": clean_camera_name(name)}
                )
                if action == "camera.delete"
                and (name := camera_name_in(before, camera))
                else field_details(paths_),
            )
            for action, camera, paths_ in camera_changes(before, after, paths)
        ],
    )


def seconds_to_ms(value: Any) -> int | None:
    """Convert a path time parameter to milliseconds.

    None for text and for numbers the log cannot store, so an odd time never
    looks like a broken log.
    """
    try:
        milliseconds = int(float(value) * 1000)
    except (TypeError, ValueError, OverflowError):
        return None
    return milliseconds if INT64_MIN <= milliseconds <= INT64_MAX else None


def _param(request: Request, name: str | None) -> str | None:
    """A path parameter, or the query parameter of that name."""
    if name is None:
        return None
    value = request.path_params.get(name, request.query_params.get(name))
    return None if value is None else str(value)


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    return str(route.path if route is not None else request.url.path)


def _camera(request: Request, spec: ActionSpec) -> str | None:
    """The camera of the request, looked up by id where only that is known.

    Kept for the request: after a deletion the record is gone.
    """
    if not hasattr(request.state, CAMERA_STATE_KEY):
        if spec.camera_field is not None:
            camera = _body_fields(request).get(spec.camera_field)
            return camera if isinstance(camera, str) else None
        if spec.camera_from is None:
            return _param(request, spec.camera_param)

        model = _CAMERA_SOURCES[spec.camera_from]
        camera = None
        try:
            row = (
                model.select(model.camera)
                .where(model.id == _param(request, spec.object_param))
                .first()
            )
            camera = str(row.camera) if row is not None else None
        except PeeweeException as err:
            logger.debug("Unable to look up the camera of a request: %s", err)
        setattr(request.state, CAMERA_STATE_KEY, camera)

    camera = getattr(request.state, CAMERA_STATE_KEY)
    return None if camera is None else str(camera)


def _plain(value: Any) -> Any:
    """A request value for the details: numbers, short text, lists of them."""
    match value:
        case str():
            return clean_text(value)
        case bool() | int() | float():
            return value
        case list():
            plain = (_plain(item) for item in value if not isinstance(item, list))
            return list(
                islice(
                    (item for item in plain if item is not None),
                    VALUES_IN_DETAILS_LIMIT,
                )
            )
        case _:
            return None


def _body_fields(request: Request) -> dict[str, Any]:
    """The JSON body the dependency has read, empty when it is no object."""
    body = getattr(request.state, BODY_STATE_KEY, None)
    return body if isinstance(body, dict) else {}


def _request_details(
    request: Request, spec: ActionSpec, action: str
) -> dict[str, Any] | None:
    """What was asked for: the one place that reads it from a request.

    Only parameters and body fields listed in the catalogue are taken. The
    body and the full address are never copied (design section 1.5).
    """
    details: dict[str, Any] = {}
    if action in _ACTIONS_WITH_RESOURCE:
        details["method"] = request.method
        details["resource"] = _route_path(request)

    if action == spec.action:
        details.update(spec.fixed_details)

    if spec.kind is not None and action != "access.denied":
        details["kind"] = spec.kind

    if action != "access.denied":
        body = _body_fields(request)
        values = {
            **{name: request.path_params.get(name) for name in spec.path_details},
            **{name: request.query_params.get(name) for name in spec.query_details},
            **{name: body.get(name) for name in spec.body_fields},
        }
        for name, value in values.items():
            plain = _plain(value)
            if plain is not None:
                details[_DETAIL_NAMES.get(name, name)] = plain
        if action == "camera.command":
            details.pop("value", None)
            details.update(
                command_value(
                    request.app.frigate_config,
                    str(request.path_params.get("feature")),
                    body.get("value"),
                )
            )

        ids = body.get(spec.body_ids) if spec.body_ids else None
        if isinstance(ids, list):
            details["ids"] = [
                clean_text(str(item)) for item in ids[:IDS_IN_DETAILS_LIMIT]
            ]
            details["total"] = len(ids)

        items = body.get(spec.body_items) if spec.body_items else None
        if isinstance(items, list):
            details["items"] = len(items)
            details["cameras"] = camera_details(
                item["camera"]
                for item in items
                if isinstance(item, dict) and isinstance(item.get("camera"), str)
            )

    return details or None


def request_entry(
    request: Request,
    action: str,
    *,
    via: str = "web",
    phase: str = "single",
    result: str = "ok",
    **fields: Any,
) -> NewActionLogEntry:
    """An entry of the person behind the request."""
    actor_kind, actor, role = actor_from_request(request)
    return NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=request_ip(request),
        via=via,
        action=action,
        phase=phase,
        result=result,
        **fields,
    )


def _build_entry(
    request: Request,
    spec: ActionSpec,
    *,
    phase: str,
    result: str,
    action: str | None = None,
    request_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> NewActionLogEntry:
    """Assemble a log entry from the request and the catalogue spec."""
    params = request.path_params

    range_start, range_end = getattr(request.state, RANGE_STATE_KEY, (None, None))
    if spec.range_params:
        range_start = seconds_to_ms(params.get(spec.range_params[0]))
        range_end = seconds_to_ms(params.get(spec.range_params[1]))

    return request_entry(
        request,
        action or spec.action,
        phase=phase,
        result=result,
        camera=_camera(request, spec),
        object_id=_param(request, spec.object_param),
        range_start=range_start,
        range_end=range_end,
        request_id=request_id,
        details=details,
    )


def _result_for_status(action: str, status_code: int) -> str:
    """Map a response status to the design result vocabulary."""
    if status_code in (401, 403):
        return "denied"
    if status_code >= 400:
        return "error"
    if action.startswith("download."):
        return "issued"
    return "ok"


async def _read_json_body(request: Request) -> Any:
    """Return the parsed JSON body, None when it is not valid JSON."""
    try:
        return json.loads(await request.body())
    except (ValueError, RecursionError):
        # the handler answers with its own validation error
        return None


async def _append(request: Request, *entries: NewActionLogEntry) -> bool:
    """Append entries without blocking the event loop; False if it failed."""
    try:
        await request.app.action_log.append_batch_async(list(entries))
    except ActionLogError as err:
        logger.error("Unable to write action log entry: %s", err)
        return False
    return True


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=503, detail="Action log unavailable, action cancelled"
    )


def write_before_action(request: Request, *entries: NewActionLogEntry) -> None:
    """Record what the handler is about to do, for handlers that write.

    Raises HTTPException 503 when that is not possible: the handler must not
    have changed anything yet. Blocks, so call it from a worker thread.
    """
    # also after a failure: the log need not be asked again for this request
    setattr(request.state, WRITTEN_STATE_KEY, True)
    try:
        request.app.action_log.append_batch(list(entries))
    except ActionLogError as err:
        logger.error("Unable to write action log entry: %s", err)
        raise _unavailable() from err


async def write_before_tool(request: Request, *entries: NewActionLogEntry) -> None:
    """write_before_action() for the event loop."""
    await asyncio.to_thread(write_before_action, request, *entries)


async def write_tool_result(request: Request, entry: NewActionLogEntry) -> None:
    """Record how a tool of the AI chat ended, or that it was refused.

    The tool has already run or will not run, so a broken log changes nothing.
    """
    if entry.result == "denied":
        await _append_grouped(request, entry, "ai_chat")
    else:
        await _append(request, entry)


def record_chat_picture(
    request: Request, action: str, camera: str, provider: str, event: str | None = None
) -> None:
    """Record that a picture goes to the language model, as a view.

    It is a group of its own beside the views of the same person: a picture
    that leaves for a provider must not hide behind a picture on the screen.
    """
    entry = request_entry(
        request,
        action,
        via="ai_chat",
        camera=camera,
        object_id=event,
        details={"provider": provider},
    )
    get_view_recorder(request.app).record(entry, resource=f"ai_chat:{event}")


async def _append_grouped(
    request: Request, entry: NewActionLogEntry, resource: str | None
) -> None:
    """Append the entry when it is the first of its group."""
    key = group_key(entry, resource)
    grouping = get_view_grouping(request.app)
    if grouping.begin(key) and not await _append(request, entry):
        grouping.cancel(key)


async def action_log_dependency(request: Request) -> None:
    """Record the intent of the request before the handler runs.

    Strict routes refuse with 503 when the start cannot be stored. Everything
    else is handled by the middleware after the response.
    """
    route = request.scope.get("route")
    if route is None:
        return

    try:
        spec = lookup(request.method, route.path)
    except KeyError:
        logger.error(
            "Action log catalogue misses route %s %s", request.method, route.path
        )
        if request.method != "GET":
            raise HTTPException(
                status_code=500,
                detail="Route is missing from the action log catalogue",
            ) from None
        return

    # work it out here, inside the forwarded-for context
    request_ip(request)

    if spec is None:
        return

    spec = _as_probe(request, _as_download(request, spec))
    if spec.action.startswith("download.") and is_head_request(request):
        # nginx sends only the headers, so nothing leaves the system
        return

    if spec.special == SPECIAL_CHAT:
        # each tool writes what it does; only a refusal is written here
        return

    if spec.special is not None:
        # logged by a dedicated handler, or deferred to a later part; never
        # a generic denial entry here
        setattr(request.state, SPEC_STATE_KEY, SKIP)
        return

    setattr(request.state, SPEC_STATE_KEY, spec)
    is_restart = spec.action == "system.restart"
    if spec.type != STRICT and not is_restart:
        return

    # rights come first: a caller who may not do this gets a refusal, not
    # "log unavailable", and one denied entry instead of a start and a finish
    rights_check: RightsCheck | None = getattr(
        request.app.state, "action_log_rights_check", None
    )
    if rights_check is not None:
        await rights_check(request)

    if is_restart:
        # recorded before the call, which ends the process
        await _append(request, _build_entry(request, spec, phase="single", result="ok"))
        setattr(request.state, RESTART_LOGGED_STATE_KEY, True)
        return

    if spec.reads_body:
        setattr(request.state, BODY_STATE_KEY, await _read_json_body(request))

    if spec.handler_writes:
        return

    request_id = uuid.uuid4().hex
    start = _build_entry(
        request,
        spec,
        phase="start",
        result="ok",
        request_id=request_id,
        details=_request_details(request, spec, spec.action),
    )
    if not await _append(request, start):
        setattr(request.state, SPEC_STATE_KEY, SKIP)
        raise _unavailable()

    setattr(request.state, PENDING_STATE_KEY, request_id)


async def _finish_strict(
    request: Request, spec: ActionSpec, request_id: str, status_code: int
) -> None:
    """Write the `finish` entry and the camera entries of a settings change."""
    result = _result_for_status(spec.action, status_code)
    if getattr(request.state, DENIED_STATE_KEY, False):
        result = "denied"

    entries = [
        _build_entry(
            request,
            spec,
            phase="finish",
            result=result,
            request_id=request_id,
            details=getattr(request.state, FINISH_DETAILS_STATE_KEY, None),
        )
    ]
    for action, camera, details in getattr(request.state, CAMERA_CHANGES_STATE_KEY, []):
        entry = _build_entry(
            request,
            spec,
            phase="single",
            result=result,
            action=action,
            request_id=request_id,
            details=details,
        )
        entries.append(replace(entry, camera=camera))

    await _append(request, *entries)


def _record_view(request: Request, spec: ActionSpec, status_code: int) -> None:
    """Record a view or its refusal, without waiting for the log."""
    if spec.action == "view.images" and status_code == 404:
        # the page asks for pictures that may not exist, and nothing was shown
        return
    result = _result_for_status(spec.action, status_code)
    if getattr(request.state, NO_PICTURE_STATE_KEY, False):
        result = "error"
    action = "access.denied" if result == "denied" else spec.action
    # only the archive has an end that the server knows
    has_finish = action == "view.archive" and result == "ok"
    entry = _build_entry(
        request,
        spec,
        phase="start" if has_finish else "single",
        result=result,
        action=action,
        request_id=uuid.uuid4().hex if has_finish else None,
        details=_request_details(request, spec, action),
    )
    if is_own_read(entry):
        return
    if action == "view.live" and camera_is_silent(request.app, entry.camera):
        entry = replace(entry, details={**(entry.details or {}), "no_signal": True})
    if action == "view.images":
        # the entry stands for all pictures of the group, not for the first
        entry = replace(entry, object_id=None)
    get_view_recorder(request.app).record(
        entry,
        resource=(
            f"{request.method} {_route_path(request)}" if result == "denied" else None
        ),
    )


def _record_pictures(request: Request) -> None:
    """Record pictures inside a list, which is not a view by its route."""
    for camera in sorted(getattr(request.state, PICTURES_STATE_KEY, ())):
        entry = _build_entry(
            request, ActionSpec("view.images"), phase="single", result="ok"
        )
        get_view_recorder(request.app).record(replace(entry, camera=camera))


async def action_log_middleware_hook(request: Request, status_code: int) -> None:
    """Write the action log entries for a finished request.

    Strict routes get their `finish` entry, also when the handler raised; mild
    catalogued routes get a single entry; refused requests get one denied
    entry per person, resource, and camera (design section 1.3).
    """
    spec = getattr(request.state, SPEC_STATE_KEY, None)
    if isinstance(spec, ActionSpec) and spec.action.startswith("view."):
        _record_view(request, spec, status_code)
        return

    await flush_failed_logins(request.app)

    if spec is SKIP or hasattr(request.state, WRITTEN_STATE_KEY):
        return

    if spec is None:
        if status_code < 400:
            _record_pictures(request)
        if status_code not in (401, 403):
            return
        # a refused route that is not logged otherwise
        spec = ActionSpec("access.denied", camera_param="camera_name")

    request_id = getattr(request.state, PENDING_STATE_KEY, None)
    if request_id is not None:
        await _finish_strict(request, spec, request_id, status_code)
        return

    action = spec.action
    result = _result_for_status(action, status_code)

    if action == "system.restart" and result != "denied":
        if status_code < 400 and hasattr(request.state, RESTART_LOGGED_STATE_KEY):
            return
        await _append(
            request, _build_entry(request, spec, phase="single", result=result)
        )
        return

    if result == "denied" and spec.type == MILD:
        # a refused probe or restart is an access denial, not the action
        action = "access.denied"

    entry = _build_entry(
        request,
        spec,
        phase="single",
        result=result,
        action=action,
        details=_request_details(request, spec, action),
    )
    if result == "denied" or action == "config.read":
        await _append_grouped(
            request, entry, f"{request.method} {_route_path(request)}"
        )
    else:
        await _append(request, entry)


def log_auth_event(
    log: Any,
    *,
    action: str,
    username: str | None,
    role: str | None,
    ip: str | None,
    result: str,
    details: dict[str, Any] | None = None,
) -> bool:
    """Write a sign-in or sign-out entry; False when it was not stored.

    Failures are logged and swallowed: auth must continue when the log is
    down (design section 5).
    """
    try:
        log.append(
            NewActionLogEntry(
                ts_ms=int(time.time() * 1000),
                actor_kind="user" if username else "unknown",
                actor=username,
                role=role,
                ip=ip,
                via="web",
                action=action,
                phase="single",
                result=result,
                details=details,
            )
        )
    except ActionLogError as err:
        logger.error("Unable to write action log entry: %s", err)
        return False
    return True


def log_nameless_logout(app: FastAPI, ip: str) -> None:
    """Record a sign-out without a session, grouped so it cannot flood."""
    grouping = get_view_grouping(app)
    key = ("auth.logout", ip)
    if grouping.begin(key) and not log_auth_event(
        app.action_log,  # type: ignore[attr-defined]
        action="auth.logout",
        username=None,
        role=None,
        ip=ip,
        result="denied",
    ):
        grouping.cancel(key)


def log_failed_login(app: FastAPI, ip: str, username: str | None, reason: str) -> None:
    """Record a failed sign-in, grouped per address (design section 1.3).

    Args:
        username: None for an unknown name, which is never stored: people
            sometimes type their password into the name field.
    """
    grouping = get_failed_login_grouping(app)
    _log_final_counts(app, grouping.close_expired())

    attempts = grouping.record(ip)
    if attempts is None:
        return

    details: dict[str, Any] = {"reason": reason}
    if attempts > FAILED_LOGIN_INDIVIDUAL_LIMIT:
        details["attempts"] = attempts
    log_auth_event(
        app.action_log,  # type: ignore[attr-defined]
        action="auth.login_failed",
        username=username,
        role=None,
        ip=ip,
        result="denied",
        details=details,
    )


def _log_final_counts(app: FastAPI, counts: list[tuple[str, int]]) -> None:
    for ip, attempts in counts:
        log_auth_event(
            app.action_log,  # type: ignore[attr-defined]
            action="auth.login_failed",
            username=None,
            role=None,
            ip=ip,
            result="denied",
            details={"attempts": attempts, "final": True},
        )


async def flush_failed_logins(app: FastAPI, *, everything: bool = False) -> None:
    """Write the final counts of ended windows, of all windows at shutdown."""
    grouping = get_failed_login_grouping(app)
    counts = grouping.close_all() if everything else grouping.close_expired()
    if counts:
        await asyncio.to_thread(_log_final_counts, app, counts)


def get_failed_login_grouping(app: FastAPI) -> FailedLoginGrouping:
    """The one failed sign-in grouping of the app."""
    grouping: FailedLoginGrouping = app.state.action_log_failed_logins
    return grouping


def get_view_recorder(app: FastAPI) -> ViewRecorder:
    """The one background writer for views of the app."""
    recorder: ViewRecorder = app.state.action_log_views
    return recorder


def get_view_grouping(app: FastAPI) -> ViewGrouping:
    """The one view and denial grouping of the app."""
    grouping: ViewGrouping = app.state.action_log_grouping
    return grouping


def setup_action_log(
    app: FastAPI, log: Any, rights_check: RightsCheck | None = None
) -> None:
    """Attach the log and its in-memory state to the app."""
    app.action_log = log  # type: ignore[attr-defined]
    app.state.action_log_grouping = ViewGrouping()
    app.state.action_log_views = ViewRecorder(
        lambda: app.action_log,  # type: ignore[attr-defined]
        app.state.action_log_grouping,
    )
    # files a person got recently, so a later part of one is no new download
    app.state.action_log_downloads = ViewGrouping()
    app.state.action_log_failed_logins = FailedLoginGrouping()
    app.state.action_log_rights_check = rights_check
