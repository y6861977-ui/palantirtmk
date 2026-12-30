"""The values of camera commands that may be stored in the action log.

A command arrives as free text, and people paste all kinds of things into a
field. Only a value the command understands is stored (design section 1.5).
"""

from typing import Any

from frigate.config import FrigateConfig, birdseye_modes_from_mqtt_payload
from frigate.ptz.onvif import OnvifCommandEnum

_NUMBERS = frozenset({"motion_contour_area", "motion_threshold", "suspend"})
# larger numbers mean nothing to any command
_NUMBER_LIMIT = 10**9
_UNKNOWN = {"unknown_value": True}


def command_value(config: FrigateConfig, function: str, payload: Any) -> dict[str, Any]:
    """The value of a command as entry details.

    Args:
        function: Like `detect`; `suspend` for the length of a suspension.
        payload: The value as it arrived, of any type.
    """
    if function in _NUMBERS:
        number = _whole_number(payload)
        if number is None:
            return _UNKNOWN
        return {"suspend_minutes" if function == "suspend" else "value": number}

    if not isinstance(payload, str):
        return _UNKNOWN

    match function:
        case "ptz":
            # a preset has a name someone chose in the camera: not stored
            text = payload.lower()
            for command in ("preset", "move_relative"):
                if command in text:
                    return {"value": command.upper()}
            known = text in OnvifCommandEnum.__members__
            payload = payload.upper()
        case "profile":
            payload = payload.strip()
            if payload in ("", "None"):
                payload = "none"
            known = payload == "none" or payload in config.profiles
        case "birdseye_modes":
            known = birdseye_modes_from_mqtt_payload(payload) is not None
        case _:
            known = payload in ("ON", "OFF")
    return {"value": payload} if known else _UNKNOWN


def _whole_number(payload: Any) -> int | None:
    if not isinstance(payload, (int, float, str)) or isinstance(payload, bool):
        return None
    try:
        number = int(payload)
    except (ValueError, OverflowError):
        return None
    return number if abs(number) < _NUMBER_LIMIT else None
