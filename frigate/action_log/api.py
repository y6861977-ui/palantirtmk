"""FastAPI integration for the action log.

The dependency runs after routing, so the route template is known
(`request.scope["route"]`). Strict actions (design type С) write a `start`
entry before the handler runs and refuse the request with 503 when the entry
cannot be stored; the middleware then appends a `finish` entry with the
result. Mild actions (type М) run regardless and get their entry after the
response. Viewing and access denials are grouped in memory by
user + address + action + camera, so a live monitor cannot flood the log;
the first request of a group writes immediately, later ones only extend the
group. Refinements such as finish entries for views land in part 4.
"""

import json
import logging
import os
import re
import time
import uuid
from typing import Any

from fastapi import HTTPException, Request
from starlette_context.ctx import context

from frigate.action_log import (
    ActionLogError,
    ActionLogWriteError,
    NewActionLogEntry,
)
from frigate.action_log.catalogue import MILD, ActionSpec, lookup
from frigate.action_log.storage import default_db_path

logger = logging.getLogger(__name__)

# a group closes after this much silence (design section 2)
GROUP_WINDOW_SECONDS = 600
# first failures per address in a window are logged individually, after that
# one summary entry with the count (design section 1.3)
FAILED_LOGIN_WINDOW_SECONDS = 600
FAILED_LOGIN_INDIVIDUAL_LIMIT = 5

SPEC_STATE_KEY = "action_log_spec"
PENDING_STATE_KEY = "action_log_pending"

_CAMERAS_KEY = re.compile(r"^cameras\.([^.]+)")


def actor_from_request(request: Request) -> tuple[str, str | None, str | None]:
    """Return (actor_kind, actor, role) for the authenticated caller."""
    username = request.headers.get("remote-user")
    role = request.headers.get("remote-role")

    if not username or username == "anonymous":
        return "internal_port", None, None

    return "user", username, role


def ip_from_request(request: Request) -> str | None:
    """Return the client address from the forwarded-for context, if known."""
    try:
        forwarded = context.get("X-Forwarded-For")
        if forwarded:
            return str(forwarded).split(",")[0].strip()
    except Exception:
        pass

    client = request.client
    return client.host if client else None


