"""Storage for the append-only action log.

The log lives in its own SQLite file (`/config/action_log/action_log.db` by
default), in WAL mode with `synchronous=FULL`, so a confirmed append survives
a process kill or power loss. SQLite triggers refuse UPDATE and DELETE, and
`PRAGMA recursive_triggers=ON` closes the `INSERT OR REPLACE` bypass; this
guards against a programming mistake, not against someone with file access.

Each entry carries `prev_hash`, the hash of the previous entry, and
`hash = SHA-256(prev_hash + canonical JSON of all fields)`. Changing or
removing an entry in the middle breaks the chain and is found by verify().
Removing the newest entries is flagged by comparing the last entry with
`sqlite_sequence`, which AUTOINCREMENT never decrements, and the program
never reuses numbers, so it cannot cover the loss by appending; the
checkpoint marker planned in a later step remains necessary.

Caller contract: pass field values as they are known. Text from users never
makes append raise: display names are cut to 100 characters with a marker,
identifiers keep the full value or a cut value plus a hash of the full one,
oversized details are shortened with counts, and text that looks like a
credential is replaced with a `[removed]` marker (checked before any cut).
Only programming errors (wrong enum, wrong type) raise
ActionLogEntryError. A caller that gets ActionLogWriteError must treat the
action as not logged: SQLite commit is atomic, so the entry is normally
absent afterwards, but after a failed fsync it can be present (the safe
direction), and a retry could log the action twice.

`available` means only "opened successfully at startup"; it is not a health
signal. Whether an entry can be written is decided by append, never by
`available`. `reason` and `last_write_error` carry the details, and
`reopen()` gives a way back from "not available" without a restart.
"""

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from frigate.const import CONFIG_DIR

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# Bumped when the hashed representation of an entry changes. The version is
# mixed into every hash, so a reader never validates entries against a
# different format silently.
HASH_FORMAT_VERSION = 1

DB_DIR_NAME = "action_log"
DB_FILE_NAME = "action_log.db"

GENESIS_PREV_HASH = "0" * 64

DETAILS_MAX_BYTES = 4096
NAME_MAX_CHARS = 100
IDENTIFIER_MAX_CHARS = 1000

# How long one call waits in total, lock and database together.
BUSY_TIMEOUT_SECONDS = 5

INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1

ACTOR_KINDS = frozenset({"user", "unknown", "internal_port", "mqtt", "system"})
VIAS = frozenset({"web", "nginx", "ws", "mqtt", "ai_chat", "system"})
PHASES = frozenset({"start", "finish", "single"})
RESULTS = frozenset({"ok", "denied", "error", "issued"})

_TABLE_NAME = "action_log"
_UPDATE_TRIGGER = "action_log_refuse_update"
_DELETE_TRIGGER = "action_log_refuse_delete"

_CREATE_TABLE = """
CREATE TABLE action_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    actor_kind TEXT NOT NULL,
    actor TEXT,
    role TEXT,
    ip TEXT,
    via TEXT NOT NULL,
    action TEXT NOT NULL,
    phase TEXT NOT NULL,
    result TEXT NOT NULL,
    camera TEXT,
    object_id TEXT,
    range_start INTEGER,
    range_end INTEGER,
    request_id TEXT,
    details TEXT,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
"""

_CREATE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_action_log_ts_ms ON action_log (ts_ms);
CREATE INDEX IF NOT EXISTS idx_action_log_actor_ts_ms
    ON action_log (actor, ts_ms);
CREATE INDEX IF NOT EXISTS idx_action_log_action_ts_ms
    ON action_log (action, ts_ms);
CREATE INDEX IF NOT EXISTS idx_action_log_camera_ts_ms
    ON action_log (camera, ts_ms);
"""

_CREATE_TRIGGERS = """
CREATE TRIGGER action_log_refuse_update
BEFORE UPDATE ON action_log
BEGIN
    SELECT RAISE(ABORT, 'action_log is append-only: UPDATE is refused');
END;

CREATE TRIGGER action_log_refuse_delete
BEFORE DELETE ON action_log
BEGIN
    SELECT RAISE(ABORT, 'action_log is append-only: DELETE is refused');
