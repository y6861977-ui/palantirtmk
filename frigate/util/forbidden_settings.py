"""Settings the program ignores or refuses, so that nobody can change the log.

Three kinds: whatever points at the action log, an FFmpeg that did not come with
the program, and environment variables that make a program load other code or
write a file. Saving one is refused. One that is already in the file, for
example written with an editor, is left out at the start instead: recording has
to go on. The file itself is never changed.
"""

import logging
import re
from collections.abc import Iterator, Mapping
from typing import Any

from frigate.action_log.guard import REFUSAL, points_at_action_log
from frigate.util.config import (
    FFMPEG_REFUSAL,
    bundled_ffmpeg_version,
    ffmpeg_refusal,
)
from frigate.util.env import candidate_env_vars, substitute_frigate_vars

logger = logging.getLogger(__name__)

# stands in for a source that cannot be left out: nothing answers there, and
# everything else of the camera goes on
NO_SOURCE = "rtsp://127.0.0.1:1/ignored"

ENV_REFUSAL = (
    "cannot be set here, because it can make a program load other code or write a file"
)

# frigate/util/env.py exports only a few names, so these have no effect anyway;
# refusing them tells the administrator. The container can still set them.
_FORBIDDEN_ENV_VARS = re.compile(
    # the loader and the C library
    r"LD_.*|DYLD_.*|GLIBC_TUNABLES|GCONV_PATH|LOCPATH|NLSPATH|MALLOC_TRACE"
    # interpreters, shells, package installers, and where all of them look
    r"|PYTHON.*|PIP_.*|PERL5?(LIB|OPT|DB)|PERL_.*|RUBY(LIB|OPT)|NODE_(OPTIONS|PATH)"
    r"|ENV|BASH_.*|BASHOPTS|SHELLOPTS|IFS|PS4|PROMPT_COMMAND|PATH|HOME|XDG_.*"
    # libraries that load plugins or write traces
    r"|OPENSSL_(CONF|CONF_INCLUDE|ENGINES|MODULES)|SSLKEYLOGFILE"
    r"|FFREPORT|FFMPEG_DATADIR|LIBVA_DRIVERS_PATH|LIBVA_TRACE.*|VDPAU_(DRIVER_PATH|TRACE.*)"
    r"|(ONEVPL|MFX)_.*|OCL_ICD_.*|VK_.*|LIBGL_DRIVERS_PATH|GBM_BACKENDS_PATH"
    r"|CUDA_INJECTION(32|64)_PATH|NVTX_INJECTION(32|64)_PATH|HSA_TOOLS_LIB"
    r"|ROCP_TOOL_LIB(RARIES)?|OMP_TOOL_LIBRARIES|GST_.*|GIO_.*|OPENCV_.*PLUGIN.*"
    r"|LIGHTER_ANE_EP|HAILORT_LOGGER_PATH"
    # allows any command as a go2rtc source
    r"|GO2RTC_ALLOW_ARBITRARY_EXEC"
)

_Path = tuple[str | int, ...]


