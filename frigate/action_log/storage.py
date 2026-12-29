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
`sqlite_sequence`, which AUTOINCREMENT never decrements; the checkpoint
marker planned in a later step remains necessary.

Caller contract: pass field values as they are known. String fields are
truncated to 100 characters (design section 1.5), oversized integers and
`details` are refused with ActionLogEntryError, and text that looks like a
credential (userinfo in a URL, authorization headers, credential query
arguments) is refused, so a secret never reaches the log. A refused entry
is a programming error at the collection layer; a caller must not skip
logging the event because of it.

As a safety net for section 1.5 of the design, append refuses text that looks
like a credential, so a collection-layer mistake fails loudly in tests instead
of writing a secret into the log.
"""

import json
import logging
import os
import re
import sqlite3
import threading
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

# How long an append waits for a locked database before it fails. The log is
# written by a single process, so contention is brief; a caller must get a
# fast answer, not a minute-long stall.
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

# userinfo in a URL, e.g. rtsp://admin:password@192.168.1.5
_URL_WITH_CREDENTIALS = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/'\"]*@")
_AUTHORIZATION_HEADER = re.compile(r"(?i)\bauthorization\b\s*[:=]")
_BEARER_OR_BASIC = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}")
_CREDENTIAL_ARGUMENT = re.compile(
    r"(?i)[?&](?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|session)="
)

_SECRET_PATTERNS = (
    _URL_WITH_CREDENTIALS,
    _AUTHORIZATION_HEADER,
    _BEARER_OR_BASIC,
    _CREDENTIAL_ARGUMENT,
)


class ActionLogError(Exception):
    """Base error for the action log."""


class ActionLogEntryError(ActionLogError, ValueError):
    """An entry violates the field rules or contains a secret."""


class ActionLogWriteError(ActionLogError):
    """The entry could not be durably written."""


@dataclass(frozen=True)
class NewActionLogEntry:
    """An entry to append. Field rules follow design section 1.2.

    Pass values as they are known: strings longer than 100 characters are
    truncated, so an over-long user name never loses the event. Values that
    cannot be stored safely (integers above 64 bits, details over 4 KB, text
    that looks like a credential) raise ActionLogEntryError and must be
    treated as a collection-layer bug, not a reason to skip the event.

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
        valid: True when every entry matches its stored hash and no tail
            loss is visible in sqlite_sequence.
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


