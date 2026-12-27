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
            return _owner_path_violation(
                parts, ".".join(parts), new_camera=parts[1] not in current_cameras
            )

        return _owner_path_violation(parts, ".".join(parts))

    return walk(current_raw, new_raw, [])


def owner_config_set_violation(key_path: str, value: object) -> str | None:
    """Return a refusal reason when an owner config/set update is not allowed.

    `key_path` is a flattened dotted config path such as
    "cameras.front_door.detect.fps". Only allow-listed paths pass; see
    _owner_path_violation.
    """
    return _owner_path_violation(key_path.split("."), key_path)
