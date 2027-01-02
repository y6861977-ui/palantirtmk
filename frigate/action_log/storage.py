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
The returned entry carries these cleaned values, as stored. Only programming
errors (wrong enum, wrong type) raise ActionLogEntryError. A caller that gets
ActionLogWriteError must treat the action as not logged: SQLite commit is
atomic, so the entry is normally absent afterwards, but after a failed fsync
it can be present (the safe direction), and a retry could log the action
twice.

A file proven damaged is never deleted or repaired: it is renamed together
with its `-wal` and `-shm`, and a new log starts with a `log.integrity_failed`
entry that names the kept files (design section 5). Any other problem (a
locked file, missing rights, a full disk, an I/O error, a newer version, or a
healthy file that is not this log) changes nothing and leaves the log
unavailable, with the kind of problem in `cause`.

`available` means only "a file is open"; it is not a health signal. Whether
an entry can be written is decided by append, never by `available`. `cause`,
`reason`, and `last_write_error` carry the details. One ActionLog object stays
valid for the life of the process: `reopen()` works in place, so everyone who
holds the object sees the recovered log.
"""

import asyncio
import errno
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256
from typing import Any
from urllib.parse import quote

from filelock import FileLock, Timeout

from frigate.const import CONFIG_DIR, REGEX_URL_USERINFO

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
# longer text from a request is hidden unread: the time a secret pattern needs
# grows with the square of the length, and a body may hold megabytes
CHECKED_TEXT_MAX_CHARS = 1000

# How long one call waits in total, lock and database together.
BUSY_TIMEOUT_SECONDS = 5

# How many damaged logs are kept beside the active one. At this limit nothing
# is renamed any more and the log stays unavailable until someone moves the
# kept files away, so a failing disk cannot cause a new file at every start.
MAX_KEPT_DAMAGED = 5

# With less free space than this, an unspecific I/O error means a full disk:
# SQLite reports a -shm file it cannot create as "disk I/O error".
MIN_FREE_BYTES = 256 * 1024

INTEGRITY_ACTION = "log.integrity_failed"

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

_ENTRY_COLUMNS = tuple(name for name in _HASHED_COLUMNS if name != "seq")

_INSERT_ENTRY = (
    "INSERT INTO action_log ("
    + ", ".join(_HASHED_COLUMNS)
    + ", prev_hash, hash) VALUES ("
    + ", ".join("?" for _ in _HASHED_COLUMNS)
    + ", ?, ?)"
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
# the same with "/" or a quote inside the password
_URL_USERINFO = re.compile(REGEX_URL_USERINFO)
# an authorization header or assignment with a real-looking credential value;
# "Authorization: gate 4" and "Basic training hall" are normal text
_AUTHORIZATION_VALUE = re.compile(
    r"(?i)\bauthorization\b\s*[:=]\s*(?:basic|bearer)\s+"
    r"[A-Za-z0-9._~+/=-]{12,}"
)
_BEARER_OR_BASIC = re.compile(r"\b(?:Basic|Bearer)\s+[A-Za-z0-9+/=_-]{12,}")
# in any letter case the value must not be a plain lower-case word
_BEARER_OR_BASIC_ANY_CASE = re.compile(
    r"\b(?i:basic|bearer)\s+(?=\S*[A-Z0-9+/=._])[A-Za-z0-9._~+/=-]{12,}"
)
# credential arguments in a URL or command line. Any password counts, but
# "x?token=1" is just a name someone chose
_PASSWORD_ARGUMENT = re.compile(r"(?i)[?&](?:password|passwd|pass|pwd|psw)=[^\s&]")
_CREDENTIAL_ARGUMENT = re.compile(
    r"(?i)[?&](?:token|secret|api[_-]?key|access[_-]?key|session)=[^\s&]{3,}"
)

_SECRET_PATTERNS = (
    _URL_WITH_CREDENTIALS,
    _URL_USERINFO,
    _AUTHORIZATION_VALUE,
    _BEARER_OR_BASIC,
    _BEARER_OR_BASIC_ANY_CASE,
    _PASSWORD_ARGUMENT,
    _CREDENTIAL_ARGUMENT,
)

# a camera name is free text, and people paste addresses into it. An id stands
# beside it, so a name is removed sooner than any other text
_ADDRESS_IN_NAME = re.compile(
    r"://|:[^\s]*@|(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])"
)


class ActionLogCause(StrEnum):
    """Why the log could not be opened, read, or written."""

    # the file is proven damaged; the only cause that lets it be replaced
    DAMAGED = "damaged"
    # a healthy file that is not an action log
    FOREIGN = "foreign"
    # an action log whose table, counter, or triggers were altered
    ALTERED = "altered"
    NEWER_VERSION = "newer_version"
    NO_SPACE = "no_space"
    NO_RIGHTS = "no_rights"
    LOCKED = "locked"
    IO_ERROR = "io_error"
    # not opened yet, or closed
    CLOSED = "closed"
    UNKNOWN = "unknown"


class ActionLogError(Exception):
    """Base error for the action log. `cause` tells the kind of problem."""

    def __init__(
        self, message: str = "", cause: ActionLogCause = ActionLogCause.UNKNOWN
    ) -> None:
        super().__init__(message)
        self.cause = cause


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
    """An entry durably stored in the log, with the cleaned values."""

    seq: int = 0
    prev_hash: str = GENESIS_PREV_HASH
    hash: str = ""


@dataclass(frozen=True)
class RecordedLoss:
    """A loss the program noticed and recorded as `log.integrity_failed`.

    Attributes:
        seq: Sequence number of the entry that records the loss.
        ts_ms: When the loss was noticed.
        reason: "tail_removed" (newest entries were gone), "rolled_back" (an
            older copy of the file took its place), "replaced" (a file with
            other entries took its place), "damaged" (the file was damaged
            and set aside), or "missing" (no log file, but traces of an
            earlier one).
        lost_from: First lost sequence number, when it is known.
        lost_to: Last lost sequence number, when it is known.
        kept_files: Names of the files that were kept, in the log folder.
    """

    seq: int
    ts_ms: int
    reason: str | None = None
    lost_from: int | None = None
    lost_to: int | None = None
    kept_files: tuple[str, ...] = ()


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
        recorded_losses: Losses the program itself recorded in this log. The
            chain can be "intact" and still have them, so a screen must show
            them and not only `status`.
    """

    valid: bool
    checked_entries: int
    head_seq: int | None
    head_hash: str | None
    broken_seq: int | None = None
    tail_truncated: bool = False
    status: str = "intact"
    recorded_losses: tuple[RecordedLoss, ...] = ()


