"""Responses of the recording APIs."""

from typing import Literal

from pydantic import BaseModel, Field


class DeletedPeriodResponse(BaseModel):
    camera: str
    stream_type: Literal["main", "sub"]
    reason: str = Field(
        description=(
            "disk_full, disk_filled_by_others, administrator, or files_missing. "
            "More reasons can be added later."
        )
    )
    start_time: float = Field(description="Start of the deleted video (unix).")
    end_time: float = Field(description="End of the deleted video (unix).")
    deleted_at: float = Field(
        description="When video of this period was last deleted (unix)."
    )
