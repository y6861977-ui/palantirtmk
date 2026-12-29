from typing import Any, Literal

from pydantic import BaseModel, Field


class ActionLogEntryHalf(BaseModel):
    seq: int = Field(description="Number of the entry, counted from 1.")
    ts_ms: int | None = Field(description="UTC time in milliseconds since epoch.")
    time: str | None = Field(
        description="The same with the offset of the installation time zone."
    )
    actor_kind: str | None = Field(
        description="user, unknown, internal_port, mqtt, or system."
    )
    actor: str | None
    role: str | None = Field(description="Role at the time of the action.")
    ip: str | None
    via: str | None = Field(description="web, nginx, ws, mqtt, ai_chat, or system.")
    action: str | None = Field(description="Event code, for example download.clip.")
    phase: str | None = Field(description="start, finish, or single.")
    result: str | None = Field(description="ok, denied, error, or issued.")
    camera: str | None
    object_id: str | None = Field(
        description="Export, event, file name, or user the action was about."
    )
    range_start: int | None = Field(description="Start of the video range, ms.")
    range_end: int | None = Field(description="End of the video range, ms.")
    request_id: str | None = Field(description="Ties start and finish together.")
    details: dict[str, Any] | None


class ActionLogEntryResponse(ActionLogEntryHalf):
    pair: ActionLogEntryHalf | None = Field(
        description=(
            "The finish that belongs to a start, or the start that belongs to a "
            "finish. None on a start means that the outcome is unknown."
        )
    )


class ActionLogListResponse(BaseModel):
    timezone: str | None = Field(
        description="Time zone of the installation; None when it has no name."
    )
    entries: list[ActionLogEntryResponse] = Field(description="Newest first.")
    next_before_seq: int | None = Field(
        description="before_seq for the next page, None on the last one."
    )
    head_seq: int | None = Field(
        description="Newest entry of the whole log, whatever the filters are."
    )


class ActionLogHead(BaseModel):
    seq: int
    ts_ms: int | None
    time: str | None
    hash: str


class ActionLogLoss(BaseModel):
    seq: int
    ts_ms: int
    time: str | None
    reason: str | None = Field(
        description="tail_removed, rolled_back, replaced, damaged, or missing."
    )
    lost_from: int | None = Field(description="First lost number, when known.")
    lost_to: int | None = Field(description="Last lost number, when known.")
    kept_files: list[str]


class ActionLogKeptFile(BaseModel):
    name: str
    size_bytes: int


class ActionLogCheck(BaseModel):
    status: Literal["intact", "tampered", "error"]
    checked_ms: int
    time: str | None
    duration_ms: int
    checked_entries: int
    head_seq: int | None = Field(description="Last entry found to be right.")
    head_hash: str | None
    broken_seq: int | None = Field(description="First entry that is not right.")
    tail_truncated: bool = Field(description="The newest entries were removed.")


class ActionLogCheckState(BaseModel):
    running: bool
    running_since_ms: int | None
    last: ActionLogCheck | None = Field(
        description="Last finished check, also from before a restart."
    )


class ActionLogFilterValues(BaseModel):
    actors: list[str]
    actions: list[str]
    cameras: list[str]


class ActionLogStatusResponse(BaseModel):
    state: Literal[
        "unavailable",
        "not_writing",
        "tampered",
        "check_error",
        "losses",
        "not_checked",
        "ok",
    ] = Field(description="The most important thing to tell, worst first.")
    available: bool
    cause: str | None = Field(
        description=(
            "Why the log is unavailable or cannot be written: damaged, foreign, altered, newer_version, "
            "no_space, no_rights, locked, io_error, closed, or unknown."
        )
    )
    last_write_failed: bool
    outage_since_ms: int | None = Field(
        description="Since when entries cannot be stored, None when they can."
    )
    waiting_entries: int = Field(
        description="Entries only in memory; a crash now would lose them."
    )
    lost_entries: int = Field(
        description="Entries of this outage that did not fit into the memory."
    )
    memory_limit: int = Field(description="How many entries the memory can hold.")
    checkpoint_ok: bool | None = Field(
        description="Whether the checkpoint outside the log could be written."
    )
    reserve_bytes: int = Field(description="Disk space set aside for the log now.")
    reserve_size: int = Field(description="Disk space that should be set aside.")
    timezone: str | None
    head: ActionLogHead | None
    size_bytes: int
    recorded_losses: list[ActionLogLoss] = Field(description="Newest 100.")
    recorded_loss_count: int
    kept_files: list[ActionLogKeptFile]
    check: ActionLogCheckState
    filters: ActionLogFilterValues = Field(
        description="Values that occur in the log, also of deleted users."
    )