def _with_env_vars(value: Any) -> Any:
    """Return a copy of a raw config with its {FRIGATE_*} placeholders filled in."""
    if isinstance(value, str):
        try:
            return substitute_frigate_vars(value)
        except ValueError:
            # reported by the field that uses it
            return value
    if isinstance(value, Mapping):
        return {key: _with_env_vars(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_with_env_vars(item) for item in value]
    return value


def _is_source(path: _Path) -> bool:
    """Whether a value is the source of a stream, which has no default."""
    return (len(path) > 2 and path[:2] == ("go2rtc", "streams")) or (
        path[:1] == ("cameras",)
        and path[2:4] == ("ffmpeg", "inputs")
        and path[5:] == ("path",)
    )


def _is_forbidden_env_var(path: _Path) -> bool:
    return (
        len(path) == 2
        and path[0] == "environment_vars"
        and _FORBIDDEN_ENV_VARS.fullmatch(str(path[1]).strip()) is not None
    )


def _is_kept(path: _Path) -> bool:
    """Whether a forbidden setting gets another value instead of none."""
    if _is_forbidden_env_var(path):
        return False
    return (path[0] == "environment_vars" or _is_source(path)) and (
        not points_at_action_log(str(path[-1]))
    )


def _find(value: Any, path: _Path = ()) -> Iterator[tuple[_Path, str]]:
    """Yield the path of every forbidden setting and why it is one."""
    match value:
        case str():
            if points_at_action_log(value):
                yield path, REFUSAL
            elif (
                path[-2:] == ("ffmpeg", "path")
                and path[0] in ("ffmpeg", "cameras")
                and bundled_ffmpeg_version(value) is None
            ):
                yield path, ffmpeg_refusal(value)
        case Mapping():
            for key, item in value.items():
                if points_at_action_log(str(key)):
                    yield (*path, key), REFUSAL
                elif _is_forbidden_env_var((*path, key)):
                    yield (*path, key), ENV_REFUSAL
                else:
                    yield from _find(item, (*path, key))
        case list() | tuple():
            for index, item in enumerate(value):
                for found, reason in _find(item, (*path, index)):
                    if len(found) == len(path) + 1 and not _is_source(found):
                        # a list of arguments makes no sense without one of them
                        yield path, reason
                        break
                    yield found, reason


def find_forbidden_settings(config: Any) -> dict[_Path, str]:
    """Return the forbidden settings of a raw config, also behind placeholders."""
    if not isinstance(config, Mapping):
        return {}
    found = dict(_find(config))
    with candidate_env_vars(config.get("environment_vars")):
        for path, reason in _find(_with_env_vars(config)):
            found.setdefault(path, reason)
    return found


def setting_name(path: _Path) -> str:
    """Name a setting without its value, and without a key that is a path."""
    return ".".join(
        "?" if points_at_action_log(str(part)) else str(part) for part in path
    )


def _lookup(config: Any, path: _Path) -> Any:
    for part in path:
        config = config[part]
    return config


def _known(config: Any) -> list[tuple[_Path, Any]]:
    """The forbidden settings of a config, wherever they stand in a list."""
    return [
        (
            tuple(part for part in path if not isinstance(part, int)),
            _lookup(config, path),
        )
        for path in find_forbidden_settings(config)
    ]


def _without(value: Any, forbidden: Mapping[_Path, str], path: _Path = ()) -> Any:
    if path in forbidden:
        # an empty variable can still be used by others
        return "" if path[0] == "environment_vars" else NO_SOURCE
    if isinstance(value, Mapping):
        return {
            key: _without(item, forbidden, (*path, key))
            for key, item in value.items()
            if (*path, key) not in forbidden or _is_kept((*path, key))
        }
    if isinstance(value, list | tuple):
        return [
            _without(item, forbidden, (*path, index))
            for index, item in enumerate(value)
        ]
    return value


def ignore_forbidden_settings(
    config: Any, saved: Any = None, *, everything: bool = False
) -> tuple[Any, list[str]]:
    """Leave out forbidden settings that are already in the file.

    Args:
        config: The raw config.
        saved: The raw config the file held before. A forbidden setting that
            stands there with the same value stays ignored, so that the
            administrator can still change something else.
        everything: Ignore all of them, for the start of the program.

    Returns:
        The config without them, and their names. What is not ignored is left
        in place and refused by the validation.
    """
    forbidden = find_forbidden_settings(config)
    if forbidden and not everything:
        known = _known(saved)
        forbidden = {
            path: reason
            for path, reason in forbidden.items()
            if (
                tuple(part for part in path if not isinstance(part, int)),
                _lookup(config, path),
            )
            in known
        }
    if not forbidden:
        return config, []

    names = sorted(setting_name(path) for path in forbidden)
    for path, reason in forbidden.items():
        logger.error("Ignoring the setting %s, it %s", setting_name(path), reason)
    config = _without(config, forbidden)
    if any(path[0] == "mqtt" for path in forbidden):
        # without its certificates it would send the password in plain text
        config["mqtt"] = {"enabled": False}
    return config, names


def is_refusal(message: str) -> bool:
    """Whether a validation error comes from a forbidden setting."""
    return any(text in message for text in (REFUSAL, FFMPEG_REFUSAL, ENV_REFUSAL))