def default_db_path() -> str:
    """Return the default action log database path."""
    return os.path.join(CONFIG_DIR, DB_DIR_NAME, DB_FILE_NAME)


def _canonical_json(payload: Any) -> str:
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
    value = _strip_surrogates(value)
    if _looks_like_secret(value):
        return REDACTED
    if len(value) > NAME_MAX_CHARS:
        return value[: NAME_MAX_CHARS - 1] + CUT_MARKER
    return value


def clean_text(text: str) -> str:
    """Prepare free text for details: secret check first, then a marked cut.

    Hand over the whole text. A cut before the check could remove the sign a
    pattern looks for and leave the password.
    """
    if len(text) > CHECKED_TEXT_MAX_CHARS:
        return REDACTED
    return _clean_display("details", text)


def clean_camera_name(name: str) -> str:
    """Prepare a camera name for details: no address, no secret, then a cut.

    The check comes first: a cut could remove the sign a pattern looks for and
    leave the password.
    """
    if _ADDRESS_IN_NAME.search(name):
        return REDACTED
    return _clean_display("camera_name", name)


def add_to_details(details: dict[str, Any], added: dict[str, Any]) -> dict[str, Any]:
    """Add to details only what does not cost anything they already say.

    Too long or secret-looking details lose everything, so an addition that
    would cause this is left out. From an added dict the last items go first.
    """
    result = details
    for key, value in added.items():
        candidate = {**result, key: value}
        while not _is_stored_whole(candidate):
            if not isinstance(value, dict) or len(value) < 2:
                break
            value = dict(list(value.items())[:-1])
            candidate = {**result, key: value}
        else:
            result = candidate
    return result


def _is_stored_whole(details: dict[str, Any]) -> bool:
    """Whether details are stored as they are, neither hidden nor shortened."""
    try:
        plain = _plain_details(details)
        serialized = _canonical_json(plain)
    except (TypeError, ValueError, RecursionError):
        # the log refuses these itself
        return False
    return (
        len(serialized.encode("utf-8")) <= DETAILS_MAX_BYTES
        and not _details_hold_secret(plain)
        and not _looks_like_secret(serialized)
    )


def _clean_identifier(attr: str, value: str) -> str:
    """Prepare an identifier: full value, or a cut value plus its hash.

    Identifiers must stay distinguishable, so a cut one carries a hash of
    the full value and a marker.
    """
    value = _strip_surrogates(value)
    if _looks_like_secret(value):
        return REDACTED
    if len(value) <= IDENTIFIER_MAX_CHARS:
        return value
    digest = sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{value[:NAME_MAX_CHARS]}{CUT_MARKER}#{digest}"


def _plain_details(value: Any) -> Any:
    """Return value as plain JSON data without lone surrogates."""
    match value:
        case str():
            return _strip_surrogates(value)
        case dict():
            return {
                _strip_surrogates(str(key)): _plain_details(item)
                for key, item in value.items()
            }
        case list() | tuple():
            return [_plain_details(item) for item in value]
        case float() if not math.isfinite(value):
            return str(value)
        case _:
            return value


def _details_hold_secret(value: Any) -> bool:
    """Check the raw strings, before JSON escaping can hide a pattern."""
    match value:
        case str():
            return _looks_like_secret(value)
        case dict():
            return any(
                _looks_like_secret(key) or _details_hold_secret(item)
                for key, item in value.items()
            )
        case list():
            return any(_details_hold_secret(item) for item in value)
        case _:
            return False


