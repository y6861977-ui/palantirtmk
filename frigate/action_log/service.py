"""The action log of the running program (design sections 4 and 5).

ActionLog stores entries. This class decides what happens when that does not
work, without any change for the callers:

* An entry that must exist before something happens is stored at once, or the
  append raises and the action does not happen.
* Every other entry (views, sign-ins, refusals, finishes) goes through the
  memory. A writer thread stores it, normally within milliseconds, and the
  caller waits for that only a moment. A slow, locked, or broken log therefore
  never holds up a view.
* The writer keeps trying and reopens the file without a restart. The first
  entry after an outage is `log.gap`: how long it lasted, how many entries
  waited in memory, how many were lost, and what was refused.

What is in memory is lost when the program is killed. The checkpoint file
carries the numbers, so the next start can say how much that was.

A second thread does the work that nobody waits for: the checkpoint, the
reserve, the daily check, and the notices.
"""

import asyncio
import logging
import os
import sqlite3
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, tzinfo
from typing import Any

from frigate.action_log.catalogue import CATALOGUE, MILD, STRICT
from frigate.action_log.check import CheckResult, IntegrityChecker
from frigate.action_log.checkpoint import Checkpoint, CheckpointFile
from frigate.action_log.reserve import RESERVE_NAME, Reserve
from frigate.action_log.storage import (
    BUSY_TIMEOUT_SECONDS,
    INTEGRITY_ACTION,
    ActionLog,
    ActionLogCause,
    ActionLogEntry,
    ActionLogError,
    ActionLogWriteError,
    NewActionLogEntry,
    _cause_of,
    _uri,
    add_to_details,
    clean_camera_name,
)
from frigate.util.ownership import get_runtime_ids

logger = logging.getLogger(__name__)

GAP_ACTION = "log.gap"
CHECK_ACTION = "log.check"
CHECKPOINT_ACTION = "log.checkpoint"

# entries kept in memory (design section 5); views leave room for the rest, so
# a flood of views cannot push out sign-ins and refusals
MEMORY_LIMIT = 5000
VIEW_LIMIT = 4000
# of these for failed sign-ins and refusals without a name: anybody can cause
# them, from as many addresses as they like
STRANGER_LIMIT = 500

# how long a view waits to see its entry stored while the log is healthy
CONFIRM_SECONDS = 0.1
RETRY_SECONDS = (1, 2, 5, 10, 20, 30)
# causes that only a person can fix; opening checks the whole file each time
SLOW_RETRY_SECONDS = 300
SLOW_CAUSES = frozenset(
    {
        ActionLogCause.FOREIGN,
        ActionLogCause.ALTERED,
        ActionLogCause.NEWER_VERSION,
        ActionLogCause.DAMAGED,
    }
)
# after a failure other strict actions are refused at once for this long
REFUSE_SECONDS = 2

# how long a write waits when another program has locked the file. Nothing in
# this program locks it for longer than one write takes, see section 5 of the
# design; whoever has to wait gets an answer after this time
LOCK_WAIT_SECONDS = 3
# the same for a strict action while the log is known to be locked
RETRY_WAIT_SECONDS = 0.5

KEEPER_SECONDS = 5
CHECKPOINT_SECONDS = 60
# a short hiccup is not worth a warning
NOTICE_AFTER_SECONDS = 10
NOTICE_REPEAT_SECONDS = 60

CHECK_HOUR = 3
CHECK_RETRY_SECONDS = 3600
# leave the first minutes after a start to the cameras
CHECK_START_DELAY_SECONDS = 300

_LOST_GROUPS_IN_DETAILS = 20

_STRICT_ACTIONS = frozenset(
    spec.action for spec in CATALOGUE.values() if spec.type == STRICT
)
_MILD_ACTIONS = (
    frozenset(
        spec.action
        for spec in CATALOGUE.values()
        if spec.type == MILD and spec.special is None
    )
    - _STRICT_ACTIONS
) | {
    "auth.login",
    "auth.login_failed",
    "auth.logout",
    "log.view",
}


