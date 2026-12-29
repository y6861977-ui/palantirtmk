"""Read-only access to the action log for the API and the CSV export.

Every call opens its own read-only connection and closes it again, so reading
never takes the write lock and a slow client cannot hold a snapshot that keeps
the `-wal` file from being emptied. The log only grows and numbers are never
reused, so paging by sequence number is stable while entries are added.

Values come back cleaned for display: a log edited from outside can hold
anything, and names chosen by users can hold control characters or marks that
reverse the reading direction. Such characters are replaced, never removed, so
a reader can see that something was there.
"""

import json
import math
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from frigate.action_log.storage import (
    _HASHED_COLUMNS,
    BUSY_TIMEOUT_SECONDS,
    INT64_MAX,
    INTEGRITY_ACTION,
    ActionLog,
    ActionLogCause,
    ActionLogError,
    RecordedLoss,
    _cause_of,
    _LogFile,
    _uri,
)

# Up to this many matches are found through an index and sorted; with more the
# table is read in order of the sequence numbers, which finds a page sooner.
INDEX_MATCH_LIMIT = 5000

# How far from an entry its other half (start or finish) is looked for. A small
# site writes less than a thousand entries a day.
PAIR_WINDOW = 20_000

MAX_LOSSES = 100
MAX_FILTER_VALUES = 500

REPLACEMENT = "\ufffd"
# control characters, and marks that change the reading direction
_UNSAFE_TEXT = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff"
    "\ud800-\udfff]"
)

_INT_COLUMNS = frozenset({"seq", "ts_ms", "range_start", "range_end"})
_SELECT = f"SELECT {', '.join(_HASHED_COLUMNS)} FROM action_log"


@dataclass(frozen=True)
class ActionLogFilter:
    """Which entries to read. Empty fields do not restrict anything.

    Attributes:
        from_ms: First moment, inclusive, in milliseconds since epoch.
        to_ms: Last moment, exclusive, in milliseconds since epoch.
        actors: User names.
        actor_kinds: user, unknown, internal_port, mqtt, system.
        actions: Event codes, or a group such as "download.*".
        cameras: Camera names.
        results: ok, denied, error, issued.
    """

    from_ms: int | None = None
    to_ms: int | None = None
    actors: tuple[str, ...] = ()
    actor_kinds: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    cameras: tuple[str, ...] = ()
    results: tuple[str, ...] = ()

    def indexed(self) -> "ActionLogFilter":
        """The part of the filter that an index can answer."""
        return replace(self, actor_kinds=(), results=())

    def where(self) -> tuple[list[str], list[Any]]:
        """Return SQL conditions and their parameters."""
        clauses: list[str] = []
        params: list[Any] = []

        if self.from_ms is not None:
            clauses.append("ts_ms >= ?")
            params.append(self.from_ms)
        if self.to_ms is not None:
            clauses.append("ts_ms < ?")
            params.append(self.to_ms)

        for column, values in (
            ("actor", self.actors),
            ("actor_kind", self.actor_kinds),
            ("camera", self.cameras),
            ("result", self.results),
        ):
            if values:
                clauses.append(f"{column} IN ({', '.join('?' for _ in values)})")
                params.extend(values)

        if self.actions:
            parts = []
            for action in self.actions:
                if action.endswith(".*"):
                    # "/" is the character after "."
                    parts.append("(action >= ? AND action < ?)")
                    params.extend((action[:-1], f"{action[:-2]}/"))
                else:
                    parts.append("action = ?")
                    params.append(action)
            clauses.append(f"({' OR '.join(parts)})")

        return clauses, params


@dataclass(frozen=True)
class ActionLogPage:
    """One page, newest first.

    Attributes:
        entries: Column values by name. `pair` holds the other half of a start
            or finish entry, or None.
        next_before_seq: Where the next page starts, None on the last page.
        head_seq: Newest entry of the whole log, to notice new entries.
    """

    entries: list[dict[str, Any]] = field(default_factory=list)
    next_before_seq: int | None = None
    head_seq: int | None = None


@dataclass(frozen=True)
class ActionLogSummary:
    """What the status shows about the content of the log.

    Attributes:
        head: Number, time, and hash of the newest entry, None when empty.
        losses: Newest recorded losses, newest first.
        loss_count: Number of all recorded losses.
        actors, actions, cameras: Values that occur in the log, for filters.
    """

    head: tuple[int, int | None, str] | None = None
    losses: list[RecordedLoss] = field(default_factory=list)
    loss_count: int = 0
    actors: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    cameras: list[str] = field(default_factory=list)


