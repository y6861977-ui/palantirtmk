"""Responses of the recording APIs."""

from typing import Literal

from pydantic import BaseModel, Field


class DeletedPeriodResponse(BaseModel):
    camera: str
    stream_type: Literal["main", "sub"]
    reason: str = Field(
        description=(
            "disk_full or disk_filled_by_others: the recordings disk ran out of "
            "space. administrator: an administrator deleted the video. "
            "files_missing: the file was gone when the program checked, for "
            "example because something deleted it outside the program or the "
            "disk was replaced. More reasons can be added later."
        )
    )
    start_time: float = Field(description="Start of the deleted video (unix).")
    end_time: float = Field(description="End of the deleted video (unix).")
    deleted_at: float = Field(
        description="When video of this period was last deleted (unix)."
    )