def may_wait(entry: NewActionLogEntry) -> bool:
    """Tell whether an entry may be stored later than the action happens.

    Only for entries that do not give permission for anything: what is over,
    what was refused, and what must go on without the log. Everything unknown
    has to be stored first.
    """
    if entry.phase == "finish" or entry.result == "denied":
        return True
    if entry.actor_kind == "system" or entry.via == "mqtt":
        return True
    if entry.action.startswith("view."):
        return True
    if entry.phase != "single":
        return False
    # with a request id it follows a start entry that gave the permission,
    # like the camera entries of a settings change
    return entry.request_id is not None or entry.action in _MILD_ACTIONS


def _memory_share(entry: NewActionLogEntry) -> str:
    """Which part of the memory an entry takes, so none can fill all of it."""
    if entry.action.startswith("view."):
        return "views"
    if entry.action == "auth.login_failed" or (
        entry.result == "denied" and entry.actor is None
    ):
        return "strangers"
    return "others"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _system_entry(
    action: str, result: str, details: dict[str, Any]
) -> NewActionLogEntry:
    return NewActionLogEntry(
        ts_ms=_now_ms(),
        actor_kind="system",
        via="system",
        action=action,
        phase="single",
        result=result,
        details=details,
    )


class _Waiting:
    """An entry in memory, and who wants to know when it is stored."""

    def __init__(self, entry: NewActionLogEntry) -> None:
        self.entry = entry
        self.stored: ActionLogEntry | None = None
        self.done = threading.Event()
        self.on_done: Callable[[], object] | None = None

    def finish(self, stored: ActionLogEntry) -> None:
        self.stored = stored
        self.done.set()
        if self.on_done is not None:
            try:
                self.on_done()
            except RuntimeError:
                # the event loop of the caller is closed
                pass

    def answer(self) -> ActionLogEntry:
        """The stored entry, or the same without a number (seq 0)."""
        return self.stored or ActionLogEntry(**vars(self.entry))


@dataclass
class _Outage:
    """A time in which entries could not be stored."""

    cause: ActionLogCause
    since_ms: int = field(default_factory=_now_ms)
    started: float = field(default_factory=time.monotonic)
    causes: set[str] = field(default_factory=set)
    failures: int = 0
    refused: Counter[str] = field(default_factory=Counter)
    lost: int = 0
    lost_from_ms: int | None = None
    lost_to_ms: int | None = None
    lost_by: Counter[tuple[str | None, str, str | None]] = field(
        default_factory=Counter
    )

    def lose(self, entry: NewActionLogEntry) -> None:
        self.lost += 1
        self.lost_from_ms = self.lost_from_ms or entry.ts_ms
        self.lost_to_ms = entry.ts_ms
        key = (entry.actor or entry.actor_kind, entry.action, entry.camera)
        # the counts must not become a second unlimited memory
        if key in self.lost_by or len(self.lost_by) < 1000:
            self.lost_by[key] += 1

    def details(self, waited: int, memory_limit: int) -> dict[str, Any]:
        details: dict[str, Any] = {
            "reason": "outage",
            "from_ms": self.since_ms,
            "to_ms": _now_ms(),
            # the clock can be changed meanwhile, this cannot
            "duration_s": round(time.monotonic() - self.started, 1),
            "causes": sorted(self.causes),
            "kept_in_memory": waited,
            "memory_limit": memory_limit,
            "lost": self.lost,
        }
        if self.lost:
            details["lost_from_ms"] = self.lost_from_ms
            details["lost_to_ms"] = self.lost_to_ms
            details["lost_by"] = [
                [*key, count]
                for key, count in self.lost_by.most_common(_LOST_GROUPS_IN_DETAILS)
            ]
            # say so when the list above does not hold all of them
            details["lost_by_is_complete"] = self.lost == sum(
                count for *_, count in details["lost_by"]
            )
        if self.refused:
            details["refused"] = dict(self.refused.most_common(30))
        return details


@dataclass
class _Recorded:
    """Which part of the counts of an outage its entry in the log has."""

    lost: int = 0
    refused: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True)
class LogHealth:
    """What cannot be read from the log file itself."""

    outage_since_ms: int | None
    outage_cause: str | None
    waiting_entries: int
    lost_entries: int
    memory_limit: int
    checkpoint_ok: bool
    reserve_bytes: int
    reserve_size: int


