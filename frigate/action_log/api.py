"""FastAPI integration for the action log.

The dependency runs first among the app dependencies, right after routing,
so the route template is known (`request.scope["route"]`). Strict actions
(design type С) write a `start` entry before any other check and refuse
with 503 when the entry cannot be stored; the middleware then appends a
`finish` entry with the result, including on handler exceptions. Mild
actions (type М) run regardless and get their entry after the response.
Viewing and access denials are grouped in memory: the first request of a
group writes immediately, later ones only extend the group, the group
closes after ten minutes of silence or one hour of age, and a failed
write never opens a group. Refinements such as finish entries for views
land in part 4.

The client address is worked out once per request with the same
trusted-proxy walk as the auth code and reused by the middleware, which
runs outside the forwarded-for context.
"""

import ipaddress
import json
import logging
import os
import re
import time
import uuid
from typing import Any

from fastapi import HTTPException, Request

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
# or after this much total age (design section 2)
GROUP_MAX_AGE_SECONDS = 3600
# first failures per address in a window are logged individually, after that
# one summary entry with the count (design section 1.3)
FAILED_LOGIN_WINDOW_SECONDS = 600
FAILED_LOGIN_INDIVIDUAL_LIMIT = 5

SPEC_STATE_KEY = "action_log_spec"
PENDING_STATE_KEY = "action_log_pending"
IP_STATE_KEY = "action_log_ip"
FINISH_DETAILS_STATE_KEY = "action_log_finish_details"
CAMERA_CHANGES_STATE_KEY = "action_log_camera_changes"
SKIP = "skip"

# at most this many ids are stored, with the total always included
IDS_IN_DETAILS_LIMIT = 100

_CAMERAS_KEY = re.compile(r"^cameras\.([^.]+)")


def actor_from_request(request: Request) -> tuple[str, str | None, str | None]:
    """Return (actor_kind, actor, role) for the authenticated caller.

    The headers are set by nginx from the verified auth subrequest; on the
    internal port they are anonymous.
    """
    username = request.headers.get("remote-user")
    role = request.headers.get("remote-role")

    if not username or username == "anonymous":
        return "internal_port", None, None

    return "user", username, role


def get_remote_addr(request: Request) -> str:
    """Client address with the same trusted-proxy walk as the auth code.

    Starts from the entry nginx appended and skips configured trusted
    proxies; anything that is not an IP address is ignored, so a client
    cannot put arbitrary text into the log.
    """
    direct_addr = request.client.host if request.client else None

    forwarded_for = request.headers.get("x-forwarded-for")
    if not forwarded_for:
        return direct_addr or "127.0.0.1"

    route = list(reversed(forwarded_for.split(",")))
    trusted_proxies = [
        ipaddress.ip_network(proxy, strict=False)
        for proxy in request.app.frigate_config.auth.trusted_proxies
    ]

    for addr in route:
        try:
            ip = ipaddress.ip_address(addr.strip())
        except ValueError:
            logger.debug("Invalid address in X-Forwarded-For header")
            return direct_addr or "127.0.0.1"

        trusted = any(
            ip.version == proxy.version and ip in proxy for proxy in trusted_proxies
        )
        if not trusted:
            return str(ip)

    return direct_addr or "127.0.0.1"


def request_ip(request: Request) -> str:
    """The address worked out by the dependency, or computed on the spot."""
    ip = getattr(request.state, IP_STATE_KEY, None)
    if ip is not None:
        return str(ip)
    return get_remote_addr(request)


