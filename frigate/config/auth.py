import ipaddress

from pydantic import Field, PrivateAttr, field_validator, model_validator

from .base import FrigateBaseModel

__all__ = ["AuthConfig"]


class AuthConfig(FrigateBaseModel):
    enabled: bool = Field(
        default=True,
        title="Enable authentication",
        description="Enable native authentication for the Frigate UI.",
    )
    reset_admin_password: bool = Field(
        default=False,
        title="Reset admin password",
        description="If true, reset the admin user's password on startup and print the new password in logs.",
    )
    cookie_name: str = Field(
        default="frigate_token",
        title="JWT cookie name",
        description="Name of the cookie used to store the JWT token for native authentication.",
        pattern=r"^[a-z_]+$",
    )
    cookie_secure: bool = Field(
        default=False,
        title="Secure cookie flag",
        description="Always set the secure flag on the auth cookie. Frigate sets it automatically when serving TLS; enable this when a reverse proxy terminates TLS in front of Frigate. A proxy that connects to the TLS port must serve Frigate to browsers over HTTPS.",
    )
    session_length: int = Field(
        default=86400,
        title="Session length",
        description="Session duration in seconds for JWT-based sessions.",
        ge=60,
    )
    refresh_time: int = Field(
        default=1800,
        title="Session refresh window",
        description="When a session is within this many seconds of expiring, refresh it back to full length.",
        ge=30,
    )
    failed_login_rate_limit: str | None = Field(
        default=None,
        title="Failed login limits",
        description="Rate limiting rules for failed login attempts to reduce brute-force attacks.",
    )
    trusted_proxies: list[str] = Field(
        default=[],
        title="Trusted proxies",
        description="List of trusted proxy IPs used when determining client IP for rate limiting.",
    )
    # As of Feb 2023, OWASP recommends 600000 iterations for PBKDF2-SHA256
    hash_iterations: int = Field(
        default=600000,
        title="Hash iterations",
        description="Number of PBKDF2-SHA256 iterations to use when hashing user passwords.",
    )
    roles: dict[str, list[str]] = Field(
        default_factory=dict,
        title="Role mappings",
        description="Map custom roles to camera lists. An empty list grants access to all cameras for the role. Built-in roles (admin, owner, viewer) always have access to all cameras.",
    )
    admin_first_time_login: bool | None = Field(
        default=False,
        title="First-time admin flag",
        description=(
            "When true the UI may show a help link on the login page informing users how to sign in after an admin password reset. "
        ),
    )

    # Old custom role name (exact spelling) -> replacement name, for custom
    # roles that collided with the built-in owner role. Kept out of dumps and
    # the config schema; used at startup to move users to the renamed role.
    _owner_role_renames: dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def owner_role_renames(self) -> dict[str, str]:
        """Custom roles renamed because they collided with the built-in owner role.

        Maps the exact old name to its replacement. Empty when no custom role
        was named "owner" (in any casing) in the loaded configuration.
        """
        return self._owner_role_renames

    @field_validator("trusted_proxies")
    @classmethod
    def validate_trusted_proxies(cls, v: list[str]) -> list[str]:
        for proxy in v:
            ipaddress.ip_network(proxy, strict=False)

        return v

    @field_validator("roles")
    @classmethod
    def validate_roles(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        # Ensure role names are valid (alphanumeric with underscores)
        for role in v.keys():
            if not role.replace("_", "").isalnum():
                raise ValueError(
                    f"Invalid role name '{role}'. Must be alphanumeric with underscores."
                )

        # Proxy role headers match role names case-insensitively, so reserved
        # names are reserved in every casing and names must differ beyond case.
        # A custom role named "owner" is not rejected here: ensure_default_roles
        # renames it instead so installations that used it keep working.
        used_reserved = sorted(r for r in v if r.lower() in ("admin", "viewer", "none"))
        if used_reserved:
            raise ValueError(
                f"Reserved role name(s) {', '.join(used_reserved)} cannot be used as custom roles."
            )

        if len({r.lower() for r in v}) != len(v):
            raise ValueError("Role names must be unique regardless of letter case.")

        # Ensure no role has an empty camera list
        for role, allowed_cameras in v.items():
            if not allowed_cameras:
                raise ValueError(
                    f"Role '{role}' has no cameras assigned. Custom roles must have at least one camera."
                )

        return v

    @model_validator(mode="after")
    def ensure_default_roles(self):
        renames: dict[str, str] = {}

        # Migrate a custom role that collides with the built-in owner role
        # (in any casing) to a generated name that keeps its camera list, so
        # existing installations start and nobody gains the built-in owner's
        # rights silently. At most one case-variant can exist because role
        # names must differ beyond case.
        for name in list(self.roles):
            if name.lower() == "owner":
                cameras = self.roles.pop(name)
                new_name = "owner_renamed"
                suffix = 2
                while new_name in self.roles:
                    new_name = f"owner_renamed_{suffix}"
                    suffix += 1
                self.roles[new_name] = cameras
                renames[name] = new_name

        # Ensure built-in roles are never overridden. An empty camera list
        # grants access to all cameras.
        self.roles["admin"] = []
        self.roles["owner"] = []
        self.roles["viewer"] = []

        self._owner_role_renames = renames

        return self
