"""Product-level permissions for installation roles.

The rules enforced here were confirmed by the product owner in
docs/product/roadmap.md: the admin can do everything the owner can; the
action log is read by the admin and the owner only, while no user, including
admin and owner, may edit or delete its entries. The owner may add, edit and
remove cameras, manage users and change settings, but may not delete video,
may not touch the built-in admin account, and may not shorten retention,
turn recording off or change storage paths until the product owner decides
otherwise. This module is the single place that decides which roles hold
which product permissions, so endpoints and tests check the same thing.
"""

from __future__ import annotations

__all__ = [
    "PERMISSION_ACTION_LOG_READ",
    "PERMISSION_CAMERAS_MANAGE",
    "PERMISSION_SETTINGS_MANAGE",
    "PERMISSION_USERS_MANAGE",
    "ROLE_ADMIN",
    "ROLE_OWNER",
    "ROLE_VIEWER",
    "has_permission",
    "may_read_action_log",
    "owner_camera_source_violation",
    "owner_camera_value_violation",
    "owner_config_change_violation",
    "owner_config_set_violation",
]

ROLE_ADMIN = "admin"
ROLE_OWNER = "site_owner"
ROLE_VIEWER = "viewer"

# Reading the action log. The log does not exist yet; endpoints that serve it
# will check this permission later.
PERMISSION_ACTION_LOG_READ = "action_log:read"

# Adding, editing and removing cameras. Camera removal through
# DELETE /cameras/{name} also deletes stored video, so that endpoint stays
# admin-only even though this permission is granted to the owner.
PERMISSION_CAMERAS_MANAGE = "cameras:manage"

# Managing non-admin user accounts. Admin accounts stay admin-only.
PERMISSION_USERS_MANAGE = "users:manage"

# Changing configuration. Retention, turning recording on or off, and storage
# paths are pinned to the current values for the owner (see the guards below).
PERMISSION_SETTINGS_MANAGE = "settings:manage"

_OWNER_PERMISSIONS = frozenset(
    {
        PERMISSION_ACTION_LOG_READ,
        PERMISSION_CAMERAS_MANAGE,
        PERMISSION_SETTINGS_MANAGE,
        PERMISSION_USERS_MANAGE,
    }
)

# Admin inherits every permission the owner has and keeps the existing
# admin-only rights (deleting video, retention and storage changes, the raw
# config editor, the built-in admin account).
_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_ADMIN: _OWNER_PERMISSIONS,
    ROLE_OWNER: _OWNER_PERMISSIONS,
}

# Allow-list of top-level config sections the owner may change. Everything
# else (auth, proxy, database, mqtt, go2rtc, ffmpeg, environment variables,
# enrichments, system internals, ...) is refused by default. Retention and
# recording changes are admin-only until the product owner decides otherwise.
_OWNER_ALLOWED_TOP_LEVEL = frozenset(
    {
        "version",  # metadata string
        "ui",
        "birdseye",
        "detect",
        "motion",
        "objects",
        "audio",
        "live",
        "timestamp_style",
        "notifications",  # except the email credentials subsection
        "cameras",  # subject to the per-camera rules below
    }
)

# Per-camera fields the owner may not change. record covers retention,
# recording on/off and export settings; the enrichments are admin-only.
_OWNER_CAMERA_REFUSED_FIELDS = frozenset(
    {
        "record",
        "genai",
        "face_recognition",
        "lpr",
        "semantic_search",
        "audio_transcription",
    }
)

# Per-camera ffmpeg fields that can execute an arbitrary binary.
_OWNER_CAMERA_FFMPEG_REFUSED_FIELDS = frozenset({"path"})


def has_permission(role: str, permission: str) -> bool:
    """Return True if `role` holds `permission`."""
    return permission in _ROLE_PERMISSIONS.get(role, frozenset())


def may_read_action_log(role: str) -> bool:
    """Return True if `role` may read the action log once it exists."""
    return has_permission(role, PERMISSION_ACTION_LOG_READ)


def _owner_path_violation(
    parts: list[str], key_path: str, *, new_camera: bool = False
) -> str | None:
    """Allow-list check for one flattened config path.

    Returns a refusal reason when the owner may not change this path, else
    None. `new_camera` marks paths under a camera the current config does
    not have yet.
    """
    if "retain" in parts:
        return f"Changing retention settings requires the admin role ({key_path})"

    if parts and parts[0] == "cameras" and len(parts) >= 2:
        if new_camera:
            # adding a camera: recording stays at defaults and the camera
            # must be enabled; everything else about the camera is editable
            field = parts[2] if len(parts) >= 3 else ""
            if field == "record":
                return (
                    "Configuring recording when adding a camera requires "
                    f"the admin role ({key_path})"
                )
            if field == "enabled":
                return f"Adding a disabled camera requires the admin role ({key_path})"
            return None

        field = parts[2] if len(parts) >= 3 else ""
        if field in _OWNER_CAMERA_REFUSED_FIELDS:
            return f"Changing '{key_path}' requires the admin role"
        if field == "enabled":
            return (
                f"Enabling or disabling a camera requires the admin role ({key_path})"
            )
        if (
            field == "ffmpeg"
            and len(parts) >= 4
            and parts[3] in _OWNER_CAMERA_FFMPEG_REFUSED_FIELDS
        ):
            return (
                f"Changing the ffmpeg binary path requires the admin role ({key_path})"
            )
        return None

    if parts[0] == "notifications" and len(parts) >= 2 and parts[1] == "email":
        return (
            f"Changing notification email settings requires the admin role ({key_path})"
        )

    if parts[0] in _OWNER_ALLOWED_TOP_LEVEL:
        return None

    return f"Changing '{parts[0]}' settings requires the admin role"