END;
"""

# entry fields hashed into the chain, in canonical JSON (sorted keys)
_HASHED_COLUMNS = (
    "seq",
    "ts_ms",
    "actor_kind",
    "actor",
    "role",
    "ip",
    "via",
    "action",
    "phase",
    "result",
    "camera",
    "object_id",
    "range_start",
    "range_end",
    "request_id",
    "details",
)

_EXPECTED_COLUMNS = frozenset(_HASHED_COLUMNS + ("prev_hash", "hash"))
_EXPECTED_TRIGGERS = frozenset((_UPDATE_TRIGGER, _DELETE_TRIGGER))

# replaced for a value that looks like a credential, so the event is still
# logged (design section 1.5 makes the collection layer the first defence;
# this is the safety net and must not lose the event)
REDACTED = "[removed]"
# appended to values that were cut, so a reader can tell
CUT_MARKER = "…"

# userinfo in a URL, e.g. rtsp://admin:password@192.168.1.5
_URL_WITH_CREDENTIALS = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/'\"]*@")
# an authorization header or assignment with a real-looking credential value;
# "Authorization: gate 4" and "Basic training hall" are normal text
_AUTHORIZATION_VALUE = re.compile(
    r"(?i)\bauthorization\b\s*[:=]\s*(?:basic|bearer)\s+"
    r"[A-Za-z0-9._~+/=-]{12,}"
)
_BEARER_OR_BASIC = re.compile(r"\b(?:Basic|Bearer)\s+[A-Za-z0-9+/=_-]{12,}")
# credential arguments in a URL or command line, with a non-trivial value;
# "x?token=1" is just a name someone chose
_CREDENTIAL_ARGUMENT = re.compile(
    r"(?i)[?&](?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|"
    r"session)=[^\s&]{3,}"
)

_SECRET_PATTERNS = (
    _URL_WITH_CREDENTIALS,
    _AUTHORIZATION_VALUE,
    _BEARER_OR_BASIC,
    _CREDENTIAL_ARGUMENT,
)


class ActionLogError(Exception):
    """Base error for the action log."""


class ActionLogEntryError(ActionLogError, ValueError):
    """A programming error: a field has the wrong type or enum value."""


class ActionLogWriteError(ActionLogError):
    """The entry could not be durably written. Treat it as not logged."""


@dataclass(frozen=True)
class NewActionLogEntry:
    """An entry to append. Field rules follow design section 1.2.

    Pass values as they are known: user text never loses the event. Display
    names are cut to 100 characters with a marker, identifiers keep the full
    value or a cut value plus a hash, oversized details are shortened with
    counts, and credential-looking text is replaced with a `[removed]`
    marker. Only wrong types or enum values raise ActionLogEntryError, and
    those are collection-layer bugs, never a reason to skip the event.

    Args:
        ts_ms: UTC time in milliseconds.
        actor_kind: Who acted: user, unknown, internal_port, mqtt, system.
        actor: Name as a plain string, survives user deletion. None if unknown.
        role: Role as a plain string at the time of the action.
        ip: Client address, if known.
        via: How the action arrived: web, nginx, ws, mqtt, ai_chat, system.
        action: Event code from the catalogue.
        phase: start, finish, or single.
        result: ok, denied, error, or issued.
        camera: Camera name, if the action concerns one.
        object_id: Export number, event id, file name, or user name.
        range_start: Start of the video range in ms since epoch.
        range_end: End of the video range in ms since epoch.
        request_id: Ties start and finish together.
        details: JSON built from the allowed fields of the event, up to 4 KB.
    """

    ts_ms: int
    actor_kind: str
    via: str
    action: str
    phase: str
    result: str
    actor: str | None = None
    role: str | None = None
    ip: str | None = None
    camera: str | None = None
    object_id: str | None = None
    range_start: int | None = None
    range_end: int | None = None
    request_id: str | None = None
    details: dict[str, Any] | None = None


@dataclass(frozen=True)
class ActionLogEntry(NewActionLogEntry):
    """An entry durably stored in the log."""

    seq: int = 0
    prev_hash: str = GENESIS_PREV_HASH
    hash: str = ""


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of walking the hash chain.

    Attributes:
        status: "intact", "tampered", "error" (damaged or unreadable), or
            "unavailable". `valid` is True only for "intact".
        checked_entries: Number of entries examined.
        head_seq: Sequence number of the last entry, None for an empty log.
        head_hash: Hash of the last entry, None for an empty log.
        broken_seq: First entry whose stored hash does not match, if any.
        tail_truncated: True when sqlite_sequence remembers a higher
            sequence number than the last entry, which means the newest
            entries were removed.
    """

    valid: bool
    checked_entries: int
    head_seq: int | None
    head_hash: str | None
    broken_seq: int | None = None
    tail_truncated: bool = False
    status: str = "intact"


