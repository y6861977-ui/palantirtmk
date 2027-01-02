"""What a settings request really changed.

Both settings routes and the in-memory route compare the settings before and
after, so the log lists the fields that changed and not the ones that were
sent. Only paths are returned, never values: a value can be a password.
"""

import os
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from frigate.action_log.storage import default_db_path
from frigate.util.builtin import escape_config_key_segment

# fields per entry; the total is always stored
FIELDS_LIMIT = 200


def parse_settings(raw_config: str) -> dict[str, Any] | None:
    """Parse a settings file, None when it cannot be read as a mapping."""
    try:
        parsed = YAML(typ="safe").load(raw_config)
    except (YAMLError, ValueError):
        return None

    if parsed is None:
        return {}
    return parsed if isinstance(parsed, dict) else None


def changed_paths(
    before: dict[str, Any], after: dict[str, Any], prefix: tuple[str, ...] = ()
) -> list[tuple[str, ...]]:
    """Return the key paths that differ, in the order of the settings.

    A section that was added or removed as a whole is one path, and so is a
    list: its items have no names.
    """
    paths: list[tuple[str, ...]] = []
    for key in [*before, *(key for key in after if key not in before)]:
        path = (*prefix, str(key))
        if key not in before or key not in after:
            paths.append(path)
            continue

        old, new = before[key], after[key]
        if isinstance(old, dict) and isinstance(new, dict):
            paths.extend(changed_paths(old, new, path))
        elif type(old) is not type(new) or old != new:
            paths.append(path)
    return paths


def format_path(path: tuple[str, ...]) -> str:
    """Write a key path the way config/set accepts it."""
    return ".".join(escape_config_key_segment(key) for key in path)


def field_details(paths: list[tuple[str, ...]]) -> dict[str, Any]:
    """Details for changed fields: the first ones and the total."""
    details: dict[str, Any] = {
        "fields": [format_path(path) for path in paths[:FIELDS_LIMIT]]
    }
    if len(paths) > FIELDS_LIMIT:
        details["fields_total"] = len(paths)
    return details


def camera_changes(
    before: dict[str, Any], after: dict[str, Any], paths: list[tuple[str, ...]]
) -> list[tuple[str, str, list[tuple[str, ...]]]]:
    """Return (action, camera, paths) for every camera the change touches."""
    old_cameras = before.get("cameras")
    new_cameras = after.get("cameras")
    old_names = set(map(str, old_cameras)) if isinstance(old_cameras, dict) else set()
    new_names = set(map(str, new_cameras)) if isinstance(new_cameras, dict) else set()

    by_camera: dict[str, list[tuple[str, ...]]] = {}
    for path in paths:
        if path[0] != "cameras":
            continue
        if len(path) > 1:
            by_camera.setdefault(path[1], []).append(path)
        else:
            # the whole section came or went, so did every camera in it
            for name in sorted(old_names | new_names):
                by_camera.setdefault(name, []).append(("cameras", name))

    changes = []
    for camera, camera_paths in by_camera.items():
        if camera not in old_names:
            action = "camera.add"
        elif camera not in new_names:
            action = "camera.delete"
        else:
            action = "camera.change"
        changes.append((action, camera, camera_paths))
    return changes


def camera_name_in(settings: dict[str, Any], camera: str) -> str | None:
    """What the settings call a camera, None when it has only its id."""
    cameras = settings.get("cameras")
    camera_settings = cameras.get(camera) if isinstance(cameras, dict) else None
    if not isinstance(camera_settings, dict):
        return None
    name = camera_settings.get("friendly_name")
    return name if isinstance(name, str) and name else None


def database_path_refusal(database_path: str) -> str | None:
    """Return why the main database must not use this path, None if it may.

    Takes the path from the parsed settings, so it does not matter how the
    request spelled the key (design section 4).
    """
    log_path = os.path.realpath(default_db_path())
    log_folder = os.path.dirname(log_path)
    path = os.path.realpath(database_path)

    inside = path == log_folder or path.startswith(log_folder + os.sep)
    if not inside:
        try:
            # a hard link has another path but is the same file
            inside = os.path.samefile(path, log_path)
        except OSError:
            inside = False

    if inside:
        return (
            "database.path must not point inside the action log directory: "
            f"{os.path.dirname(default_db_path())}"
        )
    return None