def owner_config_change_violation(
    current_raw: dict | None, new_raw: dict | None
) -> str | None:
    """Return a refusal reason when an owner config save is not allowed.

    Compares the incoming raw config against the current one and checks
    every changed path against the owner allow-list: anything not named as
    safe is refused. Removing a camera is refused because the retention
    cleanup later deletes the stored recordings of cameras that no longer
    exist.
    """
    current_raw = current_raw or {}
    new_raw = new_raw or {}
    current_cameras = current_raw.get("cameras") or {}
    new_cameras = new_raw.get("cameras") or {}

    def walk(old: object, new: object, parts: list[str]) -> str | None:
        if old == new:
            return None

        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(set(old) | set(new), key=str):
                result = walk(old.get(key), new.get(key), parts + [str(key)])
                if result:
                    return result
            return None

        if isinstance(new, dict):
            for key in sorted(new, key=str):
                result = walk(None, new[key], parts + [str(key)])
                if result:
                    return result
            return None

        if isinstance(old, dict):
            for key in sorted(old, key=str):
                result = walk(old[key], None, parts + [str(key)])
                if result:
                    return result
            return None

        # leaf difference; classify the camera context
        if len(parts) >= 2 and parts[0] == "cameras":
            if parts[1] not in new_cameras and parts[1] in current_cameras:
                return (
                    "Removing a camera requires the admin role because its "
                    f"recordings are deleted by retention cleanup ({parts[1]})"
                )
            path_violation = _owner_path_violation(
                parts, ".".join(parts), new_camera=parts[1] not in current_cameras
            )
            if path_violation is not None:
                return path_violation
            return owner_camera_value_violation(parts, new)

        return _owner_path_violation(parts, ".".join(parts))

    return walk(current_raw, new_raw, [])


# Network protocols an owner may point a camera or go2rtc stream at. The
# server fetches these addresses itself, so anything outside this list is
# refused: local files, pipes, lavfi devices and the exec/echo/expr/ffmpeg
# source types can read server files or run commands.
_OWNER_CAMERA_SOURCE_SCHEMES = frozenset({"rtsp", "rtsps", "http", "https", "rtmp"})


def owner_camera_source_violation(source: str) -> str | None:
    """Refuse camera or stream sources outside the owner allow-list of protocols."""
    candidate = source.strip()
    scheme = candidate.split(":", 1)[0].lower() if ":" in candidate else ""
    if scheme not in _OWNER_CAMERA_SOURCE_SCHEMES:
        return (
            "Camera and stream sources must use rtsp, rtsps, http, https or "
            f"rtmp; '{candidate[:64]}' is not allowed for the owner role"
        )
    return None


# FFmpeg's benign default global arguments; owners may keep these, an empty
# list, "auto" or a preset reference, but no custom argument lists.
_FFMPEG_DEFAULT_GLOBAL_ARGS = ["-hide_banner", "-loglevel", "warning", "-threads", "2"]


def _owner_ffmpeg_args_violation(key_path: str, value: object) -> str | None:
    if isinstance(value, list):
        if not value or value == _FFMPEG_DEFAULT_GLOBAL_ARGS:
            return None
        return f"Custom ffmpeg argument lists require the admin role ({key_path})"
    if isinstance(value, str):
        if value == "auto" or value.startswith("preset-"):
            return None
        return f"Only preset ffmpeg arguments are allowed for the owner ({key_path})"
    return None


def owner_camera_value_violation(
    parts: list[str], value: object, current_value: object = None
) -> str | None:
    """Value-level guard for owner changes under cameras.<name>.ffmpeg.

    `current_value` is the value already in the saved config; unchanged
    values are skipped so editing other fields of a camera that an admin
    configured with custom arguments keeps working. Pass None (the default)
    when no current value is available, which refuses non-preset arguments.
    """
    if len(parts) < 4 or parts[0] != "cameras" or parts[2] != "ffmpeg":
        return None

    field = parts[3]

    if field == "inputs" and isinstance(value, list):
        if current_value is not None and value == current_value:
            return None
        for item in value:
            if not isinstance(item, dict):
                continue
            if "path" in item:
                violation = owner_camera_source_violation(str(item["path"]))
                if violation is not None:
                    return violation
            for args_key in ("global_args", "hwaccel_args", "input_args"):
                if args_key in item:
                    violation = _owner_ffmpeg_args_violation(
                        ".".join(parts) + f".{args_key}", item[args_key]
                    )
                    if violation is not None:
                        return violation
        return None

    if field in ("global_args", "hwaccel_args", "input_args"):
        if current_value is not None and value == current_value:
            return None
        return _owner_ffmpeg_args_violation(".".join(parts), value)

    if field == "output_args" and isinstance(value, dict):
        if current_value is not None and value == current_value:
            return None
        for output_value in value.values():
            if (
                isinstance(output_value, str)
                and output_value
                and not output_value.startswith("preset-")
            ):
                return (
                    "Only preset ffmpeg output arguments are allowed for the "
                    f"owner ({'.'.join(parts)})"
                )
        return None

    return None


def owner_config_set_violation(key_path: str, value: object) -> str | None:
    """Return a refusal reason when an owner config/set update is not allowed.

    `key_path` is a flattened dotted config path such as
    "cameras.front_door.detect.fps". Only allow-listed paths pass; see
    _owner_path_violation.
    """
    return _owner_path_violation(key_path.split("."), key_path)