def default_db_path() -> str:
    """Return the default action log database path."""
    return os.path.join(CONFIG_DIR, DB_DIR_NAME, DB_FILE_NAME)


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _entry_hash(prev_hash: str, columns: dict[str, Any]) -> str:
    payload = {"v": HASH_FORMAT_VERSION, **columns}
    material = prev_hash + _canonical_json(payload)
    return sha256(material.encode("utf-8")).hexdigest()


def _looks_like_secret(text: str) -> bool:
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def _strip_surrogates(value: str) -> str:
    """Remove lone surrogates, which cannot be encoded or hashed."""
    if not any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        return value
    return "".join(c for c in value if not (0xD800 <= ord(c) <= 0xDFFF))


def _clean_display(attr: str, value: str) -> str:
    """Prepare a display name: secret check first, then a marked cut."""
    if _looks_like_secret(value):
        return REDACTED
    value = _strip_surrogates(value)
    if len(value) > NAME_MAX_CHARS:
        return value[: NAME_MAX_CHARS - 1] + CUT_MARKER
    return value


def _clean_identifier(attr: str, value: str) -> str:
    """Prepare an identifier: full value, or a cut value plus its hash.

    Identifiers must stay distinguishable, so a cut one carries a hash of
    the full value and a marker.
    """
    if _looks_like_secret(value):
        return REDACTED
    value = _strip_surrogates(value)
    if len(value) <= IDENTIFIER_MAX_CHARS:
        return value
    digest = sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{value[:NAME_MAX_CHARS]}{CUT_MARKER}#{digest}"


def _fit_details(details: dict[str, Any]) -> str:
    """Serialize details to at most DETAILS_MAX_BYTES, keeping the event.

    Lists are shortened with their total counts, then long strings, and as a
    last resort a minimal marker with the original keys is stored.
    """
    serialized = _canonical_json(details)
    if len(serialized.encode("utf-8")) <= DETAILS_MAX_BYTES:
        return serialized

    shortened: dict[str, Any] = {}
    counts: dict[str, int] = {}
    for key, value in details.items():
        if isinstance(value, list) and len(value) > 20:
            counts[key] = len(value)
            shortened[key] = value[:20]
        else:
            shortened[key] = value
    if counts:
        shortened["_counts"] = counts

    serialized = _canonical_json(shortened)
    if len(serialized.encode("utf-8")) <= DETAILS_MAX_BYTES:
        return serialized

    for key, value in shortened.items():
        if isinstance(value, str) and len(value) > 500:
            shortened[key] = value[:499] + CUT_MARKER

    serialized = _canonical_json(shortened)
    if len(serialized.encode("utf-8")) <= DETAILS_MAX_BYTES:
        return serialized

    return _canonical_json(
        {"_truncated": True, "keys": sorted(str(k) for k in details.keys())}
    )


