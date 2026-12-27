"""Configuration for properties of this installation."""

from pydantic import Field

from .base import FrigateBaseModel

__all__ = ["InstallationConfig"]


class InstallationConfig(FrigateBaseModel):
    ordinary_pc: bool = Field(
        default=False,
        title="Installed on an ordinary PC",
        description="Set explicitly when this installation runs on an ordinary PC. It marks the installation owner as an ordinary owner and is a property of the installation, not a role assigned by the admin. It is recorded and exposed for permission checks, and it never removes rights from the owner.",
    )
