"""Product-level permissions for installation roles.

The rules enforced here were confirmed by the product owner in
docs/product/roadmap.md: the admin can do everything the owner can, and the
action log is read by the admin and the owner only, while no user, including
admin and owner, may edit or delete its entries. The log itself is built in a
later step; this module is the single place that decides which roles hold
which product permissions, so endpoints and tests check the same thing.
"""

__all__ = [
    "PERMISSION_ACTION_LOG_READ",
    "ROLE_ADMIN",
    "ROLE_OWNER",
    "ROLE_VIEWER",
    "has_permission",
    "may_read_action_log",
]

ROLE_ADMIN = "admin"
ROLE_OWNER = "site_owner"
ROLE_VIEWER = "viewer"

# Reading the action log. The log does not exist yet; endpoints that serve it
# will check this permission later.
PERMISSION_ACTION_LOG_READ = "action_log:read"

_OWNER_PERMISSIONS = frozenset(
    {
        PERMISSION_ACTION_LOG_READ,
    }
)

# Admin inherits every permission the owner has and keeps the existing
# admin-only rights (user, camera and settings management, video deletion),
# which stay admin-only until the product owner decides otherwise.
_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_ADMIN: _OWNER_PERMISSIONS,
    ROLE_OWNER: _OWNER_PERMISSIONS,
}


def has_permission(role: str, permission: str) -> bool:
    """Return True if `role` holds `permission`."""
    return permission in _ROLE_PERMISSIONS.get(role, frozenset())


def may_read_action_log(role: str) -> bool:
    """Return True if `role` may read the action log once it exists."""
    return has_permission(role, PERMISSION_ACTION_LOG_READ)
