"""Protection of the web interface against being embedded in foreign pages."""

from pydantic import Field

from .base import FrigateBaseModel

__all__ = ["SecurityConfig"]


class SecurityConfig(FrigateBaseModel):
    frame_protection: bool = Field(
        default=True,
        title="Frame protection",
        description="Send X-Frame-Options and a Content-Security-Policy with frame-ancestors so the web interface can only be framed by this origin. Turn off only if you embed the interface in Home Assistant or another external page; with it off, the interface can be clickjacked.",
    )
