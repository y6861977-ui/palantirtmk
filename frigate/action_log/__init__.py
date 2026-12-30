"""Append-only action log storage.

The action log records who did what and when on the Frigate server. It lives
in a separate SQLite file so it survives damage to the main database, and its
entries form a hash chain so tampering with or removing a row is detected.

Only the main process writes to it, through ActionLog.append, and entries can
never be changed or deleted, by any role.
"""

from frigate.action_log.storage import (
    CUT_MARKER,
    HASH_FORMAT_VERSION,
    REDACTED,
    SCHEMA_VERSION,
    ActionLog,
    ActionLogCause,
    ActionLogEntry,
    ActionLogEntryError,
    ActionLogError,
    ActionLogUnavailable,
    ActionLogWriteError,
    NewActionLogEntry,
    RecordedLoss,
    VerificationResult,
    default_db_path,
)

__all__ = [
    "CUT_MARKER",
    "HASH_FORMAT_VERSION",
    "REDACTED",
    "SCHEMA_VERSION",
    "ActionLog",
    "ActionLogCause",
    "ActionLogEntry",
    "ActionLogEntryError",
    "ActionLogError",
    "ActionLogUnavailable",
    "ActionLogWriteError",
    "NewActionLogEntry",
    "RecordedLoss",
    "VerificationResult",
    "default_db_path",
]
