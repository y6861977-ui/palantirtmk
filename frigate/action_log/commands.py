"""Commands to cameras in the action log: WebSocket and MQTT.

Both write here, at their own entrance, before the dispatcher runs the
command. The dispatcher itself writes nothing: messages between the processes
and calls from the API arrive there too, which would give double entries and
lose the name (design section 1.1). The API and the AI chat write their
commands on the general path in frigate/action_log/api.py.

* WebSocket is strict: a command that cannot be recorded is not carried out.
  Only a restart is always possible, because it may be the repair. The person
  comes from the headers of the verified connection, never from the message.
* MQTT is mild: nobody would see a refusal, so automation goes on. There is no
  sender in a message, so the entry has no name.

An entry never repeats text of a message. A camera, zone, mask, or profile is
named only when the settings know it, and a value only when it is one of the
values the command understands; everything else is marked as unknown.
"""

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from frigate.action_log import (
    ActionLogError,
    ActionLogUnavailable,
    NewActionLogEntry,
)
from frigate.action_log.api import actor_from_headers, client_address
from frigate.action_log.command_values import command_value
from frigate.action_log.grouping import ViewGrouping
from frigate.action_log.views import ViewRecorder, group_key
from frigate.config import FrigateConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Command:
    """What a command topic asks for, in words that may be stored.

    Attributes:
        possible: False when nothing sensible can happen: the camera does not
            exist, or the value is a list or an object, which no command takes
            and which would break the MQTT connection as a state.
    """

    action: str
    camera: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    possible: bool = True

    @property
    def is_ptz(self) -> bool:
        return self.details.get("function") == "ptz"


def read_command(config: FrigateConfig, topic: str, payload: Any) -> Command:
    """Describe a topic for which Dispatcher.is_command_topic() is true."""
    parts = topic.split("/")
    if topic == "restart":
        return Command("system.restart")

    if len(parts) == 2 and parts[1] == "set":
        # a switch for the whole system, like notifications/set
        function = parts[0]
        value = command_value(config, function, payload)
        details = {"function": function, **value}
        return Command("camera.command", details=details, possible=_is_plain(payload))

    camera = parts[0] if parts[0] in config.cameras else None
    details = {"function": parts[1]}
    if len(parts) == 4:
        details.update(_part_of_camera(config, camera, parts[1], parts[2]))
    if parts[-1] == "suspend":
        details.update(command_value(config, "suspend", payload))
    else:
        details.update(command_value(config, parts[1], payload))

    if camera is None:
        details["unknown_camera"] = True
    possible = camera is not None and _is_plain(payload)
    return Command("camera.command", camera, details, possible)


def _is_plain(payload: Any) -> bool:
    return not isinstance(payload, (dict, list))


def _part_of_camera(
    config: FrigateConfig, camera: str | None, function: str, name: str
) -> dict[str, Any]:
    """The zone or mask of a command, if the camera has it."""
    if camera is not None:
        camera_config = config.cameras[camera]
        known: Any = {
            "zone": camera_config.zones,
            "motion_mask": camera_config.motion.mask if camera_config.motion else {},
            "object_mask": {
                **(camera_config.objects.mask or {}),
                **{
                    mask: None
                    for item in camera_config.objects.filters.values()
                    for mask in (item.mask or {})
                },
            },
        }.get(function, {})
        if name in known:
            return {"sub_command": name}
    return {"unknown_sub_command": True}


class CommandLog:
    """Writes the commands of WebSocket and MQTT.

    Camera movements are grouped like viewing (design section 1.3): the first
    one of a person and camera is written before it is carried out, and a
    `finish` with the number of commands follows when the movements ended.
    Refusals are grouped too, so nobody can flood the log with them.

    All methods can be called from any thread.
    """

    def __init__(self, log: Any = None) -> None:
        self._log = log if log is not None else ActionLogUnavailable("no action log")
        self._grouping = ViewGrouping()
        self._finishes = ViewRecorder(lambda: self._log, self._grouping)

    def allow_websocket(
        self,
        config: FrigateConfig,
        environ: dict[str, Any] | None,
        topic: str,
        payload: Any,
    ) -> bool:
        """Record a command; False when it must not be carried out."""
        command = read_command(config, topic, payload)
        stored = self._write(command, **_person(config, environ), via="ws")
        if not command.possible:
            return False
        # a restart may be what repairs the log (design section 5)
        return stored or command.action == "system.restart"

    def refuse_websocket(
        self,
        config: FrigateConfig,
        environ: dict[str, Any] | None,
        topic: str | None,
    ) -> None:
        """Record a message the role may not send.

        Args:
            topic: None when the message is not a command.
        """
        if topic is None:
            details = {"method": "WS", "resource": "/ws"}
            command = Command("access.denied", details=details)
        else:
            command = read_command(config, topic, None)
            function = command.details.get("function")
            command = Command(
                command.action,
                command.camera,
                {"function": function} if function else {},
            )
        entry = self._entry(
            command, **_person(config, environ), via="ws", result="denied"
        )
        self._write_first(entry, command.details.get("function"))

    def record_mqtt(self, config: FrigateConfig, topic: str, payload: Any) -> None:
        """Record a command of an automation, which is carried out anyway."""
        self._write(read_command(config, topic, payload), actor_kind="mqtt", via="mqtt")

    def close(self) -> None:
        """Write what is still due, before the log is closed."""
        self._finishes.close()

    def _write(self, command: Command, **source: Any) -> bool:
        if command.is_ptz and command.possible:
            entry = self._entry(
                command, **source, phase="start", request_id=uuid.uuid4().hex
            )
            stored = self._write_first(entry, "ptz")
            if stored:
                self._finishes.watch(entry)
            # in a known group too nothing moves without a working log, but a
            # camera that already moves can always be stopped
            stops = command.details.get("value") == "STOP"
            return stored and (stops or self._log.writable)

        result = "ok" if command.possible else "error"
        return self._append(self._entry(command, **source, result=result))

    def _write_first(self, entry: NewActionLogEntry, resource: str | None) -> bool:
        """Append the first entry of a group; False when that failed."""
        key = group_key(entry, resource)
        if not self._grouping.begin(key, entry=entry):
            return True
        if self._append(entry):
            return True
        self._grouping.cancel(key, entry=entry)
        return False

    def _append(self, entry: NewActionLogEntry) -> bool:
        try:
            self._log.append(entry)
        except ActionLogError as err:
            logger.error("Unable to write action log entry: %s", err)
            return False
        return True

    @staticmethod
    def _entry(command: Command, **values: Any) -> NewActionLogEntry:
        return NewActionLogEntry(
            **{
                "ts_ms": int(time.time() * 1000),
                "action": command.action,
                "phase": "single",
                "result": "ok",
                "camera": command.camera,
                "details": command.details or None,
                **values,
            }
        )


def _person(config: FrigateConfig, environ: dict[str, Any] | None) -> dict[str, Any]:
    """Who is behind a connection, from the headers nginx has set."""
    environ = environ or {}
    actor_kind, actor, role = actor_from_headers(
        environ.get("HTTP_REMOTE_USER"), environ.get("HTTP_REMOTE_ROLE")
    )
    return {
        "actor_kind": actor_kind,
        "actor": actor,
        "role": role,
        "ip": client_address(
            environ.get("HTTP_X_FORWARDED_FOR"),
            environ.get("REMOTE_ADDR"),
            config.auth.trusted_proxies,
        ),
    }