def _chmod_best_effort(path: str, mode: int) -> None:
    """Apply permissions, ignoring filesystems that do not support chmod."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


class ActionLog:
    """Append-only, hash-chained action log. One instance per process.

    Only append, append_batch, verify, and head are exposed: there is
    deliberately no update or delete path, for any role. append returns only
    after the entry is committed with synchronous=FULL, so a returned entry
    is durable; on failure it raises ActionLogWriteError after rolling back,
    and the caller must treat the action as not logged.
    """

    available = True

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self.reason: str | None = None
        self.last_write_error: str | None = None
        self._pending_tail_loss: tuple[int, int] | None = None
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_connection()
            self._conn = conn
            self._init_schema()
            self._detect_tail_loss()
        except Exception:
            if conn is not None:
                conn.close()
            raise

    @classmethod
    def open(cls, db_path: str | None = None) -> "ActionLog":
        """Open the log, creating it only when no file exists.

        An existing file is checked through a read-only connection first,
        and used only when it is a healthy log with exactly the expected
        columns and working append-only triggers; anything else is refused,
        and a refused file is never modified. A missing file creates a new
        log and logs a warning: a log that vanished is a loss the checkpoint
        marker planned in a later step will surface.

        Raises:
            ActionLogError: The file cannot be used, e.g. damaged,
                unreadable, an unexpected schema, or a newer version.
        """
        path = db_path or default_db_path()
        db_dir = os.path.dirname(path)

        try:
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
                _chmod_best_effort(db_dir, 0o700)

            # apply permissions even when the file already exists, e.g.
            # after a copy that lost them
            if os.path.exists(path):
                _chmod_best_effort(path, 0o600)
                cls._inspect_existing(path)
                return cls(path)

            logger.warning("Action log file %s is missing, creating a new log", path)
            return cls(path)
        except ActionLogError:
            raise
        except Exception as err:
            raise ActionLogError(f"Unable to open action log at {path}: {err}") from err

    @classmethod
    def _inspect_existing(cls, path: str) -> None:
        """Validate an existing file read-only; it is evidence, never repaired."""
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error as err:
            raise ActionLogError(f"Unable to read action log at {path}: {err}") from err

        try:
            try:
                quick = conn.execute("PRAGMA quick_check").fetchone()
                if not quick or quick[0] != "ok":
                    raise ActionLogError(
                        f"Action log at {path} failed quick_check: {quick}"
                    )

                user_version = conn.execute("PRAGMA user_version").fetchone()[0]
                if user_version > SCHEMA_VERSION:
                    raise ActionLogError(
                        f"Action log schema version {user_version} is newer "
                        f"than supported version {SCHEMA_VERSION}"
                    )

                cls._check_table_and_triggers(conn)
            except ActionLogError:
                raise
            except Exception as err:
                raise ActionLogError(
                    f"Unable to read action log at {path}: {err}"
                ) from err
        finally:
            conn.close()

    @classmethod
    def _check_table_and_triggers(cls, conn: sqlite3.Connection) -> None:
        """Refuse an altered table or triggers that only exist by name."""
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_TABLE_NAME,),
        ).fetchone()
        if row is None:
            raise ActionLogError(f"Action log file is missing the {_TABLE_NAME} table")

        columns = {r[1] for r in conn.execute(f"PRAGMA table_info({_TABLE_NAME})")}
        if columns != _EXPECTED_COLUMNS:
            raise ActionLogError(
                f"Action log table has unexpected columns: {sorted(columns)}"
            )

        triggers = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='trigger' AND tbl_name=?",
                (_TABLE_NAME,),
            )
        }
        for name in _EXPECTED_TRIGGERS:
            sql = triggers.get(name)
            if sql is None or "RAISE(ABORT" not in sql.upper():
                raise ActionLogError(
                    f"Action log is missing a working append-only trigger: {name}"
                )

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._db_path,
            timeout=BUSY_TIMEOUT_SECONDS,
            check_same_thread=False,
        )
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        # without this, INSERT OR REPLACE fires no delete trigger and can
        # rewrite an entry silently
        conn.execute("PRAGMA recursive_triggers=ON")
        return conn

    def _init_schema(self) -> None:
        # existing files were validated read-only in open(); only a brand
        # new file gets the full schema
        with self._lock:
            if self._has_table():
                self._conn.executescript(_CREATE_INDEXES)
            else:
                self._conn.executescript(
                    _CREATE_TABLE + _CREATE_INDEXES + _CREATE_TRIGGERS
                )
            self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

        if not os.path.exists(self._db_path):
            raise ActionLogError(f"Action log file was not created at {self._db_path}")

        _chmod_best_effort(self._db_path, 0o600)

    def _has_table(self) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (_TABLE_NAME,),
        ).fetchone()
        return row is not None

    def _detect_tail_loss(self) -> None:
        """Remember removed tail entries so the next append marks the loss."""
        head = self._conn.execute(
            "SELECT seq FROM action_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        head_seq = head[0] if head else 0
        allocated = self._allocated_seq()
        if allocated > head_seq:
            self._pending_tail_loss = (head_seq + 1, allocated)

    def _allocated_seq(self) -> int:
        """Return the highest sequence number AUTOINCREMENT handed out."""
        row = self._conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name=?", (_TABLE_NAME,)
        ).fetchone()
        return row[0] if row else 0

    def reopen(self) -> "ActionLog":
        """Reconnect to the file; returns a working log or raises."""
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = self._open_connection()
            self._inspect_existing(self._db_path)
            self._detect_tail_loss()
        self.last_write_error = None
        return self

    def close(self) -> None:
        """Close the log. Appends after this raise."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "ActionLog":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _acquire(self, deadline: float) -> None:
        """Take the write lock within the remaining deadline."""
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not self._lock.acquire(timeout=remaining):
            raise ActionLogWriteError("Timed out waiting for the action log")

    def head(self) -> tuple[int, str] | None:
        """Return (seq, hash) of the last committed entry, None when empty.

        Takes the write lock, so the answer never comes from a transaction
        that has not committed yet. Raises ActionLogError on failure.
        """
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        self._acquire(deadline)
        try:
            try:
                row = self._conn.execute(
                    "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
                ).fetchone()
            except sqlite3.Error as err:
                raise ActionLogError(f"Unable to read the log head: {err}") from err
            return (row[0], row[1]) if row else None
        finally:
            self._lock.release()

    def append(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Durably append one entry and return it with seq and hashes.

        Raises ActionLogEntryError for programming errors (wrong type or
        enum) before anything is written. Any write failure rolls back and
        raises ActionLogWriteError; treat the action as not logged.
        """
        return self.append_batch([entry])[0]

    def append_batch(self, entries: list[NewActionLogEntry]) -> list[ActionLogEntry]:
        """Atomically append several entries as one committed transaction.

        Either every entry is durably stored or none is. Returns the stored
        entries with their sequence numbers and hashes; the returned entries
        carry the caller values, not the stored serialization, so details
        stays a dict and identifiers stay full.
        """
        prepared = [self._validate(entry) for entry in entries]
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        self._acquire(deadline)
        try:
            written: list[tuple[int, str, str]] = []
            try:
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                self._conn.execute(f"PRAGMA busy_timeout={max(50, remaining_ms)}")
                self._conn.execute("BEGIN IMMEDIATE")

                row = self._conn.execute(
                    "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                prev_hash = row[1] if row else GENESIS_PREV_HASH
                seq = max(row[0] if row else 0, self._allocated_seq()) + 1

                pending = list(prepared)
                marker_count = 0
                if self._pending_tail_loss is not None:
                    lost_from, lost_to = self._pending_tail_loss
                    pending = [self._tail_loss_columns(lost_from, lost_to)] + pending
                    marker_count = 1
                    self._pending_tail_loss = None

                for columns in pending:
                    columns = {**columns, "seq": seq}
                    entry_hash = _entry_hash(prev_hash, columns)
                    self._conn.execute(
                        "INSERT INTO action_log ("
                        + ", ".join(_HASHED_COLUMNS)
                        + ", prev_hash, hash) VALUES ("
                        + ", ".join("?" for _ in _HASHED_COLUMNS)
                        + ", ?, ?)",
                        [columns[col] for col in _HASHED_COLUMNS]
                        + [prev_hash, entry_hash],
                    )
                    written.append((seq, prev_hash, entry_hash))
                    seq += 1
                    prev_hash = entry_hash

                self._conn.execute("COMMIT")
                self.last_write_error = None
            except Exception as err:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                self.last_write_error = str(err)
                raise ActionLogWriteError(
                    f"Action log entry was not durably written: {err}"
                ) from err
        finally:
            self._lock.release()

        self._secure_files()

        return [
            ActionLogEntry(
                ts_ms=original.ts_ms,
                actor_kind=original.actor_kind,
                via=original.via,
                action=original.action,
                phase=original.phase,
                result=original.result,
                actor=original.actor,
                role=original.role,
                ip=original.ip,
                camera=original.camera,
                object_id=original.object_id,
                range_start=original.range_start,
                range_end=original.range_end,
                request_id=original.request_id,
                details=original.details,
                seq=stored_seq,
                prev_hash=stored_prev,
                hash=stored_hash,
            )
            for original, (stored_seq, stored_prev, stored_hash) in zip(
                entries, written[marker_count:]
            )
        ]

    @staticmethod
    def _tail_loss_columns(lost_from: int, lost_to: int) -> dict[str, Any]:
        """Columns of the marker entry that keeps a removed tail visible."""
        return {
            "ts_ms": int(time.time() * 1000),
            "actor_kind": "system",
            "actor": None,
            "role": None,
            "ip": None,
            "via": "system",
            "action": "log.integrity_failed",
            "phase": "single",
            "result": "error",
            "camera": None,
            "object_id": None,
            "range_start": None,
            "range_end": None,
            "request_id": None,
            "details": _canonical_json({"lost_from": lost_from, "lost_to": lost_to}),
        }

    def _validate(self, entry: NewActionLogEntry) -> dict[str, Any]:
        """Validate types and enums and return the hashable column values.

        User text is cleaned, never rejected: secrets become a marker,
        names are cut with a marker, identifiers keep a hash of the full
        value, and details are shortened to fit.
        """
        for attr, allowed in (
            ("actor_kind", ACTOR_KINDS),
            ("via", VIAS),
            ("phase", PHASES),
            ("result", RESULTS),
        ):
            value = getattr(entry, attr)
            if value not in allowed:
                raise ActionLogEntryError(
                    f"{attr} must be one of {sorted(allowed)}, got {value!r}"
                )

        return {
            "ts_ms": self._check_int("ts_ms", entry.ts_ms, required=True),
            "actor_kind": entry.actor_kind,
            "actor": self._check_display("actor", entry.actor),
            "role": self._check_display("role", entry.role),
            "ip": self._check_display("ip", entry.ip),
            "via": entry.via,
            "action": self._check_display("action", entry.action),
            "phase": entry.phase,
            "result": entry.result,
            "camera": self._check_display("camera", entry.camera),
            "object_id": self._check_identifier("object_id", entry.object_id),
            "range_start": self._check_int("range_start", entry.range_start),
            "range_end": self._check_int("range_end", entry.range_end),
            "request_id": self._check_identifier("request_id", entry.request_id),
            "details": self._check_details(entry.details),
        }

    @staticmethod
    def _check_int(attr: str, value: int | None, required: bool = False) -> int | None:
        if value is None:
            if required:
                raise ActionLogEntryError(f"{attr} is required")
            return None
        # bool is an int subclass, but True is not a valid timestamp or range
        if isinstance(value, bool) or not isinstance(value, int):
            raise ActionLogEntryError(f"{attr} must be an integer")
        if not INT64_MIN <= value <= INT64_MAX:
            raise ActionLogEntryError(f"{attr} exceeds the 64-bit integer range")
        return value

    @staticmethod
    def _check_display(attr: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ActionLogEntryError(f"{attr} must be a string")
        return _clean_display(attr, value)

    @staticmethod
    def _check_identifier(attr: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ActionLogEntryError(f"{attr} must be a string")
        return _clean_identifier(attr, value)

    @staticmethod
    def _check_details(details: dict[str, Any] | None) -> str | None:
        if details is None:
            return None
        if not isinstance(details, dict):
            raise ActionLogEntryError("details must be a dict")
        try:
            serialized = _fit_details(details)
        except (TypeError, ValueError) as err:
            raise ActionLogEntryError(
                f"details must be JSON-serializable: {err}"
            ) from err
        if _looks_like_secret(serialized):
            return json.dumps({"_redacted": True})
        return serialized

    def _secure_files(self) -> None:
        """Restrict the database and its sidecar files to the owner."""
        _chmod_best_effort(self._db_path, 0o600)

        for suffix in ("-wal", "-shm"):
            sidecar = self._db_path + suffix
            if os.path.exists(sidecar):
                _chmod_best_effort(sidecar, 0o600)

    def verify(self) -> VerificationResult:
        """Walk the hash chain and report intact, tampered, or error.

        Reads through a separate read-only connection in a single
        transaction, so an append during verification cannot look like tail
        loss. Never raises: a damaged or unreadable file is reported as
        status "error". Removing the newest entries is flagged through
        sqlite_sequence; an editor can fix that counter too, so the
        checkpoint marker planned in a later step remains necessary.
        """
        uri = f"file:{self._db_path}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True)
        except sqlite3.Error:
            return VerificationResult(
                valid=False,
                checked_entries=0,
                head_seq=None,
                head_hash=None,
                status="error",
            )

        try:
            try:
                conn.execute("BEGIN DEFERRED")
                prev_hash = GENESIS_PREV_HASH
                prev_seq = 0
                checked = 0
                head_seq: int | None = None
                head_hash: str | None = None

                rows = conn.execute(
                    "SELECT "
                    + ", ".join(_HASHED_COLUMNS)
                    + ", prev_hash, hash FROM action_log ORDER BY seq"
                )

                tampered: int | None = None
                for row in rows:
                    columns = dict(zip(_HASHED_COLUMNS, row[: len(_HASHED_COLUMNS)]))
                    stored_prev = row[len(_HASHED_COLUMNS)]
                    stored_hash = row[len(_HASHED_COLUMNS) + 1]

                    try:
                        hash_matches = stored_hash == _entry_hash(stored_prev, columns)
                    except (TypeError, ValueError):
                        hash_matches = False

                    # a gap is legitimate only where the program recorded
                    # removed tail entries with the marker; the hash chain
                    # still has to match
                    is_loss_marker = (
                        columns["action"] == "log.integrity_failed"
                        and columns["seq"] > prev_seq
                    )
                    if (
                        (columns["seq"] != prev_seq + 1 and not is_loss_marker)
                        or stored_prev != prev_hash
                        or not hash_matches
                    ):
                        tampered = columns["seq"]
                        break

                    checked += 1
                    prev_seq = columns["seq"]
                    prev_hash = stored_hash
                    head_seq = columns["seq"]
                    head_hash = stored_hash

                if tampered is not None:
                    return VerificationResult(
                        valid=False,
                        checked_entries=checked,
                        head_seq=head_seq,
                        head_hash=head_hash,
                        broken_seq=tampered,
                        status="tampered",
                    )

                allocated = self._highest_allocated_seq(conn)
                conn.execute("COMMIT")

                if allocated > (head_seq or 0):
                    return VerificationResult(
                        valid=False,
                        checked_entries=checked,
                        head_seq=head_seq,
                        head_hash=head_hash,
                        tail_truncated=True,
                        status="tampered",
                    )

                return VerificationResult(
                    valid=True,
                    checked_entries=checked,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    status="intact",
                )
            except sqlite3.Error:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                return VerificationResult(
                    valid=False,
                    checked_entries=0,
                    head_seq=None,
                    head_hash=None,
                    status="error",
                )
        finally:
            conn.close()

    @staticmethod
    def _highest_allocated_seq(conn: sqlite3.Connection) -> int:
        """Return the highest number AUTOINCREMENT handed out, if recorded."""
        has_sequence = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            ("sqlite_sequence",),
        ).fetchone()
        if has_sequence is None:
            return 0
        row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name=?", (_TABLE_NAME,)
        ).fetchone()
        return row[0] if row else 0

    async def append_async(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Append without blocking the event loop (async handlers use this)."""
        return await asyncio.to_thread(self.append, entry)

    async def append_batch_async(
        self, entries: list[NewActionLogEntry]
    ) -> list[ActionLogEntry]:
        """Append several entries without blocking the event loop."""
        return await asyncio.to_thread(self.append_batch, entries)


class ActionLogUnavailable:
    """Stand-in when the log could not be opened.

    Every append raises ActionLogWriteError, so later parts automatically
    block strict actions while the log is down. The system keeps running and
    recording video; a damaged file is left untouched as evidence, and
    `reopen()` gives a way back without a restart once the file is repaired.
    """

    available = False

    def __init__(self, reason: str | None = None, db_path: str | None = None) -> None:
        self.reason = reason
        self.last_write_error: str | None = reason
        self._db_path = db_path

    def append(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Refuse every append: the log is not available."""
        raise ActionLogWriteError(
            "The action log is not available, the entry was not written"
        )

    def append_batch(self, entries: list[NewActionLogEntry]) -> list[ActionLogEntry]:
        """Refuse the batch: the log is not available."""
        raise ActionLogWriteError(
            "The action log is not available, the entries were not written"
        )

    def verify(self) -> VerificationResult:
        """Nothing to verify when the log is unavailable."""
        return VerificationResult(
            valid=False,
            checked_entries=0,
            head_seq=None,
            head_hash=None,
            status="unavailable",
        )

    def head(self) -> tuple[int, str] | None:
        """No head when the log is unavailable."""
        return None

    def reopen(self, db_path: str | None = None) -> "ActionLog | ActionLogUnavailable":
        """Try to open the log again; returns a working log or itself."""
        path = db_path or self._db_path or default_db_path()
        try:
            return ActionLog.open(path)
        except ActionLogError as err:
            self.reason = str(err)
            self.last_write_error = str(err)
            return self

    def close(self) -> None:
        """Nothing to close."""

    async def append_async(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Refuse the append; see append."""
        raise ActionLogWriteError(
            "The action log is not available, the entry was not written"
        )