def _fit_details(details: dict[str, Any]) -> str:
    """Serialize details to at most DETAILS_MAX_BYTES, keeping the event.

    Lists are shortened with their total counts, then long strings, and as a
    last resort a minimal marker is stored with the number of keys and as many
    of their names as fit.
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

    marker: dict[str, Any] = {
        "_truncated": True,
        "key_count": len(details),
        "keys": [],
    }
    size = len(_canonical_json(marker))
    for key in sorted(details):
        name = key if len(key) <= NAME_MAX_CHARS else key[:99] + CUT_MARKER
        # one more byte for the separating comma
        size += len(_canonical_json(name)) + 1
        if size > DETAILS_MAX_BYTES:
            break
        marker["keys"].append(name)

    return _canonical_json(marker)


def _chmod_best_effort(path: str, mode: int) -> None:
    """Apply permissions, ignoring filesystems that do not support chmod."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _cause_of(err: Exception, path: str) -> ActionLogCause:
    """Classify an error. Only SQLite's own verdict counts as damage."""
    if isinstance(err, ActionLogError):
        return err.cause
    if isinstance(err, Timeout):
        return ActionLogCause.LOCKED

    cause = ActionLogCause.UNKNOWN
    if isinstance(err, OSError):
        match err.errno:
            case errno.ENOSPC | errno.EDQUOT:
                return ActionLogCause.NO_SPACE
            case errno.EACCES | errno.EPERM | errno.EROFS:
                return ActionLogCause.NO_RIGHTS
            case _:
                cause = ActionLogCause.IO_ERROR
    elif isinstance(err, sqlite3.Error):
        # the low byte is the primary result code
        match (getattr(err, "sqlite_errorcode", None) or 0) & 0xFF:
            case sqlite3.SQLITE_CORRUPT | sqlite3.SQLITE_NOTADB:
                return ActionLogCause.DAMAGED
            case sqlite3.SQLITE_FULL:
                return ActionLogCause.NO_SPACE
            case sqlite3.SQLITE_BUSY | sqlite3.SQLITE_LOCKED:
                return ActionLogCause.LOCKED
            case sqlite3.SQLITE_READONLY | sqlite3.SQLITE_PERM:
                return ActionLogCause.NO_RIGHTS
            case sqlite3.SQLITE_IOERR | sqlite3.SQLITE_CANTOPEN:
                cause = ActionLogCause.IO_ERROR

    if cause is ActionLogCause.IO_ERROR:
        folder = os.path.dirname(path) or "."
        try:
            if shutil.disk_usage(folder).free < MIN_FREE_BYTES:
                return ActionLogCause.NO_SPACE
        except OSError:
            pass
        if not os.access(folder, os.W_OK | os.X_OK) or (
            os.path.exists(path) and not os.access(path, os.R_OK | os.W_OK)
        ):
            return ActionLogCause.NO_RIGHTS

    return cause


