"""Command logging for the action log: exports, chat, WebSocket, MQTT.

Exports record their initiator: the start entry is written before the job
is queued, with the user and the way the request arrived, and the finish
entry is written by the job itself, so a failing ffmpeg, a cancelled job,
or a restart in the middle all get their result (design sections 1.1 and
1.3). AI chat is strict: while the log is broken, chat cannot change
cameras or create exports. WebSocket commands are strict too and take the
name only from the verified connection, never from the message. MQTT
commands are mild and carry no name (design section 1.4).
"""

import logging
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from frigate.action_log import (
    ActionLogError,
    ActionLogWriteError,
    NewActionLogEntry,
)
from frigate.action_log.api import actor_from_request, request_ip


def _request_ip_safe(request: Any) -> str | None:
    """The client address, or None for hand-built request stand-ins."""
    try:
        return request_ip(request)
    except AttributeError:
        return None


logger = logging.getLogger(__name__)

RESULT_OK = "ok"
RESULT_ERROR = "error"
RESULT_DENIED = "denied"
RESULT_ISSUED = "issued"

VIA_AI_CHAT = "ai_chat"
VIA_MQTT = "mqtt"
VIA_WS = "ws"


@dataclass(frozen=True)
class ExportContext:
    """Who started an export, remembered until the job finishes."""

    actor_kind: str
    actor: str | None
    role: str | None
    ip: str | None
    via: str
    request_id: str
    camera: str
    name: str | None
    export_case_id: str | None
    range_start: int | None = None
    range_end: int | None = None


