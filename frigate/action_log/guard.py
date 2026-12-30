"""Refuses settings and arguments that point at the action log.

FFmpeg and other helpers run as the same user as Frigate, so a path in their
arguments is enough to read, overwrite, or delete the log. The check looks for
such paths in any text, follows links, and compares files and folders by their
identity on disk, so another name for the same folder is found too.

It is a check of texts, not a wall. It cannot see what a program does that the
administrator chose (`ffmpeg.path`), or what stands inside a file that an
argument only names, such as a playlist.
"""

import fnmatch
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any
from urllib.parse import unquote

from frigate.action_log.checkpoint import default_checkpoint_path
from frigate.action_log.storage import default_db_path

REFUSAL = "must not point at the action log"

# everything that separates a path from the text around it, in FFmpeg options,
# protocols, filters, and go2rtc sources
_SEPARATORS = re.compile(r"[\s=:,;|'\"\[\]()<>#?&]+")
# the open files and the root of a process are other names for every file
_PROCESS_LINKS = re.compile(r"^/proc/[^/]+/(?:task/[^/]+/)?(?:fd|root|cwd)(?:/|$)")
_GLOB = re.compile(r"[*?\[]|\{[^}]*,[^}]*\}")
_BRACES = re.compile(r"\{[^}]*,[^}]*\}")

_Identity = tuple[int, int]


class ActionLogPathError(ValueError):
    """An argument points at the action log."""


def _identity(path: str) -> _Identity | None:
    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        return None
    return stat.st_dev, stat.st_ino


def _protected() -> tuple[list[str], set[_Identity]]:
    """Return the protected paths and the identities of what exists there."""
    folder = os.path.dirname(default_db_path())
    checkpoint = default_checkpoint_path()
    paths = [folder, os.path.realpath(folder), checkpoint, os.path.realpath(checkpoint)]
    found = {_identity(folder), _identity(checkpoint)}
    try:
        found.update(_identity(entry.path) for entry in os.scandir(folder))
    except OSError:
        pass
    return paths, {identity for identity in found if identity is not None}


def _candidates(text: str) -> Iterator[str]:
    """Yield every part of a text that could be used as a path."""
    seen = set()
    for variant in (text, unquote(text), text.replace("\\", "")):
        for part in (variant.strip(), *_SEPARATORS.split(variant)):
            if "/" in part and part not in seen:
                seen.add(part)
                yield part


def _is_protected(path: str, paths: list[str], identities: set[_Identity]) -> bool:
    # relative arguments start in the folder the program runs in
    path = os.path.join(os.getcwd(), path)
    if _PROCESS_LINKS.match(os.path.normpath(path)):
        return True

    for form in (os.path.normpath(path), os.path.realpath(path)):
        form = "/" + form.lstrip("/")
        if any(form == p or form.startswith(p + "/") for p in paths):
            return True
        while form != "/":
            if _identity(form) in identities:
                return True
            form = os.path.dirname(form)

    if _GLOB.search(path):
        parts = os.path.normpath(path).split("/")
        for protected in paths:
            wanted = protected.split("/")
            if len(parts) >= len(wanted) and all(
                _BRACES.search(part) or fnmatch.fnmatchcase(name, part)
                for name, part in zip(wanted, parts)
            ):
                return True
    return False


def points_at_action_log(text: str) -> bool:
    """Return True when a path in the text leads to the action log."""
    if not isinstance(text, str) or (
        "/" not in text and "%2f" not in text.lower() and "\\" not in text
    ):
        return False
    paths, identities = _protected()
    return any(_is_protected(part, paths, identities) for part in _candidates(text))


def is_action_log_file(path: str | os.PathLike[str]) -> bool:
    """Return True when exactly this path leads to the action log."""
    return _is_protected(os.fspath(path), *_protected())


def refuse_action_log_paths(arguments: Iterable[Any]) -> None:
    """Raise ActionLogPathError when a command would touch the action log.

    Called right before a program starts, so a link that was made after the
    settings had been checked is found as well.
    """
    for argument in arguments:
        if points_at_action_log(str(argument)):
            raise ActionLogPathError(f"An argument {REFUSAL}")


def find_action_log_setting(value: Any, name: str = "") -> str | None:
    """Return the name of the first setting that points at the action log."""
    match value:
        case str():
            return (name or "value") if points_at_action_log(value) else None
        case Mapping():
            for key, item in value.items():
                child = f"{name}.{key}" if name else str(key)
                if points_at_action_log(str(key)):
                    return name or "value"
                found = find_action_log_setting(item, child)
                if found:
                    return found
        case list() | tuple():
            # arguments given as a list are joined with spaces later
            for index, item in enumerate(value):
                found = find_action_log_setting(item, f"{name}.{index}")
                if found:
                    return found
    return None
