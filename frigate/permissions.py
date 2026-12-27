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

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from frigate.config import FrigateConfig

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
ROLE_OWNER = "owner"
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

# Camera record subsections that control retention. Changes to these are
# admin-only until the product owner decides otherwise.
_RETENTION_KEYS = ("continuous", "motion", "detections", "alerts", "sub")


def has_permission(role: str, permission: str) -> bool:
    """Return True if `role` holds `permission`."""
    return permission in _ROLE_PERMISSIONS.get(role, frozenset())


def may_read_action_log(role: str) -> bool:
    """Return True if `role` may read the action log once it exists."""
    return has_permission(role, PERMISSION_ACTION_LOG_READ)


def owner_config_change_violation(
    current: FrigateConfig, new: FrigateConfig
) -> str | None:
    """Return a refusal reason when an owner config save is not allowed.

    Compares the incoming config against the running one and refuses changes
    that could delete or stop collecting video: retention settings, turning
    recording on or off, and the database storage path. Cameras only present
    in the new config (additions) or only in the current config (removals by
    config rewrite, which keep the recordings on disk) are not compared.
    """
    if current.database.path != new.database.path:
        return "Changing the database storage path requires the admin role"

    for camera in set(current.cameras) & set(new.cameras):
        current_record = current.cameras[camera].record.model_dump()
        new_record = new.cameras[camera].record.model_dump()

        if current_record.get("enabled") != new_record.get("enabled"):
            return (
                f"Turning recording on or off requires the admin role "
                f"(camera '{camera}')"
            )

        for key in _RETENTION_KEYS:
            if current_record.get(key) != new_record.get(key):
                return (
                    f"Changing recording retention requires the admin role "
                    f"(camera '{camera}')"
                )

    return None


def owner_config_set_violation(key_path: str, value: object) -> str | None:
    """Return a refusal reason when an owner config/set update is not allowed.

    `key_path` is a flattened dotted config path such as
    "cameras.front_door.record.retain.days".
    """
    parts = key_path.split(".")

    if parts[:2] == ["database", "path"]:
        return "Changing the database storage path requires the admin role"

    if (
        len(parts) >= 4
        and parts[0] == "cameras"
        and parts[2] == "record"
        and parts[3] in _RETENTION_KEYS
    ):
        return f"Changing recording retention requires the admin role ({key_path})"

    if (
        len(parts) == 4
        and parts[0] == "cameras"
        and parts[2] == "record"
        and parts[3] == "enabled"
        and value is False
    ):
        return f"Turning recording off requires the admin role ({key_path})"

    return None