def _exists(path: str) -> bool:
    """Tell whether a path exists; raise when that cannot be found out.

    os.path.exists answers False for missing rights or an I/O error too, and
    a new log must never be put over an old one that is only out of reach.
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def _sync_folder(folder: str) -> None:
    """Make renames in a folder durable, where the filesystem allows it."""
    try:
        fd = os.open(folder or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _uri(path: str, mode: str) -> str:
    return f"file:{quote(path)}?mode={mode}"


def _allocated_seq(conn: sqlite3.Connection) -> int:
    """Return the highest sequence number AUTOINCREMENT handed out."""
    row = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name=?", (_TABLE_NAME,)
    ).fetchone()
    if row is None:
        return 0
    if not isinstance(row[0], int):
        raise ActionLogError(
            "The sequence counter of the action log is not a number",
            ActionLogCause.ALTERED,
        )
    return row[0]


def _integrity_columns(details: dict[str, Any]) -> dict[str, Any]:
    """Columns of an entry that keeps a loss visible in the log itself."""
    return {
        **dict.fromkeys(_HASHED_COLUMNS),
        "ts_ms": int(time.time() * 1000),
        "actor_kind": "system",
        "via": "system",
        "action": INTEGRITY_ACTION,
        "phase": "single",
        "result": "error",
        "details": _canonical_json(details),
    }


def _insert_entry(
    conn: sqlite3.Connection, columns: dict[str, Any], seq: int, prev_hash: str
) -> str:
    """Insert one entry into the open transaction and return its hash."""
    columns = {**columns, "seq": seq}
    entry_hash = _entry_hash(prev_hash, columns)
    conn.execute(
        _INSERT_ENTRY,
        [columns[name] for name in _HASHED_COLUMNS] + [prev_hash, entry_hash],
    )
    return entry_hash


class _LogFile:
    """The file on disk: checks it, creates it, and sets a damaged one aside."""

    # -wal and -journal can hold entries, -shm never does
    _DATA_SIDECARS = ("-wal", "-journal")
    _SIDECARS = (*_DATA_SIDECARS, "-shm")

    def __init__(self, path: str) -> None:
        self.path = path
        self.folder, self.name = os.path.split(path)

    def prepare(self, had_log: bool = False) -> None:
        """Make sure a healthy log is at the path, or raise ActionLogError.

        Args:
            had_log: This process had the log open before, so a missing file
                is a loss and not a first start.
        """
        if self.folder:
            os.makedirs(self.folder, exist_ok=True)
            _chmod_best_effort(self.folder, 0o700)

        if self._find_problem() is None:
            return

        # a second process must not replace a log this one has just made. The
        # check is repeated, so one bad read cannot condemn a healthy file
        with FileLock(f"{self.path}.lock", timeout=BUSY_TIMEOUT_SECONDS, mode=0o600):
            problem = self._find_problem()
            if problem is not None:
                self._start_new_log(problem, had_log)

    def _find_problem(self) -> str | None:
        """Return None for a healthy log, or why it has to be replaced.

        Raises ActionLogError for every problem that must change nothing.
        """
        if not _exists(self.path):
            return "missing"

        # apply permissions even when the file already exists, e.g. after a
        # copy that lost them
        _chmod_best_effort(self.path, 0o600)
        try:
            self._inspect()
        except Exception as err:
            cause = _cause_of(err, self.path)
            if isinstance(err, UnicodeDecodeError):
                # a schema that is not text; SQLite itself always writes text
                cause = ActionLogCause.DAMAGED
            if cause is not ActionLogCause.DAMAGED:
                raise ActionLogError(
                    f"Unable to use action log at {self.path}: {err}", cause
                ) from err
            logger.error("Action log at %s is damaged: %s", self.path, err)
            return "damaged"
        return None

    def _inspect(self) -> None:
        """Validate the file through a read-only connection."""
        if not os.path.isfile(self.path):
            raise ActionLogError("not a regular file", ActionLogCause.FOREIGN)
        # checked before SQLite sees the file, which could drop its -wal
        if os.path.getsize(self.path) == 0:
            raise ActionLogError("the file is empty", ActionLogCause.DAMAGED)

        conn = sqlite3.connect(
            _uri(self.path, "ro"), uri=True, timeout=BUSY_TIMEOUT_SECONDS
        )
        try:
            conn.text_factory = lambda raw: raw.decode("utf-8")
            schema = {
                (kind, name): sql or ""
                for kind, name, sql in conn.execute(
                    "SELECT type, name, sql FROM sqlite_master"
                )
            }
            if ("table", _TABLE_NAME) not in schema:
                raise ActionLogError(
                    f"the file has no {_TABLE_NAME} table", ActionLogCause.FOREIGN
                )

            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ActionLogError(
                    f"schema version {version} is newer than the supported "
                    f"version {SCHEMA_VERSION}",
                    ActionLogCause.NEWER_VERSION,
                )

            check = conn.execute("PRAGMA quick_check(1)").fetchone()
            if check is None or check[0] != "ok":
                raise ActionLogError(
                    f"quick_check failed: {check}", ActionLogCause.DAMAGED
                )

            columns = {r[1] for r in conn.execute(f"PRAGMA table_info({_TABLE_NAME})")}
            if columns != _EXPECTED_COLUMNS:
                raise ActionLogError(
                    f"unexpected columns: {sorted(columns)}", ActionLogCause.ALTERED
                )

            # a trigger that exists only by name does not protect anything
            for name in sorted(_EXPECTED_TRIGGERS):
                if "RAISE(ABORT" not in schema.get(("trigger", name), "").upper():
                    raise ActionLogError(
                        f"missing a working append-only trigger: {name}",
                        ActionLogCause.ALTERED,
                    )

            _allocated_seq(conn)
        finally:
            conn.close()

    def _start_new_log(self, problem: str, had_log: bool) -> None:
        """Set aside what is left of the old log and put a new one in place.

        The new log is complete, with its first entry, before the old file is
        touched. A stop at any point therefore leaves either the old file, or
        no file plus the kept ones, which the next start records.
        """
        leftovers = [suffix for suffix in self._SIDECARS if _exists(self.path + suffix)]
        if problem == "damaged":
            leftovers.insert(0, "")
        elif not any(
            os.path.getsize(self.path + suffix)
            for suffix in leftovers
            if suffix in self._DATA_SIDECARS
        ):
            leftovers = []

        kept = self._kept_logs()
        moves: list[tuple[str, str]] = []
        if leftovers:
            if len(kept) >= MAX_KEPT_DAMAGED:
                raise ActionLogError(
                    f"Action log at {self.path} is {problem}, and {len(kept)} "
                    "damaged logs are already kept beside it. Move them to "
                    "another place to start a new log",
                    ActionLogCause.DAMAGED,
                )
            target = self._free_name(kept)
            moves = [(self.name + suffix, target + suffix) for suffix in leftovers]

        first_entry = None
        if moves or kept or had_log:
            first_entry = _integrity_columns(
                {
                    "reason": problem,
                    "file": self.name,
                    "kept_files": [new for _, new in moves] or sorted(kept),
                }
            )

        new_path = self._build(first_entry)
        try:
            for old, new in moves:
                os.rename(
                    os.path.join(self.folder, old), os.path.join(self.folder, new)
                )
                logger.error("Kept the old action log file %s as %s", old, new)
            _sync_folder(self.folder)
            os.rename(new_path, self.path)
            _sync_folder(self.folder)
        except OSError:
            self._remove_unfinished()
            raise
        logger.warning(
            "Action log file %s was %s, started a new log", self.path, problem
        )

    def _kept_prefix(self) -> tuple[str, str]:
        stem, extension = os.path.splitext(self.name)
        return f"{stem}.damaged-", extension

    def _kept_logs(self) -> set[str]:
        """Names of the logs set aside earlier, without sidecar suffixes."""
        prefix, _ = self._kept_prefix()
        names = set()
        for name in os.listdir(self.folder or "."):
            if name.startswith(prefix):
                for suffix in self._SIDECARS:
                    name = name.removesuffix(suffix)
                names.add(name)
        return names

    def _free_name(self, kept: set[str]) -> str:
        prefix, extension = self._kept_prefix()
        base = prefix + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        name = base + extension
        number = 2
        while name in kept:
            name = f"{base}-{number}{extension}"
            number += 1
        return name

    def _remove_unfinished(self) -> None:
        """Remove a half-made new log. No caller ever had an entry in it."""
        for suffix in ("", *self._SIDECARS):
            try:
                os.remove(f"{self.path}.new{suffix}")
            except FileNotFoundError:
                pass

    def _build(self, first_entry: dict[str, Any] | None) -> str:
        """Create a complete new log beside the final path."""
        self._remove_unfinished()
        new_path = f"{self.path}.new"
        try:
            # created by hand, so it is never readable for others
            os.close(os.open(new_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            conn = sqlite3.connect(new_path, isolation_level=None)
            try:
                conn.execute("PRAGMA synchronous=FULL")
                conn.executescript(
                    "BEGIN;"
                    + _CREATE_TABLE
                    + _CREATE_INDEXES
                    + _CREATE_TRIGGERS
                    + f"PRAGMA user_version={SCHEMA_VERSION};"
                )
                if first_entry is not None:
                    _insert_entry(conn, first_entry, 1, GENESIS_PREV_HASH)
                conn.execute("COMMIT")
                conn.execute("PRAGMA journal_mode=WAL")
            finally:
                conn.close()

            with open(new_path, "rb+") as new_file:
                os.fsync(new_file.fileno())
        except Exception:
            self._remove_unfinished()
            raise
        return new_path


class ActionLog:
    """Append-only, hash-chained action log. One instance per process.

    Only append, append_batch, verify, and head are exposed: there is
    deliberately no update or delete path, for any role. append returns only
    after the entry is committed with synchronous=FULL, so a returned entry
    is durable; on failure it raises ActionLogWriteError after rolling back,
    and the caller must treat the action as not logged.

    The object outlives its file: while the log is unavailable every append
    raises, and a later `reopen()` recovers the same object in place.

    Attributes:
        cause: Why the log is unavailable, None while it is open.
        reason: The same as text for the technical log.
        last_write_error: Text of the last failed append, None after a
            successful one.
    """

    def __init__(self, db_path: str | None = None) -> None:
        """Prepare an unopened log; use open() or open_or_unavailable()."""
        self._db_path = db_path or default_db_path()
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._had_log = False
        self.cause: ActionLogCause | None = ActionLogCause.CLOSED
        self.reason: str | None = "the action log is not open"
        self.last_write_error: str | None = None

    @property
    def available(self) -> bool:
        """True while a file is open. Not a health signal, see the module."""
        return self._conn is not None

    @property
    def writable(self) -> bool:
        """False when the last attempt to store an entry failed."""
        return self.available and self.last_write_error is None

    @classmethod
    def open(cls, db_path: str | None = None) -> "ActionLog":
        """Open the log, creating it when no file exists.

        An existing file is checked through a read-only connection first. A
        healthy log is used, a damaged file is set aside and replaced by a new
        log that says so, and any other file is refused without a change.

        Raises:
            ActionLogError: The log cannot be used; `cause` tells why.
        """
        log = ActionLog(db_path)
        log._attach()
        return log

    @classmethod
    def open_or_unavailable(cls, db_path: str | None = None) -> "ActionLog":
        """Open the log, or return it unavailable. Never raises.

        The object can be given to every part of the program at startup: a
        later reopen() makes the same object work.
        """
        log = ActionLog(db_path)
        try:
            log._attach()
        except ActionLogError as err:
            log._mark_unavailable(err)
        return log

    def _attach(self) -> None:
        """Check or create the file and connect to it."""
        try:
            _LogFile(self._db_path).prepare(self._had_log)
            self._conn = self._open_connection()
        except ActionLogError:
            raise
        except Exception as err:
            raise ActionLogError(
                f"Unable to open action log at {self._db_path}: {err}",
                _cause_of(err, self._db_path),
            ) from err
        self._had_log = True
        self.cause = None
        self.reason = None
        self.last_write_error = None

    def _mark_unavailable(self, err: ActionLogError) -> None:
        self.cause = err.cause
        self.reason = str(err)
        self.last_write_error = str(err)

    def _open_connection(self) -> sqlite3.Connection:
        """Connect to an existing, checked file; never creates one."""
        conn = sqlite3.connect(
            _uri(self._db_path, "rw"),
            uri=True,
            timeout=BUSY_TIMEOUT_SECONDS,
            check_same_thread=False,
        )
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            # without this, INSERT OR REPLACE fires no delete trigger and can
            # rewrite an entry silently
            conn.execute("PRAGMA recursive_triggers=ON")
            conn.executescript(_CREATE_INDEXES)
            # written only when it differs, so a full disk does not stop a
            # healthy log from opening
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except Exception:
            conn.close()
            raise
        return conn

    def reopen(self) -> "ActionLog":
        """Check the file again and reconnect, in place. Returns self.

        Works from every state, also after close(). Does not raise: when the
        log still cannot be used, `available` is False, `cause` and `reason`
        tell why, and reopen() can be tried again. If another call holds the
        log for the whole deadline, nothing changes.
        """
        if not self._lock.acquire(timeout=BUSY_TIMEOUT_SECONDS):
            logger.warning("Action log is busy, it was not reopened")
            return self
        try:
            self._disconnect()
            self._attach()
        except ActionLogError as err:
            self._mark_unavailable(err)
        finally:
            self._lock.release()
        return self

    def _disconnect(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error as err:
                logger.warning("Unable to close the action log cleanly: %s", err)

    def close(self) -> None:
        """Close the log. Appends after this raise."""
        with self._lock:
            if self._conn is not None:
                self._disconnect()
                self.cause = ActionLogCause.CLOSED
                self.reason = "the action log is closed"

    def __enter__(self) -> "ActionLog":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _acquire(self, deadline: float) -> None:
        """Take the write lock within the remaining deadline."""
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not self._lock.acquire(timeout=remaining):
            raise ActionLogWriteError(
                "Timed out waiting for the action log", ActionLogCause.LOCKED
            )

    def head(self) -> tuple[int, str] | None:
        """Return (seq, hash) of the last committed entry.

        None when the log is empty or unavailable, see `available`.

        Takes the write lock, so the answer never comes from a transaction
        that has not committed yet. Raises ActionLogError on failure.
        """
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        self._acquire(deadline)
        try:
            if self._conn is None:
                return None
            try:
                row = self._conn.execute(
                    "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
                ).fetchone()
            except sqlite3.Error as err:
                raise ActionLogError(
                    f"Unable to read the log head: {err}",
                    _cause_of(err, self._db_path),
                ) from err
            return (row[0], row[1]) if row else None
        finally:
            self._lock.release()

    def unfinished(self, action: str) -> list[NewActionLogEntry]:
        """Return the `start` entries of an action that have no `finish`.

        Empty when the log is unavailable. Raises ActionLogError on failure.
        """
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        self._acquire(deadline)
        try:
            if self._conn is None:
                return []
            try:
                rows = self._conn.execute(
                    f"SELECT {', '.join(_ENTRY_COLUMNS)} FROM action_log"
                    " WHERE action = ? AND phase = 'start' AND request_id NOT IN"
                    " (SELECT request_id FROM action_log WHERE action = ?"
                    " AND phase = 'finish' AND request_id IS NOT NULL) ORDER BY seq",
                    (action, action),
                ).fetchall()
            except sqlite3.Error as err:
                raise ActionLogError(
                    f"Unable to read the log: {err}", _cause_of(err, self._db_path)
                ) from err
        finally:
            self._lock.release()

        starts = []
        for row in rows:
            values = dict(zip(_ENTRY_COLUMNS, row, strict=True))
            if values["details"] is not None:
                values["details"] = json.loads(values["details"])
            starts.append(NewActionLogEntry(**values))
        return starts

    def append(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Durably append one entry and return it with seq and hashes.

        Raises ActionLogEntryError for programming errors (wrong type or
        enum) before anything is written. Any write failure rolls back and
        raises ActionLogWriteError; treat the action as not logged.
        """
        return self.append_batch([entry])[0]

    def append_batch(self, entries: list[NewActionLogEntry]) -> list[ActionLogEntry]:
        """Atomically append several entries as one committed transaction."""
        return self._store(entries)

    def _lock_wait(self) -> float:
        """How long a write waits for another program to release the file."""
        return BUSY_TIMEOUT_SECONDS

    def _store(
        self,
        entries: list[NewActionLogEntry],
        known_head: tuple[int, str] | None = None,
        renew: tuple[int, Callable[[], NewActionLogEntry]] | None = None,
    ) -> list[ActionLogEntry]:
        """Append entries, comparing the log with the last known head first.

        Either every entry is durably stored or none is. Returns the stored
        entries with their sequence numbers and hashes. They carry the cleaned
        values that were stored, so they are as safe to show as the log.

        When the newest entries are gone, which the sequence counter or the
        known head still remembers, the transaction starts with an entry that
        records the loss, and its number continues after the lost ones.

        Args:
            entries: What to write.
            known_head: Number and hash of an entry known to be in the log,
                written by this process or taken from the checkpoint.
            renew: Position of an entry, and what makes it again as soon as the
                file is locked. For counts that go on during the wait.
        """
        prepared = [self._validate(entry) for entry in entries]
        deadline = time.monotonic() + self._lock_wait()
        self._acquire(deadline)
        try:
            conn = self._conn
            if conn is None:
                raise ActionLogWriteError(
                    "The action log is not available, the entry was not written: "
                    f"{self.reason}",
                    self.cause or ActionLogCause.UNKNOWN,
                )

            written: list[ActionLogEntry] = []
            try:
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                conn.execute(f"PRAGMA busy_timeout={max(50, remaining_ms)}")
                conn.execute("BEGIN IMMEDIATE")

                if renew is not None:
                    position, make = renew
                    entries = [*entries]
                    entries[position] = make()
                    prepared[position] = self._validate(entries[position])

                row = conn.execute(
                    "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                head_seq, prev_hash = row if row else (0, GENESIS_PREV_HASH)
                loss = self._find_loss(conn, head_seq, known_head)
                seq = head_seq + 1

                if loss is not None:
                    # numbers of lost entries are never used again
                    seq = max(head_seq, loss.get("lost_to", 0)) + 1
                    prev_hash = _insert_entry(
                        conn, _integrity_columns(loss), seq, prev_hash
                    )
                    seq += 1

                for entry, columns in zip(entries, prepared):
                    entry_hash = _insert_entry(conn, columns, seq, prev_hash)
                    written.append(
                        self._stored_entry(entry, columns, seq, prev_hash, entry_hash)
                    )
                    seq += 1
                    prev_hash = entry_hash

                conn.execute("COMMIT")
                self.last_write_error = None
            except Exception as err:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                self.last_write_error = str(err)
                raise ActionLogWriteError(
                    f"Action log entry was not durably written: {err}",
                    _cause_of(err, self._db_path),
                ) from err
        finally:
            self._lock.release()

        self._secure_files()
        return written

    @staticmethod
    def _find_loss(
        conn: sqlite3.Connection, head_seq: int, known_head: tuple[int, str] | None
    ) -> dict[str, Any] | None:
        """Describe entries that were in the log and are not there any more."""
        allocated = _allocated_seq(conn)
        known_seq, known_hash = known_head or (0, "")

        if max(allocated, known_seq) > head_seq:
            loss: dict[str, Any] = {
                "reason": "tail_removed",
                "lost_from": head_seq + 1,
                "lost_to": max(allocated, known_seq),
            }
            if known_seq > allocated:
                # the counter does not know them either: another or an older file
                loss["reason"] = "rolled_back" if head_seq else "missing"
                first = conn.execute(
                    "SELECT action, details FROM action_log WHERE seq = 1"
                ).fetchone()
                if head_seq == 1 and first and first[0] == INTEGRITY_ACTION:
                    # a new log after a loss that is recorded already
                    try:
                        loss["reason"] = json.loads(first[1])["reason"]
                    except (TypeError, ValueError, KeyError):
                        pass
                loss["known_seq"] = known_seq
                loss["known_hash"] = known_hash
            return loss

        if known_seq:
            stored = conn.execute(
                "SELECT hash FROM action_log WHERE seq = ?", (known_seq,)
            ).fetchone()
            if stored is None or stored[0] != known_hash:
                return {
                    "reason": "replaced",
                    "known_seq": known_seq,
                    "known_hash": known_hash,
                }
        return None

    @staticmethod
    def _stored_entry(
        entry: NewActionLogEntry,
        columns: dict[str, Any],
        seq: int,
        prev_hash: str,
        entry_hash: str,
    ) -> ActionLogEntry:
        details = columns["details"]
        return ActionLogEntry(
            **{
                **columns,
                "details": json.loads(details) if details is not None else None,
                "seq": seq,
            },
            prev_hash=prev_hash,
            hash=entry_hash,
        )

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
            if not isinstance(value, str) or value not in allowed:
                raise ActionLogEntryError(
                    f"{attr} must be one of {sorted(allowed)}, got {value!r}"
                )

        if not isinstance(entry.action, str) or not entry.action:
            raise ActionLogEntryError("action must be a non-empty string")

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
            plain = _plain_details(details)
            serialized = _canonical_json(plain)
            # also check the text, for a pattern that spans a key and its value
            if _details_hold_secret(plain) or _looks_like_secret(serialized):
                return json.dumps({"_redacted": True})
            return _fit_details(plain)
        except (TypeError, ValueError, RecursionError) as err:
            raise ActionLogEntryError(
                f"details must be JSON-serializable: {err}"
            ) from err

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
        sqlite_sequence; an editor can fix that counter too, which only
        the checkpoint outside the folder can show (see checkpoint.py).

        Losses the program recorded itself do not break the chain. They are
        listed in `recorded_losses`, whatever the status is.
        """
        if not self.available:
            return VerificationResult(
                valid=False,
                checked_entries=0,
                head_seq=None,
                head_hash=None,
                status="unavailable",
            )

        try:
            conn = sqlite3.connect(
                _uri(self._db_path, "ro"),
                uri=True,
                timeout=BUSY_TIMEOUT_SECONDS,
                isolation_level=None,
            )
            try:
                # ends with the connection
                conn.execute("BEGIN DEFERRED")
                return self._walk_chain(conn)
            finally:
                conn.close()
        except Exception as err:
            logger.error("Unable to verify the action log: %s", err)
            return VerificationResult(
                valid=False,
                checked_entries=0,
                head_seq=None,
                head_hash=None,
                status="error",
            )

    def _walk_chain(self, conn: sqlite3.Connection) -> VerificationResult:
        intact = VerificationResult(
            valid=True, checked_entries=0, head_seq=None, head_hash=None
        )
        prev_hash = GENESIS_PREV_HASH
        prev_seq = 0
        checked = 0
        losses: list[RecordedLoss] = []

        for row in conn.execute(
            "SELECT "
            + ", ".join(_HASHED_COLUMNS)
            + ", prev_hash, hash FROM action_log ORDER BY seq"
        ):
            columns = dict(zip(_HASHED_COLUMNS, row))
            stored_prev, stored_hash = row[-2:]
            seq = columns["seq"]

            try:
                hash_matches = stored_hash == _entry_hash(stored_prev, columns)
            except (TypeError, ValueError):
                hash_matches = False

            loss = self._parse_loss(columns)
            # a gap is legitimate only where the program recorded exactly
            # these entries as removed; the hash chain still has to match
            expected_seq = prev_seq + 1
            if loss is not None and loss.lost_from == expected_seq:
                expected_seq = (loss.lost_to or 0) + 1

            if seq != expected_seq or stored_prev != prev_hash or not hash_matches:
                return replace(
                    intact,
                    valid=False,
                    checked_entries=checked,
                    head_seq=prev_seq or None,
                    head_hash=prev_hash if checked else None,
                    broken_seq=seq,
                    status="tampered",
                    recorded_losses=tuple(losses),
                )

            if loss is not None:
                losses.append(loss)
            checked += 1
            prev_seq = seq
            prev_hash = stored_hash

        result = replace(
            intact,
            checked_entries=checked,
            head_seq=prev_seq or None,
            head_hash=prev_hash if checked else None,
            recorded_losses=tuple(losses),
        )

        try:
            allocated = _allocated_seq(conn)
        except ActionLogError:
            return replace(result, valid=False, status="tampered")
        if allocated > prev_seq:
            return replace(result, valid=False, tail_truncated=True, status="tampered")
        return result

    @staticmethod
    def _parse_loss(columns: dict[str, Any]) -> RecordedLoss | None:
        """Read an entry that records a loss; None for every other entry."""
        if columns["action"] != INTEGRITY_ACTION:
            return None
        try:
            details = json.loads(columns["details"])
        except (TypeError, ValueError):
            details = None
        if not isinstance(details, dict):
            details = {}

        def number(key: str) -> int | None:
            value = details.get(key)
            return value if isinstance(value, int) else None

        kept = details.get("kept_files")
        reason = details.get("reason")
        return RecordedLoss(
            seq=columns["seq"],
            ts_ms=columns["ts_ms"],
            reason=reason if isinstance(reason, str) else None,
            lost_from=number("lost_from"),
            lost_to=number("lost_to"),
            kept_files=(
                tuple(str(name) for name in kept) if isinstance(kept, list) else ()
            ),
        )

    async def append_async(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Append without blocking the event loop (async handlers use this)."""
        return await asyncio.to_thread(self.append, entry)

    async def append_batch_async(
        self, entries: list[NewActionLogEntry]
    ) -> list[ActionLogEntry]:
        """Append several entries without blocking the event loop."""
        return await asyncio.to_thread(self.append_batch, entries)


class ActionLogUnavailable(ActionLog):
    """A log that starts unavailable, without touching any file.

    Every append raises ActionLogWriteError, so strict actions are blocked
    while the log is down. It is an ordinary ActionLog otherwise: reopen()
    recovers this same object, and `available` becomes True.
    """

    def __init__(
        self,
        reason: str | None = None,
        db_path: str | None = None,
        cause: ActionLogCause = ActionLogCause.UNKNOWN,
    ) -> None:
        super().__init__(db_path)
        self._mark_unavailable(
            ActionLogError(reason or "the action log is not available", cause)
        )
