from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

FilterText = Annotated[str, StringConstraints(min_length=1, max_length=1000)]

_TIME_FORMATS = (
    "A day (2026-12-28) or a moment (2026-12-28T14:00) in the time zone of the "
    "installation, a moment with its own offset, or milliseconds since epoch."
)


class ActionLogFilterParams(BaseModel):
    from_time: str | None = Field(
        default=None,
        alias="from",
        max_length=40,
        description=f"Oldest entries to include. {_TIME_FORMATS}",
    )
    to_time: str | None = Field(
        default=None,
        alias="to",
        max_length=40,
        description=(
            "Newest entries to include. A day is included as a whole, a moment "
            f"itself is not included. {_TIME_FORMATS}"
        ),
    )
    actor: list[FilterText] = Field(
        default=[], max_length=50, description="User names. Can be repeated."
    )
    actor_kind: list[Literal["user", "unknown", "internal_port", "mqtt", "system"]] = (
        Field(default=[], max_length=50, description="Who acted. Can be repeated.")
    )
    action: list[FilterText] = Field(
        default=[],
        max_length=50,
        description=(
            "Event codes, or a whole group such as download.*. Can be repeated."
        ),
    )
    camera: list[FilterText] = Field(
        default=[], max_length=50, description="Camera names. Can be repeated."
    )
    result: list[Literal["ok", "denied", "error", "issued"]] = Field(
        default=[], max_length=50, description="Results. Can be repeated."
    )


class ActionLogListParams(ActionLogFilterParams):
    limit: int = Field(default=100, ge=1, le=200, description="Entries per page.")
    before_seq: int | None = Field(
        default=None,
        ge=1,
        le=2**63 - 1,
        description="next_before_seq of the page before; leave out for the newest.",
    )


class ActionLogExportParams(ActionLogFilterParams):
    separator: Literal["semicolon", "comma"] = Field(
        default="semicolon",
        description=(
            "Column separator. Excel expects a semicolon with Russian regional "
            "settings and a comma with English ones."
        ),
    )