def _chmod_best_effort(path: str, mode: int) -> None:
    """Apply permissions, ignoring filesystems that do not support chmod."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


class ActionLog:
    """Append-only, hash-chained action log. One instance per process.

    Only append, verify, and head are exposed: there is deliberately no
    update or delete path, for any role. append returns only after the entry
    is committed with synchronous=FULL, so a returned entry is durable; on
    any failure it raises ActionLogWriteError and the caller must treat the
    action as not logged.
    """

    available = True

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_connection()
            self._conn = conn
            self._init_schema()
        except Exception:
            if conn is not None:
                conn.close()
            raise

    @classmethod
    def open(cls, db_path: str | None = None) -> "ActionLog":
        """Open the log, creating the file, table, and triggers if needed.

        An existing file is used only when its table has exactly the expected
        columns and both append-only triggers; anything else is refused, and
        the file is never repaired, replaced, or renamed silently.

        Args:
            db_path: Database file path. Defaults to /config/action_log.

        Returns:
            An open ActionLog ready for appends.

        Raises:
            ActionLogError: The file cannot be opened or initialized, e.g.
                damaged, unreadable, an unexpected schema, or written by a
                newer version.
        """
        path = db_path or default_db_path()
        db_dir = os.path.dirname(path)

        try:
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
                _chmod_best_effort(db_dir, 0o700)

            # apply permissions even when the file already exists, e.g. after a
            # copy that lost them
            if os.path.exists(path):
                _chmod_best_effort(path, 0o600)

            log = cls(path)
            log._secure_files()
            return log
        except (sqlite3.Error, OSError) as err:
            raise ActionLogError(f"Unable to open action log at {path}: {err}") from err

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
        user_version = self._conn.execute("PRAGMA user_version").fetchone()[0]

        if user_version > SCHEMA_VERSION:
            raise ActionLogError(
                f"Action log schema version {user_version} is newer than "
                f"supported version {SCHEMA_VERSION}"
            )

        with self._lock:
            if self._has_table():
                self._check_existing_schema()
                # indexes are performance only, so missing ones may be added
                self._conn.executescript(_CREATE_INDEXES)
            else:
                self._conn.executescript(
                    _CREATE_TABLE + _CREATE_INDEXES + _CREATE_TRIGGERS
                )

            if user_version == 0:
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

    def _check_existing_schema(self) -> None:
        """Refuse a table that was altered or stripped of its triggers.

        The file is evidence; a mismatch is reported, not repaired.
        """
        columns = {
            row[1] for row in self._conn.execute(f"PRAGMA table_info({_TABLE_NAME})")
        }
        if columns != _EXPECTED_COLUMNS:
            raise ActionLogError(
                f"Action log table has unexpected columns: {sorted(columns)}"
            )

        triggers = {
            row[0]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=?",
                (_TABLE_NAME,),
            )
        }
        if not _EXPECTED_TRIGGERS <= triggers:
            missing = sorted(_EXPECTED_TRIGGERS - triggers)
            raise ActionLogError(
                f"Action log is missing append-only triggers: {missing}"
            )

    def _secure_files(self) -> None:
        """Restrict the database and its sidecar files to the owner."""
        _chmod_best_effort(self._db_path, 0o600)

        for suffix in ("-wal", "-shm"):
            sidecar = self._db_path + suffix
            if os.path.exists(sidecar):
                _chmod_best_effort(sidecar, 0o600)

    def close(self) -> None:
        """Close the log. Appends after this raise."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "ActionLog":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def head(self) -> tuple[int, str] | None:
        """Return (seq, hash) of the last committed entry, None when empty.

        Takes the write lock so the answer never comes from a transaction
        that has not committed yet.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        return (row[0], row[1]) if row else None

    def append(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Durably append an entry and return it with seq, prev_hash, hash.

        The entry is committed with synchronous=FULL before returning, so a
        returned entry survives a process kill or power loss. Any failure
        rolls the transaction back and raises ActionLogWriteError, and the
        entry is then not in the log; the caller must treat the action as
        not logged.

        Args:
            entry: The entry to append. String fields are truncated to 100
                characters; oversized integers and details, and text that
                looks like a credential, raise ActionLogEntryError before
                anything is written.

        Returns:
            The stored entry with its assigned sequence number and hashes.

        Raises:
            ActionLogEntryError: Field rules or the no-secrets rule violated.
            ActionLogWriteError: The entry was not durably written.
        """
        columns = self._validate(entry)

        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                prev_hash = row[1] if row else GENESIS_PREV_HASH
                seq = (row[0] if row else 0) + 1

                stored = {**columns, "seq": seq}
                entry_hash = _entry_hash(prev_hash, stored)

                self._conn.execute(
                    "INSERT INTO action_log ("
                    + ", ".join(_HASHED_COLUMNS)
                    + ", prev_hash, hash) VALUES ("
                    + ", ".join("?" for _ in _HASHED_COLUMNS)
                    + ", ?, ?)",
                    [stored[col] for col in _HASHED_COLUMNS] + [prev_hash, entry_hash],
                )
                self._conn.execute("COMMIT")
                self._secure_files()
            except Exception as err:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise ActionLogWriteError(
                    f"Action log entry was not durably written: {err}"
                ) from err

        return ActionLogEntry(
            **columns,
            seq=seq,
            prev_hash=prev_hash,
            hash=entry_hash,
        )

    def _validate(self, entry: NewActionLogEntry) -> dict[str, Any]:
        """Validate an entry and return its hashable column values."""
        columns: dict[str, Any] = {
            "ts_ms": self._check_int("ts_ms", entry.ts_ms, required=True),
            "actor_kind": entry.actor_kind,
            "actor": self._check_name("actor", entry.actor),
            "role": self._check_name("role", entry.role),
            "ip": self._check_name("ip", entry.ip),
            "via": entry.via,
            "action": self._check_name("action", entry.action),
            "phase": entry.phase,
            "result": entry.result,
            "camera": self._check_name("camera", entry.camera),
            "object_id": self._check_name("object_id", entry.object_id),
            "range_start": self._check_int("range_start", entry.range_start),
            "range_end": self._check_int("range_end", entry.range_end),
            "request_id": self._check_name("request_id", entry.request_id),
            "details": self._check_details(entry.details),
        }

        for attr, allowed in (
            ("actor_kind", ACTOR_KINDS),
            ("via", VIAS),
            ("phase", PHASES),
            ("result", RESULTS),
        ):
            value = columns[attr]
            if value not in allowed:
                raise ActionLogEntryError(
                    f"{attr} must be one of {sorted(allowed)}, got {value!r}"
                )

        for attr in (
            "actor",
            "role",
            "ip",
            "via",
            "action",
            "camera",
            "object_id",
            "request_id",
            "details",
        ):
            value = columns[attr]
            if isinstance(value, str) and _looks_like_secret(value):
                raise ActionLogEntryError(
                    f"{attr} appears to contain a credential and must not "
                    "be written to the action log"
                )

        return columns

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
    def _check_name(attr: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ActionLogEntryError(f"{attr} must be a string")
        # truncated, not refused: an over-long name must never lose the event
        return value[:NAME_MAX_CHARS]

    @staticmethod
    def _check_details(details: dict[str, Any] | None) -> str | None:
        if details is None:
            return None
        try:
            serialized = _canonical_json(details)
        except (TypeError, ValueError) as err:
            raise ActionLogEntryError(
                f"details must be JSON-serializable: {err}"
            ) from err
        if len(serialized.encode("utf-8")) > DETAILS_MAX_BYTES:
            raise ActionLogEntryError(f"details exceeds {DETAILS_MAX_BYTES} bytes")
        return serialized

    def verify(self) -> VerificationResult:
        """Walk the hash chain and report the first broken entry.

        Reads through a separate read-only connection, so verification does
        not block appends. Removing the newest entries is flagged through
        sqlite_sequence, which AUTOINCREMENT never decrements; an attacker
        can fix that counter too, so the checkpoint marker planned in a
        later step remains necessary.

        Returns:
            A VerificationResult with the validity and the head of the chain.
        """
        uri = f"file:{self._db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            prev_hash = GENESIS_PREV_HASH
            expected_seq = 1
            checked = 0
            head_seq: int | None = None
            head_hash: str | None = None

            rows = conn.execute(
                "SELECT "
                + ", ".join(_HASHED_COLUMNS)
                + ", prev_hash, hash FROM action_log ORDER BY seq"
            )

            for row in rows:
                columns = dict(zip(_HASHED_COLUMNS, row[: len(_HASHED_COLUMNS)]))
                stored_prev = row[len(_HASHED_COLUMNS)]
                stored_hash = row[len(_HASHED_COLUMNS) + 1]

                if (
                    columns["seq"] != expected_seq
                    or stored_prev != prev_hash
                    or stored_hash != _entry_hash(stored_prev, columns)
                ):
                    return VerificationResult(
                        valid=False,
                        checked_entries=checked,
                        head_seq=head_seq,
                        head_hash=head_hash,
                        broken_seq=columns["seq"],
                    )

                checked += 1
                expected_seq += 1
                prev_hash = stored_hash
                head_seq = columns["seq"]
                head_hash = stored_hash

            highest_allocated = self._highest_allocated_seq(conn)

            if highest_allocated > (head_seq or 0):
                return VerificationResult(
                    valid=False,
                    checked_entries=checked,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    tail_truncated=True,
                )

            return VerificationResult(
                valid=True,
                checked_entries=checked,
                head_seq=head_seq,
                head_hash=head_hash,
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


class ActionLogUnavailable:
    """Stand-in when the log could not be opened.

    Every append raises ActionLogWriteError, so later parts automatically
    block strict actions while the log is down. The system keeps running and
    recording video; init keeps a damaged file untouched as evidence.
    """

    available = False

    def append(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Refuse every append: the log is not available."""
        raise ActionLogWriteError(
            "The action log is not available, the entry was not written"
        )

    def verify(self) -> VerificationResult:
        """Nothing to verify when the log is unavailable."""
        return VerificationResult(
            valid=False,
            checked_entries=0,
            head_seq=None,
            head_hash=None,
        )

    def head(self) -> tuple[int, str] | None:
        """No head when the log is unavailable."""
        return None

    def close(self) -> None:
        """Nothing to close."""