def _int_ms(value: Any) -> int | None:
    """Convert a path time parameter to integer milliseconds, if numeric."""
    try:
        return int(float(value) * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


class ViewGrouping:
    """In-memory first-write grouping for mild, high-frequency actions.

    Keyed by the caller. A group opens with the first successful write, so
    a failed write can never swallow the views that follow. It closes after
    the silence window or when it reaches its maximum age.
    """

    def __init__(
        self,
        window_seconds: int = GROUP_WINDOW_SECONDS,
        max_age_seconds: int = GROUP_MAX_AGE_SECONDS,
    ) -> None:
        self._window = window_seconds
        self._max_age = max_age_seconds
        self._groups: dict[tuple, tuple[float, float]] = {}

    def peek(self, key: tuple) -> bool:
        """Return True when the key may write: new group or an expired one."""
        now = time.monotonic()
        group = self._groups.get(key)

        if group is None:
            return True

        created, deadline = group
        return now > deadline or now - created > self._max_age

    def commit(self, key: tuple) -> None:
        """Open or extend the group; call only after a successful write."""
        now = time.monotonic()
        group = self._groups.get(key)
        created = group[0] if group is not None else now
        self._groups[key] = (created, now + self._window)

        if len(self._groups) > 10000:
            self._groups = {
                k: v for k, v in self._groups.items() if now - v[0] <= self._max_age
            }


class FailedLoginGrouping:
    """Failed-login grouping per address (design section 1.3).

    The first FAILED_LOGIN_INDIVIDUAL_LIMIT failures in a window are logged
    individually; the next one writes one summary entry with the count so
    far. When the window closes and more than the limit failed, the closing
    summary carries the final count. Returns a list of ("entry", None) and
    ("summary", count) items, empty to stay silent.
    """

    def __init__(self) -> None:
        self._window_start: dict[str, float] = {}
        self._counts: dict[str, int] = {}
        self._summarized: dict[str, bool] = {}

    def record(self, ip: str) -> list[tuple[str, int | None]]:
        """Classify one failed login from an address."""
        now = time.monotonic()
        started = self._window_start.get(ip)

        if started is None or now - started > FAILED_LOGIN_WINDOW_SECONDS:
            outcomes: list[tuple[str, int | None]] = []
            previous = self._counts.get(ip, 0)
            if started is not None and previous > FAILED_LOGIN_INDIVIDUAL_LIMIT:
                # the window closed: the final count belongs in the log
                outcomes.append(("summary", previous))

            self._window_start[ip] = now
            self._counts[ip] = 1
            self._summarized[ip] = False
            outcomes.append(("entry", None))
            return outcomes

        self._counts[ip] += 1
        count = self._counts[ip]

        if count <= FAILED_LOGIN_INDIVIDUAL_LIMIT:
            return [("entry", None)]

        if not self._summarized[ip]:
            self._summarized[ip] = True
            return [("summary", count)]

        return []


def database_path_targets_action_log(path_value: Any) -> bool:
    """Return True when a config database.path value points at the log."""
    if not isinstance(path_value, str) or not path_value:
        return False

    try:
        resolved = os.path.realpath(path_value)
        return resolved == os.path.realpath(default_db_path()) or resolved.startswith(
            os.path.realpath(os.path.dirname(default_db_path())) + os.sep
        )
    except OSError:
        return False


def requested_config_paths(paths: list[str], config_data: Any) -> list[str]:
    """Collect config paths a config request touches.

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


def updates_target_action_log(updates: dict[str, Any]) -> str | None:
    """Check parsed config updates for a database.path at the log.

    One place for both config routes: keys may be dotted paths with a
    string value, or a database section holding a dict, including values
    written as a dict literal in the query string.
    """
    import ast

    for key, value in updates.items():
        candidates: list[Any] = []
        if key == "database.path" or key.startswith("database.path."):
            candidates.append(value)
        elif key == "database" or key.startswith("database."):
            if isinstance(value, dict):
                candidates.append(value.get("path"))
            elif isinstance(value, str):
                try:
                    parsed = ast.literal_eval(value)
                except (ValueError, SyntaxError):
                    parsed = None
                if isinstance(parsed, dict):
                    candidates.append(parsed.get("path"))

        for candidate in candidates:
            if database_path_targets_action_log(candidate):
                return (
                    "database.path must not point inside the action log "
                    f"directory: {os.path.dirname(default_db_path())}"
                )

    return None


def config_path_refusal(request: Request, config_data: Any) -> str | None:
    """Refuse when a config/set request points database.path at the log."""
    parsed: dict[str, Any] = dict(request.query_params)
    if isinstance(config_data, dict):
        for path in _flatten_config_paths(config_data):
            parsed[path] = _get_path_value(config_data, path)

    return updates_target_action_log(parsed)


def _get_path_value(config_data: dict, dotted: str) -> Any:
    current: Any = config_data
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _config_data_from_body(raw_body: bytes) -> Any:
    """Parse a config/set JSON body for its config_data, if present."""
    try:
        parsed = json.loads(raw_body)
    except ValueError:
        return None

    if isinstance(parsed, dict):
        return parsed.get("config_data")

    return None


async def _json_body(request: Request) -> Any:
    """Return the parsed JSON body, if there is one."""
    try:
        return json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None


def _limited_ids(ids: list[Any]) -> dict[str, Any]:
    """Ids for entry details: at most IDS_IN_DETAILS_LIMIT plus the total."""
    limited = [str(i) for i in ids[:IDS_IN_DETAILS_LIMIT]]
    details: dict[str, Any] = {"ids": limited, "total": len(ids)}
    return details


def _start_details(request: Request, spec: ActionSpec, body: Any) -> dict | None:
    """Details the start entry can carry before the handler runs."""
    params = request.path_params

    if spec.action == "user.create" and isinstance(body, dict):
        return {"user": body.get("username"), "role": body.get("role")}
    if spec.action == "user.role" and isinstance(body, dict):
        return {"role": body.get("role")}
    if spec.action == "camera.command":
        details = {"function": params.get("feature")}
        if params.get("sub_command"):
            details["sub_command"] = params["sub_command"]
        value = request.query_params.get("value") or request.query_params.get(
            params.get("feature", ""), ""
        )
        if value and len(value) <= 100:
            details["value"] = value
        return details
    if spec.action in ("event.delete", "export.delete", "video.delete"):
        ids = None
        if isinstance(body, dict):
            ids = body.get("event_ids") or body.get("ids")
        if isinstance(ids, list):
            return _limited_ids(ids)
    if spec.action == "export.create" and request.url.path.endswith("/batch"):
        if isinstance(body, list):
            return {"items": len(body)}
        if isinstance(body, dict) and isinstance(body.get("exports"), list):
            return {"items": len(body["exports"])}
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
        ip=request_ip(request),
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


def _group_key(request: Request, action: str, camera: str | None, result: str) -> tuple:
    actor_kind, actor, _ = actor_from_request(request)
    return (actor_kind, actor, request_ip(request), action, camera, result)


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

    Runs before the admin check, so a refused strict action still gets its
    entry pair with result `denied` (design section 1.6). Strict routes
    refuse with 503 when the start cannot be stored. Everything else is
    handled by the middleware after the response.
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
        if request.method != "GET":
            raise HTTPException(
                status_code=500,
                detail="Route is missing from the action log catalogue",
            ) from None
        return

    request.state.action_log_ip = get_remote_addr(request)

    if spec is None:
        return

    if spec.special is not None:
        # logged by a dedicated handler, or deferred to a later part; never
        # a generic denial entry here
        setattr(request.state, SPEC_STATE_KEY, SKIP)
        return

    body = None
    if spec.action == "config.change":
        body = await request.body()
        config_data = _config_data_from_body(body)
        refusal = config_path_refusal(request, config_data)
        if refusal:
            # best effort: the attempt itself belongs in the log
            await _append_best_effort(
                request,
                _build_entry(request, spec, phase="single", result="denied"),
            )
            raise HTTPException(status_code=400, detail=refusal)

        paths = requested_config_paths(list(request.query_params.keys()), config_data)
        cameras = changed_cameras(paths)
        if cameras:
            setattr(request.state, CAMERA_CHANGES_STATE_KEY, cameras)

    if spec.type == MILD:
        if spec.action == "system.restart":
            _, _, role = actor_from_request(request)
            if role == "admin":
                # the design wants the restart recorded before the call;
                # only an admin can restart, so this entry is always true
                await _append_best_effort(
                    request,
                    _build_entry(request, spec, phase="single", result="ok"),
                )
                setattr(request.state, SPEC_STATE_KEY, SKIP)
                return
            # a role that cannot restart gets a denial, not a restart entry
            setattr(request.state, SPEC_STATE_KEY, spec)
            return
        setattr(request.state, SPEC_STATE_KEY, spec)
        return

    body = body if body is not None else await _json_body(request)
    start_details = _start_details(request, spec, body)
    request_id = uuid.uuid4().hex

    try:
        # append blocks on disk: never run it on the event loop
        await request.app.action_log.append_async(
            _build_entry(
                request,
                spec,
                phase="start",
                result="ok",
                request_id=request_id,
                details=start_details,
            )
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

    Strict routes get their `finish` entry, also when the handler raised;
    mild catalogued routes get a grouped single entry; refused requests to
    routes with no entry get a grouped access.denied entry keyed by person,
    resource kind, and camera (design section 1.3).
    """
    pending = getattr(request.state, PENDING_STATE_KEY, None)

    if isinstance(pending, tuple):
        spec, request_id = pending
        if getattr(request.state, "action_log_denied", False):
            result = "denied"
        else:
            result = _result_for_status(spec.action, status_code)

        handler_details = getattr(request.state, FINISH_DETAILS_STATE_KEY, None)
        details: dict[str, Any] | None = (
            dict(handler_details) if handler_details else None
        )

        camera_changes = getattr(request.state, CAMERA_CHANGES_STATE_KEY, None)
        if camera_changes and spec.action == "config.change":
            changed_fields = [f for fields in camera_changes.values() for f in fields]
            if details is None:
                details = {}
            details["fields"] = changed_fields[:200]
            if len(changed_fields) > 200:
                details["fields_total"] = len(changed_fields)

        try:
            await request.app.action_log.append_async(
                _build_entry(
                    request,
                    spec,
                    phase="finish",
                    result=result,
                    request_id=request_id,
                    details=details,
                )
            )
        except ActionLogError as err:
            logger.error("Unable to write action log finish entry: %s", err)

        # cameras.* updates also produce camera.change entries with the real
        # result (design section 1.3); values are never copied
        if camera_changes and status_code < 400:
            actor_kind, actor, role = actor_from_request(request)
            for camera, fields in camera_changes.items():
                await _append_best_effort(
                    request,
                    NewActionLogEntry(
                        ts_ms=int(time.time() * 1000),
                        actor_kind=actor_kind,
                        actor=actor,
                        role=role,
                        ip=request_ip(request),
                        via="web",
                        action="camera.change",
                        phase="single",
                        result=_result_for_status("camera.change", status_code),
                        camera=camera,
                        request_id=request_id,
                        details={"fields": fields[:200]},
                    ),
                )
        return

    spec = getattr(request.state, SPEC_STATE_KEY, None)

    if spec is SKIP:
        return

    if isinstance(spec, ActionSpec):
        action = spec.action
        result = _result_for_status(action, status_code)
        denial_details = None
        if result == "denied" and not action.startswith("view."):
            # a refused probe or restart is an access denial, not the action
            action = "access.denied"
            route = request.scope.get("route")
            if route is not None:
                denial_details = {"resource": route.path}

        camera = (
            request.path_params.get(spec.camera_param) if spec.camera_param else None
        )
        if action.startswith("view.") or action in ("access.denied", "config.read"):
            key = _group_key(request, action, camera, result)
            grouping = _get_grouping(request)
            if not grouping.peek(key):
                return
            try:
                await request.app.action_log.append_async(
                    _build_entry(
                        request,
                        spec,
                        phase="single",
                        result=result,
                        action=action,
                        details=denial_details,
                    )
                )
            except ActionLogError as err:
                logger.error("Unable to write action log entry: %s", err)
                return
            grouping.commit(key)
        else:
            await _append_best_effort(
                request,
                _build_entry(
                    request, spec, phase="single", result=result, action=action
                ),
            )
        return

    if status_code in (401, 403):
        route = request.scope.get("route")
        kind = route.path if route is not None else request.url.path
        camera = request.path_params.get("camera_name")
        # one entry per person (or address), kind, and camera (section 1.3)
        actor_kind, actor, _ = actor_from_request(request)
        person = actor if actor_kind == "user" else request_ip(request)
        key = (person, kind, camera, "denied")
        grouping = _get_grouping(request)
        if not grouping.peek(key):
            return
        denied_spec = ActionSpec(action="access.denied", type=MILD)
        try:
            await request.app.action_log.append_async(
                _build_entry(
                    request,
                    denied_spec,
                    phase="single",
                    result="denied",
                    details={"resource": kind, "camera": camera},
                )
            )
        except ActionLogError as err:
            logger.error("Unable to write action log entry: %s", err)
            return
        grouping.commit(key)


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


def get_view_grouping(request: Request) -> ViewGrouping:
    return _get_grouping(request)