class ExportInitiatorRegistry:
    """Maps export job ids to their initiator until the job finishes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._contexts: dict[str, ExportContext] = {}

    def register(self, job_id: str, context: ExportContext) -> None:
        with self._lock:
            self._contexts[job_id] = context

    def pop(self, job_id: str) -> ExportContext | None:
        with self._lock:
            return self._contexts.pop(job_id, None)

    def get(self, job_id: str) -> ExportContext | None:
        with self._lock:
            return self._contexts.get(job_id)


# one process queues and runs the exports, a module-level registry is right
export_initiators = ExportInitiatorRegistry()

# the action log of the running app, set by FrigateApp at startup; the job
# workers and reaper have no request to read it from
_log: Any = None


def set_log(log: Any) -> None:
    global _log
    _log = log


def get_log() -> Any:
    return _log


def _entry(
    context: ExportContext,
    *,
    phase: str,
    result: str,
    ts_ms: int,
    details: dict[str, Any] | None = None,
) -> NewActionLogEntry:
    return NewActionLogEntry(
        ts_ms=ts_ms,
        actor_kind=context.actor_kind,
        actor=context.actor,
        role=context.role,
        ip=context.ip,
        via=context.via,
        action="export.create",
        phase=phase,
        result=result,
        camera=context.camera or None,
        object_id=context.request_id if phase == "start" else None,
        range_start=context.range_start,
        range_end=context.range_end,
        request_id=context.request_id,
        details=details,
    )


def _seconds_to_ms(value: Any) -> int | None:
    """Seconds to milliseconds, None when out of the 64-bit range."""
    try:
        ms = int(float(value) * 1000)
    except (TypeError, ValueError, OverflowError):
        return None
    if not -(2**63) <= ms <= 2**63 - 1:
        return None
    return ms


def build_export_context(
    request: Any,
    *,
    camera: str,
    name: str | None,
    export_case_id: str | None,
    via: str,
    start_time: Any = None,
    end_time: Any = None,
) -> ExportContext:
    """Capture who is starting an export; the name never comes from a tool."""
    actor_kind, actor, role = actor_from_request(request)

    return ExportContext(
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=_request_ip_safe(request),
        via=via,
        request_id=uuid.uuid4().hex,
        camera=camera,
        name=name,
        export_case_id=export_case_id,
        range_start=_seconds_to_ms(start_time),
        range_end=_seconds_to_ms(end_time),
    )


def export_start_details(context: ExportContext) -> dict[str, Any]:
    details: dict[str, Any] = {}
    if context.name:
        details["name"] = context.name
    if context.export_case_id:
        details["case"] = context.export_case_id
    return details


def export_start_entry(context: ExportContext) -> NewActionLogEntry:
    """The start entry for an export, for batch appends."""
    return _entry(
        context,
        phase="start",
        result=RESULT_OK,
        ts_ms=int(time.time() * 1000),
        details=export_start_details(context),
    )


def write_export_start(log: Any, context: ExportContext) -> None:
    """Strict: raises ActionLogWriteError, so the caller refuses the export."""
    log.append(
        _entry(
            context,
            phase="start",
            result=RESULT_OK,
            ts_ms=int(time.time() * 1000),
            details=export_start_details(context),
        )
    )


def _result_for_status(status: Any) -> str:
    name = getattr(status, "value", status)
    if name == "success":
        return RESULT_OK
    if name == "cancelled":
        return RESULT_DENIED
    return RESULT_ERROR


def write_export_finish(log: Any, job_id: str, status: Any) -> None:
    """Finish entry for a completed, cancelled, or dead export job."""
    if log is None:
        export_initiators.pop(job_id)
        return
    context = export_initiators.pop(job_id)
    if context is None:
        # the start entry belongs to a previous session (the program was
        # restarted in the middle); pair the finish by the export number
        context = ExportContext(
            actor_kind="system",
            actor=None,
            role=None,
            ip=None,
            via="system",
            request_id=uuid.uuid4().hex,
            camera="",
            name=None,
            export_case_id=None,
        )

    try:
        log.append(
            _entry(
                context,
                phase="finish",
                result=_result_for_status(status),
                ts_ms=int(time.time() * 1000),
                details={"export_id": job_id},
            )
        )
    except ActionLogError as err:
        logger.error("Unable to write action log finish entry: %s", err)


def write_reaped_export_finish(log: Any, export_id: str) -> None:
    """Finish/error entry for exports left in progress by a crashed session."""
    if log is None:
        return
    context = ExportContext(
        actor_kind="system",
        actor=None,
        role=None,
        ip=None,
        via="system",
        request_id=uuid.uuid4().hex,
        camera="",
        name=None,
        export_case_id=None,
    )
    try:
        log.append(
            _entry(
                context,
                phase="finish",
                result=RESULT_ERROR,
                ts_ms=int(time.time() * 1000),
                details={"export_id": export_id, "interrupted": True},
            )
        )
    except ActionLogError as err:
        logger.error("Unable to write action log finish entry: %s", err)


@contextmanager
def refuse_without_log(request: Any, entry: NewActionLogEntry) -> Iterator[None]:
    """Strict gate: refuse the action when the entry cannot be stored.

    Raises ActionLogWriteError, which the API layer turns into a 503; the
    action has not run at that point.
    """
    request.app.action_log.append(entry)
    yield


def chat_guard_entry(
    request: Any, action: str, camera: str | None
) -> NewActionLogEntry:
    """Entry for a strict AI chat action; the actor comes from the session."""
    actor_kind, actor, role = actor_from_request(request)

    return NewActionLogEntry(
        ts_ms=int(time.time() * 1000),
        actor_kind=actor_kind,
        actor=actor,
        role=role,
        ip=_request_ip_safe(request),
        via=VIA_AI_CHAT,
        action=action,
        phase="single",
        result=RESULT_OK,
        camera=camera,
    )


def chat_action_guard(action: str, *, camera_from_body: bool = False) -> Any:
    """Strict dependency for AI chat routes (design section 5).

    While the log is broken the route answers 503 and nothing runs. The
    actor comes only from the verified session, never from the message.
    """

    async def guard(request: "Request") -> None:
        from fastapi import HTTPException

        camera = None
        if camera_from_body:
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                try:
                    import json

                    body = json.loads(await request.body())
                    if isinstance(body, dict):
                        camera = body.get("camera")
                except ValueError:
                    camera = None
            if not isinstance(camera, str) or not camera:
                camera = None

        try:
            await request.app.action_log.append_async(
                chat_guard_entry(request, action, camera)
            )
        except ActionLogWriteError as err:
            raise HTTPException(
                status_code=503,
                detail="Action log unavailable, action cancelled",
            ) from err
        except ActionLogError as err:
            logger.error("Unable to write action log entry: %s", err)
            raise HTTPException(
                status_code=503,
                detail="Action log unavailable, action cancelled",
            ) from err

    return guard


def _command_camera_and_function(topic: str) -> tuple[str | None, str | None]:
    """Camera and function of a command topic, None for non-commands."""
    parts = topic.split("/")

    if topic == "restart":
        return None, "restart"
    if topic.endswith("ptz") and len(parts) == 2:
        return parts[0], "ptz"
    if topic.endswith("set") and len(parts) in (3, 4):
        return parts[0], parts[-2]
    if topic.endswith("suspend") and len(parts) == 3:
        return parts[0], parts[-2]
    return None, None


def _safe_value(payload: Any) -> str | None:
    """A short string value (ON/OFF and the like), never a secret shape."""
    if isinstance(payload, bool):
        return "ON" if payload else "OFF"
    if isinstance(payload, (int, float)):
        return str(payload)
    if isinstance(payload, str) and payload and len(payload) <= 100:
        return payload
    return None


def log_ws_command(log: Any, environ: Any, topic: str, payload: Any) -> bool:
    """Record a WebSocket command; False means the command is refused.

    Strict: while the log is broken the command is not passed on. The name
    comes only from the verified connection headers, never from the message.
    """
    camera, function = _command_camera_and_function(topic)
    if function is None:
        return True

    if environ is not None:
        username = environ.get("HTTP_REMOTE_USER")
        role = environ.get("HTTP_REMOTE_ROLE")
        if username and username != "anonymous":
            actor_kind, actor = "user", username
        else:
            actor_kind, actor = "internal_port", None
        ip = environ.get("REMOTE_ADDR")
    else:
        actor_kind, actor, role, ip = "internal_port", None, None, None

    details = {"function": function}
    value = _safe_value(payload)
    if value is not None:
        details["value"] = value

    if log is None:
        # not wired into a running app (tests, standalone tools): allow
        return True

    try:
        log.append(
            NewActionLogEntry(
                ts_ms=int(time.time() * 1000),
                actor_kind=actor_kind,
                actor=actor,
                role=role,
                ip=ip,
                via=VIA_WS,
                action="system.restart" if function == "restart" else "camera.command",
                phase="single",
                result=RESULT_OK,
                camera=camera,
                details=details,
            )
        )
    except ActionLogError as err:
        logger.error("Refusing WebSocket command %s: cannot be logged: %s", topic, err)
        return False

    return True


def log_mqtt_command(log: Any, topic: str, payload: Any) -> None:
    """Record an MQTT command, mild: never blocks, never carries a name."""
    if topic == "onConnect":
        return

    camera, function = _command_camera_and_function(topic)
    if function is None:
        return

    details = {"topic": topic}
    value = _safe_value(payload)
    if value is not None:
        details["value"] = value

    try:
        if log is None:
            return
        log.append(
            NewActionLogEntry(
                ts_ms=int(time.time() * 1000),
                actor_kind="mqtt",
                actor=None,
                role=None,
                ip=None,
                via=VIA_MQTT,
                action="system.restart" if function == "restart" else "camera.command",
                phase="single",
                result=RESULT_OK,
                camera=camera,
                details=details,
            )
        )
    except ActionLogError as err:
        logger.error("Unable to write action log entry: %s", err)