def _int_ms(value: Any) -> int | None:
    """Convert a path time parameter to integer milliseconds, if numeric."""
    try:
        return int(float(value) * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


class ViewGrouping:
    """In-memory first-write grouping for mild, high-frequency actions.

    Keyed by actor + address + action + camera. The first request of a group
    is logged immediately, so a crash cannot hide the fact that viewing
    happened; later requests only move the group deadline.
    """

    def __init__(self, window_seconds: int = GROUP_WINDOW_SECONDS) -> None:
        self._window = window_seconds
        self._groups: dict[tuple, float] = {}

    def should_log(self, key: tuple) -> bool:
        """Return True when the key starts a new group or its window passed."""
        now = time.monotonic()
        deadline = self._groups.get(key)
        self._groups[key] = now + self._window

        if deadline is None or now > deadline:
            return True

        # bound memory on long uptimes with many actors and cameras
        if len(self._groups) > 10000:
            self._groups = {k: v for k, v in self._groups.items() if v > now}
            self._groups[key] = now + self._window

        return False


class FailedLoginGrouping:
    """Failed-login grouping per address (design section 1.3).

    The first FAILED_LOGIN_INDIVIDUAL_LIMIT failures in a window are logged
    individually; the next one writes a single summary entry with the count
    of failures in the window. Returns "entry" to write now, ("summary",
    count) for the summary entry, or None to stay silent.
    """

    def __init__(self) -> None:
        self._window_start: dict[str, float] = {}
        self._counts: dict[str, int] = {}
        self._summarized: dict[str, bool] = {}

    def record(self, ip: str) -> tuple[str, int | None] | None:
        """Classify one failed login from an address."""
        now = time.monotonic()
        started = self._window_start.get(ip)

        if started is None or now - started > FAILED_LOGIN_WINDOW_SECONDS:
            self._window_start[ip] = now
            self._counts[ip] = 1
            self._summarized[ip] = False
            return "entry", None

        self._counts[ip] += 1
        count = self._counts[ip]

        if count <= FAILED_LOGIN_INDIVIDUAL_LIMIT:
            return "entry", None

        if not self._summarized[ip]:
            self._summarized[ip] = True
            return "summary", count

        return None


def database_path_targets_action_log(path_value: Any) -> bool:
    """Return True when a config database.path value points at the log file."""
    if not isinstance(path_value, str) or not path_value:
        return False

    try:
        return os.path.realpath(path_value) == os.path.realpath(default_db_path())
    except OSError:
        return False


def requested_config_paths(paths: list[str], config_data: Any) -> list[str]:
    """Collect config paths a config/set request touches.

    Covers the query string (dotted keys) and a nested config_data body.
    """
    collected = [path for path in paths if path]

    if isinstance(config_data, dict):
        collected.extend(_flatten_config_paths(config_data))

    return collected


def _flatten_config_paths(config_data: dict, prefix: str = "") -> list[str]:
    paths = []
    for key, value in config_data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        paths.append(path)
        if isinstance(value, dict):
            paths.extend(_flatten_config_paths(value, path))
    return paths


def changed_cameras(paths: list[str]) -> dict[str, list[str]]:
    """Map camera names to the config field paths that touch them."""
    cameras: dict[str, list[str]] = {}
    for path in paths:
        match = _CAMERAS_KEY.match(path)
        if match:
            cameras.setdefault(match.group(1), []).append(path)
    return cameras


def config_path_refusal(request: Request, config_data: Any) -> str | None:
    """Return a refusal message when a request points database.path at the log."""
    for key in request.query_params.keys():
        if key == "database.path" and database_path_targets_action_log(
            request.query_params.get(key)
        ):
            return (
                "database.path must not point at the action log file: "
                f"{default_db_path()}"
            )

    if isinstance(config_data, dict):
        database = config_data.get("database")
        if isinstance(database, dict) and database_path_targets_action_log(
            database.get("path")
        ):
            return (
                "database.path must not point at the action log file: "
                f"{default_db_path()}"
            )

    return None


def _config_data_from_body(raw_body: bytes) -> Any:
    """Parse a config/set JSON body for its config_data, if present."""
    try:
        parsed = json.loads(raw_body)
    except ValueError:
        return None

    if isinstance(parsed, dict):
        return parsed.get("config_data")

    return None


def _build_entry(
    request: Request,
    spec: ActionSpec,
    *,
    phase: str,
    result: str,
    request_id: str | None = None,
    details: dict[str, Any] | None = None,
    action: str | None = None,
) -> NewActionLogEntry:
    """Assemble a log entry from the request and the catalogue spec."""
    actor_kind, actor, role = actor_from_request(request)
    params = request.path_params

    range_start = range_end = None
    if spec.range_params:
        range_start = _int_ms(params.get(spec.range_params[0]))
        range_end = _int_ms(params.get(spec.range_params[1]))

    return NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=ip_from_request(request),
        via="web",
        action=action or spec.action,
        phase=phase,
        result=result,
        camera=params.get(spec.camera_param) if spec.camera_param else None,
        object_id=params.get(spec.object_param) if spec.object_param else None,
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


def _group_key(request: Request, action: str, camera_param: str | None) -> tuple:
    actor_kind, actor, _ = actor_from_request(request)
    camera = request.path_params.get(camera_param) if camera_param else None
    return (actor_kind, actor, ip_from_request(request), action, camera)


def _get_grouping(request: Request) -> ViewGrouping:
    grouping = getattr(request.app.state, "action_log_grouping", None)
    if grouping is None:
        grouping = ViewGrouping()
        request.app.state.action_log_grouping = grouping
    return grouping


async def _append_best_effort(request: Request, entry: NewActionLogEntry) -> None:
    """Append without blocking the event loop; failures are logged."""
    try:
        await request.app.action_log.append_async(entry)
    except ActionLogError as err:
        logger.error("Unable to write action log entry: %s", err)


async def action_log_dependency(request: Request) -> None:
    """Record the intent of the request before the handler runs.

    Strict routes write their `start` entry here and refuse with 503 when it
    cannot be stored. Everything else is handled by the middleware after the
    response.
    """
    route = request.scope.get("route")
    if route is None:
        return

    try:
        spec = lookup(request.method, route.path)
    except KeyError:
        logger.error(
            "Action log catalogue misses route %s %s",
            request.method,
            route.path,
        )
        return

    if spec is None or spec.special is not None:
        return

    config_data = None
    if spec.action == "config.change":
        config_data = _config_data_from_body(await request.body())
        refusal = config_path_refusal(request, config_data)
        if refusal:
            # best effort: the attempt itself belongs in the log
            await _append_best_effort(
                request,
                _build_entry(request, spec, phase="single", result="denied"),
            )
            raise HTTPException(status_code=400, detail=refusal)

    if spec.type == MILD:
        setattr(request.state, SPEC_STATE_KEY, spec)
        return

    request_id = uuid.uuid4().hex
    actor_kind, actor, role = actor_from_request(request)

    try:
        # append blocks on disk: never run it on the event loop
        await request.app.action_log.append_async(
            _build_entry(
                request,
                spec,
                phase="start",
                result="ok",
                request_id=request_id,
            )
        )

        # cameras.* updates also produce camera.change entries with the
        # changed field paths (design section 1.3); values are never copied
        if config_data is not None:
            paths = requested_config_paths(
                list(request.query_params.keys()), config_data
            )
            for camera, fields in changed_cameras(paths).items():
                await _append_best_effort(
                    request,
                    NewActionLogEntry(
                        ts_ms=int(time.time() * 1000),
                        actor_kind=actor_kind,
                        actor=actor,
                        role=role,
                        ip=ip_from_request(request),
                        via="web",
                        action="camera.change",
                        phase="single",
                        result="ok",
                        camera=camera,
                        request_id=request_id,
                        details={"fields": fields},
                    ),
                )
    except ActionLogWriteError as err:
        raise HTTPException(
            status_code=503,
            detail="Action log unavailable, action cancelled",
        ) from err
    except ActionLogError as err:
        logger.error("Unable to write action log start entry: %s", err)
        raise HTTPException(
            status_code=503,
            detail="Action log unavailable, action cancelled",
        ) from err

    setattr(request.state, PENDING_STATE_KEY, (spec, request_id))


async def action_log_middleware_hook(request: Request, status_code: int) -> None:
    """Write the action log entries for a finished request.

    Strict routes get their `finish` entry; mild catalogued routes get a
    grouped single entry; refused requests to routes with no entry get a
    grouped access.denied entry. Appends go through the thread pool: append
    blocks on disk.
    """
    pending = getattr(request.state, PENDING_STATE_KEY, None)

    if isinstance(pending, tuple):
        spec, request_id = pending
        if getattr(request.state, "action_log_denied", False):
            result = "denied"
        else:
            result = _result_for_status(spec.action, status_code)
        try:
            await request.app.action_log.append_async(
                _build_entry(
                    request,
                    spec,
                    phase="finish",
                    result=result,
                    request_id=request_id,
                )
            )
        except ActionLogError as err:
            logger.error("Unable to write action log finish entry: %s", err)
        return

    spec = getattr(request.state, SPEC_STATE_KEY, None)

    if isinstance(spec, ActionSpec):
        if spec.action.startswith("view.") or spec.action == "access.denied":
            key = _group_key(request, spec.action, spec.camera_param)
            if not _get_grouping(request).should_log(key):
                return

        action = spec.action
        result = _result_for_status(action, status_code)
        if result == "denied" and not action.startswith("view."):
            # a refused probe or restart is an access denial, not the action
            action = "access.denied"

        try:
            await request.app.action_log.append_async(
                _build_entry(
                    request, spec, phase="single", result=result, action=action
                )
            )
        except ActionLogError as err:
            logger.error("Unable to write action log entry: %s", err)
        return

    if status_code in (401, 403):
        spec = ActionSpec(action="access.denied", type=MILD)
        key = _group_key(request, spec.action, None)
        if _get_grouping(request).should_log(key):
            await _append_best_effort(
                request,
                _build_entry(request, spec, phase="single", result="denied"),
            )


def log_auth_event(
    log: Any,
    *,
    action: str,
    username: str | None,
    role: str | None,
    ip: str | None,
    result: str,
    details: dict[str, Any] | None = None,
) -> None:
    """Write a sign-in or sign-out entry from the auth handlers.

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


def get_failed_login_grouping(request: Request) -> FailedLoginGrouping:
    grouping = getattr(request.app.state, "action_log_failed_logins", None)
    if grouping is None:
        grouping = FailedLoginGrouping()
        request.app.state.action_log_failed_logins = grouping
    return grouping