class ActionLogService(ActionLog):
    """An ActionLog that survives outages. One instance, in the main process."""

    def __init__(
        self,
        db_path: str | None = None,
        checkpoint_path: str | None = None,
        *,
        reserve: Reserve | None = None,
        timezone: Callable[[], tzinfo] = lambda: UTC,
        camera_name: Callable[[str], str | None] = lambda camera: None,
        memory_limit: int = MEMORY_LIMIT,
        view_limit: int = VIEW_LIMIT,
        stranger_limit: int = STRANGER_LIMIT,
    ) -> None:
        super().__init__(db_path)
        self.checker = IntegrityChecker(on_finish=self._check_finished)
        self._timezone = timezone
        self._camera_name = camera_name
        self._memory_limit = memory_limit
        self._shares = {
            "views": view_limit,
            "strangers": stranger_limit,
            "others": memory_limit,
        }
        # places taken by each share
        self._held: Counter[str] = Counter()
        self._checkpoint = CheckpointFile(checkpoint_path)
        self._found_checkpoint: Checkpoint | None = None
        self._checkpoint_state = "missing"
        self._reserve = reserve or Reserve(
            os.path.join(os.path.dirname(self._db_path), RESERVE_NAME)
        )

        # guards everything below; never held while something is written
        self._state = threading.Condition()
        self._pending: deque[_Waiting] = deque()
        self._outage: _Outage | None = None
        self._last_failure = float("-inf")
        self._next_try = 0.0
        self._tries = 0
        self._quick = True
        self._stopping = False
        self._events: list[tuple[str, dict[str, Any]]] = []

        # one writer at a time; guards the following ones
        self._write_lock = threading.Lock()
        self._wait: float = LOCK_WAIT_SECONDS
        self._opening: list[NewActionLogEntry] | None = None
        self._known_head: tuple[int, str] | None = None
        self._file_id: tuple[int, int] | None = None
        self._loss_found: dict[str, Any] | None = None

        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = time.monotonic()
        self._checkpoint_due = 0.0
        self._checkpoint_written: tuple[int, int, int] | None = None
        self._checkpoint_ok = True
        self._daily_try = float("-inf")
        # None: a notice of the last run may still be there
        self._not_writing_noticed: bool | None = None
        self._low_space_noticed: bool | None = None
        self._notice_time = float("-inf")

    # Starting and stopping

    def begin(self) -> "ActionLogService":
        """Open the log and start the writer. Never raises."""
        self._found_checkpoint, self._checkpoint_state = self._checkpoint.read()
        try:
            with self._lock:
                self._attach()
        except ActionLogError as err:
            self._mark_unavailable(err)
            logger.error("The action log is not available (%s): %s", err.cause, err)
            with self._state:
                self._outage = _Outage(err.cause, causes={str(err.cause)})
        else:
            self._seed_last_check()

        self._start_thread(self._write_loop, "action_log_writer")
        return self

    def begin_upkeep(self) -> None:
        """Start the second thread, once notices can be shown."""
        self._start_thread(self._keep_loop, "action_log_keeper")

    def _start_thread(self, target: Callable[[], None], name: str) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        self._threads.append(thread)
        thread.start()

    def close(self) -> None:
        """Store what is in memory, write the checkpoint, and close the log."""
        with self._state:
            if self._stopping:
                return
            self._stopping = True
            self._state.notify_all()
        self._stop_event.set()
        for thread in self._threads:
            thread.join(timeout=2 * BUSY_TIMEOUT_SECONDS)

        try:
            if self._pending or self._outage:
                self._write([], final=True)
        except ActionLogError as err:
            logger.error(
                "%d action log entries are lost at this stop: %s",
                len(self._pending),
                err,
            )
        self._write_checkpoint(stopped=True)
        super().close()

    def _attach(self) -> None:
        super()._attach()
        self._own_files()
        try:
            stat = os.stat(self._db_path)
            self._file_id = (stat.st_dev, stat.st_ino)
        except OSError:
            self._file_id = None

        # a new log that replaced a damaged or missing one says so itself
        assert self._conn is not None
        try:
            newest = self._conn.execute(
                "SELECT seq, action FROM action_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        except sqlite3.Error:
            newest = None
        if newest == (1, INTEGRITY_ACTION):
            self._loss_found = {"reason": "damaged"}

    def _own_files(self) -> None:
        """Give the folder to the user the services run as after a root start."""
        ids = get_runtime_ids()
        if ids is None:
            return
        folder = os.path.dirname(self._db_path)
        try:
            paths = [folder, *(entry.path for entry in os.scandir(folder))]
        except OSError as err:
            logger.warning("Unable to read the action log folder: %s", err)
            return
        for path in paths:
            try:
                stat = os.lstat(path)
                if (stat.st_uid, stat.st_gid) != ids:
                    os.chown(path, *ids, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError as err:
                logger.warning("Unable to set ownership of %s: %s", path, err)

    # Appending

    @property
    def writable(self) -> bool:
        """False during an outage, also when the file itself is open."""
        with self._state:
            return self.available and self._outage is None

    def append(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """Store an entry, or take it into memory when it may wait.

        An entry that may wait comes back with seq 0 when it is not stored
        yet. For every other entry ActionLogWriteError means: do not do it.
        """
        entry = self._named(entry)
        if not may_wait(entry):
            return self._write([entry])[0]
        item, quick = self._remember(entry)
        if quick and not item.done.wait(CONFIRM_SECONDS):
            self._quick = False
        return item.answer()

    async def append_async(self, entry: NewActionLogEntry) -> ActionLogEntry:
        """The same without blocking the event loop or using a thread to wait."""
        if not may_wait(entry):
            return await asyncio.to_thread(self.append, entry)

        entry = self._named(entry)
        loop = asyncio.get_running_loop()
        stored = asyncio.Event()
        item, quick = self._remember(
            entry, lambda: loop.call_soon_threadsafe(stored.set)
        )
        if quick:
            try:
                await asyncio.wait_for(stored.wait(), CONFIRM_SECONDS)
            except TimeoutError:
                self._quick = False
        return item.answer()

    def append_batch(self, entries: list[NewActionLogEntry]) -> list[ActionLogEntry]:
        """Store several entries together; all of them wait only if all may."""
        entries = [self._named(entry) for entry in entries]
        if not entries or not all(may_wait(entry) for entry in entries):
            return self._write(entries)
        # all or none: the caller repeats the others after an invalid one
        for entry in entries:
            self._validate(entry)
        return [self._remember(entry)[0].answer() for entry in entries]

    async def append_batch_async(
        self, entries: list[NewActionLogEntry]
    ) -> list[ActionLogEntry]:
        """The same without blocking the event loop.

        Entries that may wait never need a thread: all threads can be busy
        with strict entries that wait for a locked log.
        """
        if len(entries) == 1:
            return [await self.append_async(entries[0])]
        if entries and all(may_wait(entry) for entry in entries):
            return self.append_batch(entries)
        return await asyncio.to_thread(self.append_batch, entries)

    def _named(self, entry: NewActionLogEntry) -> NewActionLogEntry:
        """Add what the cameras are called at this moment, beside their ids.

        A camera can be renamed or removed later, and the id alone often says
        nothing to a person. The name never costs anything else of the entry.
        """
        details = entry.details or {}
        added: dict[str, Any] = {}
        name = self._camera_name(entry.camera) if entry.camera else None
        if name and "camera_name" not in details:
            added["camera_name"] = clean_camera_name(name)
        cameras = details.get("cameras")
        if isinstance(cameras, list) and "camera_names" not in details:
            names = {
                camera: clean_camera_name(name)
                for camera in cameras
                if isinstance(camera, str) and (name := self._camera_name(camera))
            }
            if names:
                added["camera_names"] = names
        if not added:
            return entry
        named = add_to_details(details, added)
        return entry if named is details else replace(entry, details=named)

    def _remember(
        self, entry: NewActionLogEntry, on_done: Callable[[], object] | None = None
    ) -> tuple[_Waiting, bool]:
        """Put an entry into memory. Returns it and whether waiting makes sense."""
        # wrong types are errors of the caller, found before anything waits
        self._validate(entry)
        item = _Waiting(entry)
        item.on_done = on_done
        share = _memory_share(entry)
        with self._state:
            if self._stopping:
                raise ActionLogWriteError(
                    "The action log is closed", ActionLogCause.CLOSED
                )
            if (
                len(self._pending) >= self._memory_limit
                or self._held[share] >= self._shares[share]
            ):
                if self._outage is None:
                    # slower than what comes in, although nothing failed
                    self._outage = _Outage(ActionLogCause.LOCKED, causes={"slow"})
                self._outage.lose(entry)
                return item, False
            self._pending.append(item)
            self._held[share] += 1
            self._state.notify_all()
            return item, self._quick and self._outage is None

    # Writing

    def _lock_wait(self) -> float:
        return min(BUSY_TIMEOUT_SECONDS, self._wait)

    def _wait_for_turn(self) -> bool:
        """Take the write lock, unless the one who has it finds an outage."""
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._write_lock.acquire(timeout=0.05):
                with self._state:
                    if self._outage is None:
                        return True
                self._write_lock.release()
                return False
            with self._state:
                if self._outage is not None:
                    return False
        return False

    def _write(
        self, entries: list[NewActionLogEntry], final: bool = False
    ) -> list[ActionLogEntry]:
        """Store what waits in memory and then the given entries, all or none."""
        with self._state:
            outage = self._outage
            if (
                entries
                and outage is not None
                and time.monotonic() - self._last_failure < REFUSE_SECONDS
            ):
                self._count_refused(outage, entries)
                raise ActionLogWriteError(
                    "The action log cannot be written, tried a moment ago",
                    outage.cause,
                )
            if self._stopping and not final:
                raise ActionLogWriteError(
                    "The action log is closed", ActionLogCause.CLOSED
                )

        # one caller tries at a time during an outage: waiting ones would take
        # all the threads that answer requests, also those of views
        has_turn = (
            bool(entries)
            and outage is not None
            and self._write_lock.acquire(blocking=False)
        )
        if entries and not has_turn:
            with self._state:
                if outage is not None and self._outage is not None:
                    self._count_refused(self._outage, entries)
                    raise ActionLogWriteError(
                        "The action log cannot be written, trying right now",
                        self._outage.cause,
                    )
            # there is no outage, or it has just ended
            outage = None
            if not self._wait_for_turn():
                with self._state:
                    outage = self._outage
                    if outage is not None:
                        self._count_refused(outage, entries)
                if outage is not None:
                    raise ActionLogWriteError(
                        "The action log cannot be written, it failed just now",
                        outage.cause,
                    )
                err = ActionLogWriteError(
                    "Timed out waiting for the action log", ActionLogCause.LOCKED
                )
                self._failed(err, entries)
                raise err
        elif not entries and not self._write_lock.acquire(timeout=BUSY_TIMEOUT_SECONDS):
            err = ActionLogWriteError(
                "Timed out waiting for the action log", ActionLogCause.LOCKED
            )
            self._failed(err, entries)
            raise err
        try:
            started = time.monotonic()
            self._wait = (
                RETRY_WAIT_SECONDS
                if entries and outage is not None
                else LOCK_WAIT_SECONDS
            )
            self._check_file()
            opening = self._opening_entries()
            with self._state:
                waiting = list(self._pending)
                outage = self._outage
            recorded = _Recorded()

            def describe_outage() -> NewActionLogEntry:
                # what was lost or refused until now is in the entry; the rest
                # goes into the next one
                assert outage is not None
                with self._state:
                    recorded.lost = outage.lost
                    recorded.refused = outage.refused.copy()
                    return _system_entry(
                        GAP_ACTION,
                        "error" if outage.lost else "ok",
                        outage.details(len(waiting), self._memory_limit),
                    )

            gap = [describe_outage()] if outage is not None else []
            batch = [*opening, *gap, *(item.entry for item in waiting), *entries]
            if not batch:
                return []

            # others are refused while this one waits for the file
            stored = self._store_with_reserve(
                batch, (len(opening), describe_outage) if gap else None
            )
            self._opening = []
            self._known_head = (stored[-1].seq, stored[-1].hash)
            loss, self._loss_found = self._loss_found, None
            before = len(opening) + len(gap)
            self._succeeded(
                waiting,
                stored[before : before + len(waiting)],
                outage,
                recorded,
                quick=time.monotonic() - started < CONFIRM_SECONDS,
            )
            if loss is not None:
                self._add_event(
                    "action_log_changed", {"reason": str(loss.get("reason"))}
                )
            if recorded.lost:
                self._add_event("action_log_entries_lost", {"count": recorded.lost})
            return stored[len(stored) - len(entries) :]
        except ActionLogError as err:
            self._failed(err, entries)
            raise
        finally:
            self._write_lock.release()

    def _store_with_reserve(
        self,
        batch: list[NewActionLogEntry],
        renew: tuple[int, Callable[[], NewActionLogEntry]] | None,
    ) -> list[ActionLogEntry]:
        while True:
            try:
                return self._store(batch, self._known_head, renew)
            except ActionLogWriteError as err:
                if err.cause is not ActionLogCause.NO_SPACE:
                    raise
                if not self._reserve.release():
                    raise

    def _find_loss(  # type: ignore[override]
        self,
        conn: sqlite3.Connection,
        head_seq: int,
        known_head: tuple[int, str] | None,
    ) -> dict[str, Any] | None:
        loss = ActionLog._find_loss(conn, head_seq, known_head)
        if loss is not None:
            self._loss_found = loss
        return loss

    def _check_file(self) -> None:
        """Reopen when the path leads to another file than the open one.

        SQLite would go on writing into the removed file without any error.
        """
        if self._file_id is None or not self.available:
            return
        try:
            stat = os.stat(self._db_path)
        except FileNotFoundError:
            pass
        except OSError:
            return
        else:
            if (stat.st_dev, stat.st_ino) == self._file_id:
                return
        logger.error("The action log file was removed or replaced while in use")
        self.reopen()

    def _succeeded(
        self,
        waiting: list[_Waiting],
        stored: list[ActionLogEntry],
        outage: _Outage | None,
        recorded: _Recorded,
        quick: bool,
    ) -> None:
        with self._state:
            for item in waiting:
                self._pending.popleft()
                self._held[_memory_share(item.entry)] -= 1
            if outage is not None:
                logger.info("The action log can be written again")
                lost = outage.lost - recorded.lost
                refused = outage.refused - recorded.refused
                self._outage = None
                if lost or refused:
                    # lost or refused while the others were being stored
                    self._outage = _Outage(
                        outage.cause, causes={"slow"}, refused=refused
                    )
                    self._outage.lost = lost
                    if lost:
                        self._outage.lost_from_ms = outage.lost_to_ms
                        self._outage.lost_to_ms = outage.lost_to_ms
                    self._next_try = 0.0
                    self._state.notify_all()
            self._tries = 0
            self._last_failure = float("-inf")
            self._quick = quick
        for item, entry in zip(waiting, stored):
            item.finish(entry)

    def _failed(self, err: ActionLogError, entries: list[NewActionLogEntry]) -> None:
        with self._state:
            if self._outage is None:
                self._outage = _Outage(err.cause)
                logger.error(
                    "The action log cannot be written (%s): %s", err.cause, err
                )
            self._outage.cause = err.cause
            self._outage.causes.add(str(err.cause))
            self._outage.failures += 1
            self._count_refused(self._outage, entries)
            self._last_failure = time.monotonic()
            self._quick = False
            self.last_write_error = str(err)
            self._state.notify_all()

    @staticmethod
    def _count_refused(outage: _Outage, entries: list[NewActionLogEntry]) -> None:
        outage.refused.update(entry.action for entry in entries if not may_wait(entry))

    def _write_loop(self) -> None:
        while True:
            with self._state:
                while not self._stopping:
                    now = time.monotonic()
                    if self._outage is None:
                        if self._pending or self._opening is None:
                            break
                        self._state.wait()
                    elif now >= self._next_try:
                        break
                    else:
                        self._state.wait(self._next_try - now)
                if self._stopping:
                    return
                outage = self._outage
            try:
                if outage is not None:
                    self._recover(outage.cause)
                self._write([])
            except ActionLogError:
                self._plan_retry()
            except Exception:
                logger.exception("The action log writer failed")
                self._plan_retry()

    def _plan_retry(self) -> None:
        with self._state:
            cause = self._outage.cause if self._outage else None
            delay = RETRY_SECONDS[min(self._tries, len(RETRY_SECONDS) - 1)]
            if cause in SLOW_CAUSES and self._tries >= len(RETRY_SECONDS):
                delay = SLOW_RETRY_SECONDS
            self._tries += 1
            self._next_try = time.monotonic() + delay
            if self._outage is None:
                self._outage = _Outage(ActionLogCause.UNKNOWN, causes={"unknown"})

    def _recover(self, cause: ActionLogCause) -> None:
        """Open the file again unless the open one can still be used."""
        waits = (ActionLogCause.LOCKED, ActionLogCause.NO_SPACE)
        if self.available and cause in waits:
            return
        self.reopen()
        if (
            not self.available
            and self.cause is ActionLogCause.NO_SPACE
            and self._reserve.release()
        ):
            self.reopen()

    # Checkpoint

    def _opening_entries(self) -> list[NewActionLogEntry]:
        """Compare with the checkpoint, once, before anything is written."""
        if self._opening is not None or not self.available:
            return self._opening or []

        checkpoint, state = self._found_checkpoint, self._checkpoint_state
        known = self._has_checkpoint_entry()
        entries: list[NewActionLogEntry] = []

        if checkpoint is not None:
            if checkpoint.seq and self._known_head is None:
                self._known_head = (checkpoint.seq, checkpoint.hash)
            if checkpoint.waiting or checkpoint.lost:
                entries.append(
                    _system_entry(
                        GAP_ACTION,
                        "error",
                        {
                            "reason": "stopped_during_outage",
                            "from_ms": checkpoint.since_ms,
                            "counted_ms": checkpoint.written_ms,
                            "lost": checkpoint.waiting + checkpoint.lost,
                            # after a crash there can be some more
                            "lost_is_exact": checkpoint.stopped,
                            "memory_limit": self._memory_limit,
                        },
                    )
                )
                self._add_event(
                    "action_log_entries_lost",
                    {"count": checkpoint.waiting + checkpoint.lost},
                )
            if not known:
                entries.append(
                    _system_entry(CHECKPOINT_ACTION, "ok", {"reason": "created"})
                )
        elif known:
            entries.append(_system_entry(CHECKPOINT_ACTION, "error", {"reason": state}))
            self._add_event("action_log_checkpoint_missing", {})
        elif self._checkpoint.write(self._current_checkpoint()):
            entries.append(
                _system_entry(CHECKPOINT_ACTION, "ok", {"reason": "created"})
            )

        self._opening = entries
        return entries

    def _has_checkpoint_entry(self) -> bool:
        found = self._read(
            "SELECT 1 FROM action_log WHERE action = ? LIMIT 1", (CHECKPOINT_ACTION,)
        )
        return bool(found)

    def _read(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...] | None:
        """Return the first row, read beside the writing connection."""
        try:
            conn = sqlite3.connect(
                _uri(self._db_path, "ro"), uri=True, timeout=BUSY_TIMEOUT_SECONDS
            )
            try:
                row: tuple[Any, ...] | None = conn.execute(sql, params).fetchone()
                return row
            finally:
                conn.close()
        except sqlite3.Error as err:
            raise ActionLogError(
                f"Unable to read the action log: {err}", _cause_of(err, self._db_path)
            ) from err

    def _current_checkpoint(self, stopped: bool = False) -> Checkpoint:
        with self._state:
            seq, entry_hash = self._known_head or (0, "")
            outage = self._outage
            current = Checkpoint(
                seq=seq,
                hash=entry_hash,
                waiting=len(self._pending) if outage or stopped else 0,
                lost=outage.lost if outage else 0,
                since_ms=outage.since_ms if outage else None,
                stopped=stopped,
            )
            found = self._found_checkpoint
            if self._opening is None and found is not None:
                # never opened in this run: keep what is not recorded yet
                current = replace(
                    current,
                    seq=found.seq,
                    hash=found.hash,
                    lost=current.lost + found.lost + found.waiting,
                    since_ms=found.since_ms or current.since_ms,
                    stopped=stopped and (found.stopped or not found.lost),
                )
            return current

    def _write_checkpoint(self, stopped: bool = False) -> None:
        if self._opening is None and self._found_checkpoint is None:
            # a new file would hide that the old one is gone
            return
        checkpoint = self._current_checkpoint(stopped)
        content = (checkpoint.seq, checkpoint.waiting, checkpoint.lost)
        if content == self._checkpoint_written and not stopped:
            return
        self._checkpoint_ok = self._checkpoint.write(checkpoint)
        if self._checkpoint_ok:
            self._checkpoint_written = content

    # Upkeep

    def _keep_loop(self) -> None:
        while not self._stop_event.wait(KEEPER_SECONDS):
            for step in (
                self._keep_checkpoint,
                self._keep_reserve,
                self._keep_check,
                self._keep_notices,
            ):
                try:
                    step()
                except Exception:
                    logger.exception("Upkeep of the action log failed")

    def _keep_checkpoint(self) -> None:
        now = time.monotonic()
        # during an outage the counts are all that would survive a crash
        if self._outage is None and now < self._checkpoint_due:
            return
        self._checkpoint_due = now + CHECKPOINT_SECONDS
        if self._outage is None and not self._head_is_stored():
            # the entry makes the writer compare, and record the loss before it
            self.append(
                _system_entry(CHECKPOINT_ACTION, "error", {"reason": "log_changed"})
            )
            return
        self._write_checkpoint()

    def _head_is_stored(self) -> bool:
        """Look for the last known entry in the file the path leads to."""
        known = self._known_head
        if known is None or not self.available:
            return True
        try:
            row = self._read("SELECT hash FROM action_log WHERE seq = ?", (known[0],))
        except ActionLogError as err:
            # not readable is not the same as gone
            logger.error("%s", err)
            return True
        return row is not None and row[0] == known[1]

    def _keep_reserve(self) -> None:
        if self._outage is None and self.available and not self._pending:
            self._reserve.grow()
            self._own_files()

    def _keep_check(self) -> None:
        """Check the whole log once a day, at night where the system stands."""
        now = time.monotonic()
        if (
            not self.available
            or self._outage is not None
            or now - self._started < CHECK_START_DELAY_SECONDS
            or now - self._daily_try < CHECK_RETRY_SECONDS
            or not self._check_is_due(datetime.now(self._timezone()))
        ):
            return
        self._daily_try = now
        self.checker.start(self._db_path)

    def _check_is_due(self, now: datetime) -> bool:
        today = now.replace(hour=CHECK_HOUR, minute=0, second=0, microsecond=0)
        if now < today:
            return False
        _, last = self.checker.state()
        if last is None or last.status == "error":
            return True
        # a result from the future was written with a wrong clock
        return not (
            today.timestamp() * 1000 <= last.checked_ms <= now.timestamp() * 1000
        )

    def _check_finished(self, result: CheckResult) -> None:
        try:
            self.append(
                _system_entry(
                    CHECK_ACTION,
                    "ok" if result.status == "intact" else "error",
                    asdict(result),
                )
            )
        except ActionLogError as err:
            logger.error("Unable to record the action log check: %s", err)
        if result.status == "tampered":
            self._add_event("action_log_changed", {"reason": "tampered"})

    def _seed_last_check(self) -> None:
        """Take the last result from the log, so a restart does not lose it."""
        try:
            row = self._read(
                "SELECT details FROM action_log WHERE action = ? "
                "ORDER BY +seq DESC LIMIT 1",
                (CHECK_ACTION,),
            )
        except ActionLogError as err:
            logger.error("%s", err)
            return
        if row is not None:
            self.checker.seed(row[0])

    # Notices

    def _add_event(self, kind: str, params: dict[str, Any]) -> None:
        with self._state:
            self._events.append((kind, params))

    def _keep_notices(self) -> None:
        # imported late: the registry needs the database models
        from frigate.notices import raise_notice, resolve_notice

        now = time.monotonic()
        with self._state:
            events, self._events = self._events, []
            outage = self._outage
        for kind, params in events:
            raise_notice(kind, params=params)

        repeat = now - self._notice_time >= NOTICE_REPEAT_SECONDS
        if outage is not None:
            # repeated: with a full disk the notice itself may not be stored
            if repeat and now - outage.started >= NOTICE_AFTER_SECONDS:
                self._not_writing_noticed = True
                raise_notice(
                    "action_log_not_writing", params={"cause": str(outage.cause)}
                )
        elif self._not_writing_noticed is not False:
            self._not_writing_noticed = False
            resolve_notice("action_log_not_writing")

        if self._reserve.used:
            if repeat:
                self._low_space_noticed = True
                raise_notice("action_log_low_space")
            if self._reserve.current() >= self._reserve.size:
                self._reserve.used = False
        elif (
            self._low_space_noticed is not False
            and self._reserve.current() >= self._reserve.size
        ):
            self._low_space_noticed = False
            resolve_notice("action_log_low_space")

        if repeat:
            self._notice_time = now

    def health(self) -> LogHealth:
        """Return what the status screen cannot learn from the file."""
        with self._state:
            outage = self._outage
            return LogHealth(
                outage_since_ms=outage.since_ms if outage else None,
                outage_cause=str(outage.cause) if outage else None,
                waiting_entries=len(self._pending),
                lost_entries=outage.lost if outage else 0,
                memory_limit=self._memory_limit,
                checkpoint_ok=self._checkpoint_ok,
                reserve_bytes=self._reserve.current(),
                reserve_size=self._reserve.size,
            )