def safe_text(value: Any) -> str | None:
    """Return a stored value as text that is harmless to show."""
    if value is None:
        return None
    if isinstance(value, bytes):
        return REPLACEMENT
    return _UNSAFE_TEXT.sub(REPLACEMENT, str(value))


def _safe_json(value: Any) -> Any:
    match value:
        case str():
            return safe_text(value)
        case dict():
            return {safe_text(key): _safe_json(item) for key, item in value.items()}
        case list():
            return [_safe_json(item) for item in value]
        case float() if not math.isfinite(value):
            return str(value)
        case _:
            return value


def _safe_details(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        details = _safe_json(json.loads(value))
    except (TypeError, ValueError, RecursionError):
        details = None
    # only a log edited from outside holds anything but an object here
    return details if isinstance(details, dict) else {"_unreadable": True}


def _entry(row: tuple[Any, ...]) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    for name, value in zip(_HASHED_COLUMNS, row):
        if name in _INT_COLUMNS:
            entry[name] = value if isinstance(value, int) else None
        elif name == "details":
            entry[name] = _safe_details(value)
        else:
            entry[name] = safe_text(value)
    return entry


class ActionLogReader:
    """Answers questions about a log without ever writing to it."""

    def __init__(self, log: ActionLog) -> None:
        self._log = log

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open one read snapshot; every failure becomes ActionLogError."""
        log = self._log
        if not log.available:
            raise ActionLogError(
                "The action log is not available", log.cause or ActionLogCause.UNKNOWN
            )
        try:
            conn = sqlite3.connect(
                _uri(log._db_path, "ro"),
                uri=True,
                timeout=BUSY_TIMEOUT_SECONDS,
                isolation_level=None,
            )
            try:
                # a changed byte must not hide the rest of the page
                conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
                conn.execute("BEGIN DEFERRED")
                yield conn
            finally:
                conn.close()
        except sqlite3.Error as err:
            raise ActionLogError(
                f"Unable to read the action log: {err}", _cause_of(err, log._db_path)
            ) from err

    def page(
        self, entry_filter: ActionLogFilter, limit: int, before_seq: int | None = None
    ) -> ActionLogPage:
        """Return up to limit entries below before_seq, newest first."""
        with self._connect() as conn:
            rows = self._newest(conn, entry_filter, limit + 1, before_seq)
            entries = [_entry(row) for row in rows[:limit]]
            self._add_pairs(conn, entries)
            head = conn.execute("SELECT max(seq) FROM action_log").fetchone()[0]
        return ActionLogPage(
            entries=entries,
            next_before_seq=entries[-1]["seq"] if len(rows) > limit else None,
            head_seq=head,
        )

    @staticmethod
    def _newest(
        conn: sqlite3.Connection,
        entry_filter: ActionLogFilter,
        limit: int,
        before_seq: int | None,
    ) -> list[tuple[Any, ...]]:
        clauses, params = entry_filter.where()
        indexed, indexed_params = entry_filter.indexed().where()

        few_matches = False
        if indexed:
            found = conn.execute(
                "SELECT count(*) FROM (SELECT 1 FROM action_log WHERE "
                f"{' AND '.join(indexed)} LIMIT {INDEX_MATCH_LIMIT + 1})",
                indexed_params,
            ).fetchone()[0]
            few_matches = found <= INDEX_MATCH_LIMIT

        # "+seq" keeps SQLite from reading the whole table in order of seq
        table, seq = ("", "+seq") if few_matches else (" NOT INDEXED", "seq")
        if before_seq is not None:
            clauses.append(f"{seq} < ?")
            params.append(before_seq)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return conn.execute(
            f"{_SELECT}{table}{where} ORDER BY {seq} DESC LIMIT ?", [*params, limit]
        ).fetchall()

    @staticmethod
    def _add_pairs(conn: sqlite3.Connection, entries: list[dict[str, Any]]) -> None:
        """Attach the finish to every start, and the start to every finish."""

        def key(entry: dict[str, Any], phase: str) -> tuple[Any, ...]:
            return entry["request_id"], entry["action"], phase

        on_page = {key(entry, entry["phase"]): entry for entry in entries}
        pairs: list[dict[str, Any] | None] = []
        for entry in entries:
            pair = None
            other = {"start": "finish", "finish": "start"}.get(entry["phase"])
            if other and entry["request_id"] is not None:
                pair = on_page.get(key(entry, other))
                if pair is None:
                    seq = entry["seq"]
                    first, last, order = (
                        (seq + 1, seq + PAIR_WINDOW, "ASC")
                        if other == "finish"
                        else (seq - PAIR_WINDOW, seq - 1, "DESC")
                    )
                    row = conn.execute(
                        f"{_SELECT} NOT INDEXED WHERE seq BETWEEN ? AND ? "
                        "AND request_id = ? AND action = ? AND phase = ? "
                        f"ORDER BY seq {order} LIMIT 1",
                        (first, last, entry["request_id"], entry["action"], other),
                    ).fetchone()
                    pair = _entry(row) if row else None
            pairs.append(pair)

        # attached afterwards, so a pair never contains a pair itself
        for entry, pair in zip(entries, [dict(p) if p else None for p in pairs]):
            entry["pair"] = pair

    def count(self, entry_filter: ActionLogFilter) -> tuple[int, int]:
        """Return the number of matching entries and the newest number.

        Both belong to the same moment, so reading up to that number gives
        exactly this many entries later on.
        """
        clauses, params = entry_filter.where()
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            matches = conn.execute(
                f"SELECT count(*) FROM action_log{where}", params
            ).fetchone()[0]
            head = conn.execute("SELECT max(seq) FROM action_log").fetchone()[0]
        return matches, head or 0

    def chunks(
        self, entry_filter: ActionLogFilter, up_to_seq: int, size: int
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield matching entries up to a number, oldest first.

        No connection is open between two chunks.
        """
        clauses, params = entry_filter.where()
        where = " AND ".join([*clauses, "seq > ?", "seq <= ?"])
        last_seq = 0
        while True:
            with self._connect() as conn:
                rows = conn.execute(
                    f"{_SELECT} NOT INDEXED WHERE {where} ORDER BY seq LIMIT ?",
                    [*params, last_seq, min(up_to_seq, INT64_MAX), size],
                ).fetchall()
            if rows:
                last_seq = rows[-1][0]
                yield [_entry(row) for row in rows]
            if len(rows) < size:
                return

    def summary(self) -> ActionLogSummary:
        """Read what the status needs; cheap enough to be asked repeatedly."""
        with self._connect() as conn:
            head = conn.execute(
                "SELECT seq, ts_ms, hash FROM action_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            loss_count = conn.execute(
                "SELECT count(*) FROM action_log WHERE action = ?", (INTEGRITY_ACTION,)
            ).fetchone()[0]
            losses = [
                self._loss(row)
                for row in conn.execute(
                    f"{_SELECT} WHERE action = ? ORDER BY ts_ms DESC, seq DESC LIMIT ?",
                    (INTEGRITY_ACTION, MAX_LOSSES),
                )
            ]
            return ActionLogSummary(
                head=(
                    head[0],
                    head[1] if isinstance(head[1], int) else None,
                    safe_text(head[2]) or "",
                )
                if head
                else None,
                losses=losses,
                loss_count=loss_count,
                actors=self._distinct(conn, "actor"),
                actions=self._distinct(conn, "action"),
                cameras=self._distinct(conn, "camera"),
            )

    @staticmethod
    def _loss(row: tuple[Any, ...]) -> RecordedLoss:
        columns = dict(zip(_HASHED_COLUMNS, row))
        loss = ActionLog._parse_loss(columns)
        assert loss is not None
        return replace(
            loss,
            ts_ms=loss.ts_ms if isinstance(loss.ts_ms, int) else 0,
            reason=safe_text(loss.reason),
            kept_files=tuple(safe_text(name) or "" for name in loss.kept_files),
        )

    @staticmethod
    def _distinct(conn: sqlite3.Connection, column: str) -> list[str]:
        """Jump from value to value in the index instead of reading all rows."""
        rows = conn.execute(
            f"""
            WITH RECURSIVE found(value) AS (
                SELECT min({column}) FROM action_log
                UNION ALL
                SELECT (SELECT min({column}) FROM action_log WHERE {column} > value)
                FROM found WHERE value IS NOT NULL
            )
            SELECT value FROM found WHERE value IS NOT NULL LIMIT ?
            """,
            (MAX_FILTER_VALUES,),
        )
        return [safe_text(value) or "" for (value,) in rows]

    def size_bytes(self) -> int:
        """Size of the log on disk, also when it cannot be opened."""
        return sum(
            _file_size(self._log._db_path + suffix) or 0 for suffix in ("", "-wal")
        )

    def kept_files(self) -> list[tuple[str, int]]:
        """Names and sizes of damaged logs that were set aside."""
        log_file = _LogFile(self._log._db_path)
        prefix, _ = log_file._kept_prefix()
        try:
            names = sorted(os.listdir(log_file.folder or "."))
        except OSError:
            return []
        return [
            (safe_text(name) or "", size)
            for name in names
            if name.startswith(prefix)
            and (size := _file_size(os.path.join(log_file.folder, name))) is not None
        ]


def _file_size(path: str) -> int | None:
    try:
        return os.path.getsize(path)
    except OSError:
        return None
