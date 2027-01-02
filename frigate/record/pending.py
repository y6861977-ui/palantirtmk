"""Keep the entries of finished video files while the database cannot store them.

The database is on the settings disk and the video on the archive disk. When the
settings disk is full, the files are still written, so their entries wait next to
them, in PENDING_FILE on the archive disk, until the database takes them.

The file has one JSON object per line: {"table": "recordings" or "previews",
"row": {column: value}}. A program that looks for files without an entry must
leave out those in pending_paths(), and wait while archive_unsearched is set.
"""

import json
import logging
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from peewee import IntegrityError, Model, OperationalError

from frigate.const import RECORD_DIR
from frigate.models import Previews, Recordings
from frigate.util.builtin import clear_and_unlink

logger = logging.getLogger(__name__)

PENDING_FILE = os.path.join(RECORD_DIR, ".pending_entries.jsonl")

# rows stored per statement and per call, so that a long backlog does not hold
# up the caller, which other processes wait for
BATCH_SIZE = 200

# entries kept in memory while the archive disk cannot take them either
MAX_HELD_LINES = 2000

# rewrite the file without its finished part once that part is this large
COMPACT_BYTES = 16 * 2**20

TABLES: dict[str, type[Model]] = {"recordings": Recordings, "previews": Previews}


# Set while recover.py has not looked through the whole archive, or found one that
# may belong to another system. Until then a file without an entry may be a sound
# recording that is about to get one, so nobody may delete it as an orphan
archive_unsearched = threading.Event()


class PendingEntries:
    """The waiting entries. All methods are safe to call from any thread."""

    def __init__(self, path: str = PENDING_FILE) -> None:
        self.path = path
        self._lock = threading.RLock()
        # everything before this position is stored or deleted. It is not kept
        # over a restart: entries that are already stored are skipped then
        self._offset = 0
        # lines the archive disk refused
        self._held: list[bytes] = []
        # one message per outage, not one per file
        self._failing = False

    def insert(self, table: str, rows: list[dict[str, Any]]) -> bool:
        """Store rows, or keep them for later. Returns whether they are stored."""
        if not rows:
            return True

        try:
            _insert(table, rows)
            return True
        except OperationalError as e:
            level = logging.DEBUG if self._failing else logging.ERROR
            self._failing = True
            logger.log(
                level, "Unable to store %s %s, trying again: %s", len(rows), table, e
            )

        lines = [
            json.dumps({"table": table, "row": row}).encode() + b"\n" for row in rows
        ]

        with self._lock:
            self._write_or_hold(lines)

        return False

    def is_empty(self) -> bool:
        """Whether no entry waits."""
        with self._lock:
            size = self._size()

            if size < self._offset:
                # the archive disk was exchanged or is missing
                self._offset = 0

            return not self._held and size <= self._offset

    def store(self) -> bool:
        """Try to store one batch. Returns whether progress was made."""
        with self._lock:
            if self.is_empty():
                return False

            lines, end = self._read_batch()
            from_file = bool(lines)

            if not from_file:
                lines = self._held[:BATCH_SIZE]

            entries = [e for e in map(_parse, lines) if e is not None]

            try:
                for table in TABLES:
                    rows = [r for t, r in entries if t == table and _file_exists(r)]
                    if rows:
                        _insert(table, rows)
            except (OperationalError, OSError) as e:
                logger.debug("Entries of video files still wait: %s", e)
                self._write_or_hold([])
                return False

            if from_file:
                self._advance(end)
            else:
                del self._held[: len(lines)]

            if self.is_empty():
                self._failing = False
                logger.info("The entries of all video files are stored again")

            return True

    def store_all(self) -> bool:
        """Store everything that waits. Returns whether nothing waits any more."""
        while self.store():
            pass

        return self.is_empty()

    def paths(self) -> set[str]:
        """The video files whose entries wait."""
        with self._lock:
            entries = [_parse(line) for line in (*self._lines(), *self._held)]

        return {row["path"] for _, row in filter(None, entries)}

    def delete_oldest(
        self, size_mb: float, deleted: list[dict[str, Any]] | None = None
    ) -> float:
        """Delete the oldest waiting recordings to free space. Returns the MB freed.

        The entries of the deleted recordings are added to `deleted`.

        Needed when the archive disk fills up while the settings disk is still
        full: the recordings the database knows are gone by then.
        """
        freed = 0.0

        with self._lock:
            if self.is_empty():
                return freed

            position = self._offset

            for line in self._lines():
                if freed >= size_mb:
                    break

                entry = _parse(line)

                if entry is not None:
                    try:
                        clear_and_unlink(Path(entry[1]["path"]), missing_ok=False)
                        freed += entry[1].get("segment_size") or 0

                        if deleted is not None and entry[0] == "recordings":
                            deleted.append(entry[1])
                    except FileNotFoundError:
                        pass
                    except OSError as e:
                        logger.error("Unable to delete a waiting recording: %s", e)
                        break

                position += len(line)

            self._advance(position)

        return freed

    def _size(self) -> int:
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def _lines(self) -> Iterator[bytes]:
        try:
            with open(self.path, "rb") as f:
                f.seek(self._offset)
                yield from f
        except OSError:
            return

    def _read_batch(self) -> tuple[list[bytes], int]:
        """Return the next lines of the file and the position after them."""
        lines: list[bytes] = []

        for line in self._lines():
            lines.append(line)

            if len(lines) == BATCH_SIZE:
                break

        return lines, self._offset + sum(map(len, lines))

    def _advance(self, position: int) -> None:
        self._offset = position
        size = self._size()

        try:
            if position >= size:
                os.unlink(self.path)
                self._offset = 0
            elif position > COMPACT_BYTES and position > size / 2:
                self._compact()
        except OSError as e:
            # the finished part is skipped, now and after a restart
            logger.warning("Unable to shorten %s: %s", self.path, e)

    def _compact(self) -> None:
        temporary = f"{self.path}.new"

        with open(temporary, "wb", opener=_private) as f:
            f.writelines(self._lines())
            f.flush()
            os.fsync(f.fileno())

        os.replace(temporary, self.path)
        self._offset = 0

    def _write_or_hold(self, lines: list[bytes]) -> None:
        """Append lines and those held before, or hold them in memory."""
        self._held.extend(lines)

        if not self._held:
            return

        try:
            self._append(b"".join(self._held))
            self._held.clear()
        except OSError as e:
            logger.error("Unable to write %s: %s", self.path, e)

        # both disks are full: a file nobody can find helps no one
        while len(self._held) > MAX_HELD_LINES:
            entry = _parse(self._held.pop(0))

            if entry is not None:
                logger.error("No space for the entry of %s, deleting it", entry[1])
                Path(entry[1]["path"]).unlink(missing_ok=True)

    def _append(self, data: bytes) -> None:
        with open(self.path, "ab+", opener=_private) as f:
            size = f.seek(0, os.SEEK_END)

            if size:
                # a power cut can leave half a line
                f.seek(size - 1)
                if f.read(1) != b"\n":
                    data = b"\n" + data

            try:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            except OSError:
                os.truncate(self.path, size)
                raise


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def _parse(line: bytes) -> tuple[str, dict[str, Any]] | None:
    try:
        entry = json.loads(line)
        table, row = entry["table"], entry["row"]
    except (ValueError, KeyError, TypeError):
        if line.strip():
            logger.warning("Skipping a damaged line in %s", PENDING_FILE)
        return None

    if table not in TABLES or not isinstance(row, dict) or "path" not in row:
        return None

    return table, row


def _file_exists(row: dict[str, Any]) -> bool:
    """Whether the file of an entry is there; an unreadable disk raises."""
    try:
        os.stat(row["path"])
    except FileNotFoundError:
        return False

    return True


def _insert(table: str, rows: list[dict[str, Any]]) -> None:
    model = TABLES[table]

    try:
        model.insert_many(rows).execute()
        return
    except IntegrityError:
        logger.warning("Batch insert into %s failed, inserting rows singly", table)

    for row in rows:
        try:
            model.insert(row).execute()
        except IntegrityError:
            logger.warning("Skipping a file that is already stored: %s", row["path"])


# used by the main process, the only one that writes these tables
pending_entries = PendingEntries()


def pending_paths() -> set[str]:
    """The video files that have no entry in the database yet, but will get one."""
    return pending_entries.paths()
