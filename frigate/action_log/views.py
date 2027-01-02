"""Viewing in the action log: never waited for, never refused.

Viewing is the only action of a system for watching video that nobody may
hold up. So a view does not write its entry itself. It counts in its group
(see ViewGrouping) and hands the entry to one background thread, which writes
in the order the requests came. The same thread looks for ended groups and
writes the `finish` they are owed, without waiting for a new request.

Each entry is handed to the log exactly once. Keeping entries while the log
is broken is the task of the log, not of this module: when it refuses a first
entry, the group is dropped, so the next request of the same kind tries again.
"""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from frigate.action_log import (
    ActionLogEntryError,
    ActionLogError,
    NewActionLogEntry,
)
from frigate.action_log.grouping import Group, Span, ViewGrouping, whole_hours

logger = logging.getLogger(__name__)

# how often ended groups are looked for
SWEEP_SECONDS = 30
# entries on their way to the log; more only wait when it does not answer
PENDING_LIMIT = 5000
BATCH_SIZE = 100
# how long the shutdown waits for the last entries
CLOSE_SECONDS = 10


@dataclass(frozen=True)
class _First:
    """The first entry of a group, on its way to the log."""

    key: tuple
    span: Span | None
    entry: NewActionLogEntry


class ViewRecorder:
    """Writes the entries of viewing groups in the background.

    The thread exists only while it has something to do: an entry to write or
    a running group that needs a `finish`. All methods can be called from any
    thread, and record() neither waits for the log nor raises because of it.

    Args:
        get_log: Returns the log, looked up for every write.
        grouping: The groups to count in, shared with the other callers.
    """

    def __init__(self, get_log: Callable[[], Any], grouping: ViewGrouping) -> None:
        self._get_log = get_log
        self._grouping = grouping
        self._state = threading.Condition()
        self._pending: deque[_First] = deque()
        self._thread: threading.Thread | None = None
        self._writing = False
        self._sweep_now = False
        self._stopping = False
        self._failing = False

    def record(self, entry: NewActionLogEntry, *, resource: str | None = None) -> None:
        """Count a request and have its entry written if it is the first.

        Args:
            entry: The entry of this request. With the phase `start` the group
                gets a `finish`, and its video range becomes whole hours.
            resource: Tells groups apart that share all else: what was refused,
                or which folder tree was listed.
        """
        span = None
        if (
            entry.action == "view.archive"
            and entry.range_start is not None
            and entry.range_end is not None
        ):
            span = whole_hours(entry.range_start, entry.range_end)
            entry = replace(entry, range_start=span[0], range_end=span[1])

        key = group_key(entry, resource)
        if not self._grouping.begin(key, entry=entry, span=span):
            return

        with self._state:
            if len(self._pending) < PENDING_LIMIT:
                self._pending.append(_First(key, span, entry))
                self._run()
                return
        # the log has not answered for thousands of entries: try again with
        # the next request instead of filling the memory
        self._grouping.cancel(key, span, entry)

    def watch(self, entry: NewActionLogEntry) -> None:
        """Look after a group whose `start` the caller has written itself."""
        ended = self._grouping.started(entry)
        with self._state:
            # it ended before its start was stored, for example at the shutdown
            self._sweep_now = self._sweep_now or ended
            self._run()

    def flush(self, timeout: float = CLOSE_SECONDS) -> bool:
        """Write everything due by now; False when the log took too long."""
        with self._state:
            self._sweep_now = True
            self._run()
            return self._state.wait_for(
                lambda: not (self._pending or self._writing or self._sweep_now),
                timeout,
            )

    def close(self, timeout: float = CLOSE_SECONDS) -> None:
        """End all groups and write what is due, for the shutdown.

        A request that comes later starts the thread again.
        """
        self._grouping.close_all()
        if not self.flush(timeout):
            logger.error("The action log did not take the last views in time")
        with self._state:
            thread = self._thread
            self._stopping = True
            self._state.notify_all()
        if thread is not None:
            thread.join(0.5)

    def _run(self) -> None:
        """Wake the thread, or start it. The caller holds the lock."""
        self._stopping = False
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name="action_log_views", daemon=True
            )
            self._thread.start()
        self._state.notify_all()

    def _loop(self) -> None:
        while True:
            with self._state:
                self._state.wait_for(
                    lambda: self._pending or self._sweep_now or self._stopping,
                    SWEEP_SECONDS,
                )
                batch = [
                    self._pending.popleft()
                    for _ in range(min(BATCH_SIZE, len(self._pending)))
                ]
                if not batch and (self._stopping or not self._grouping.finishes_due):
                    self._sweep_now = False
                    self._thread = None
                    self._state.notify_all()
                    return
                self._writing = True

            swept = False
            try:
                self._write_first(batch)
                # first entries go first; the grouping keeps back the finish of
                # those that still wait
                if len(batch) < BATCH_SIZE:
                    self._write_finishes(self._grouping.take_ended())
                    swept = True
            except Exception:  # noqa: BLE001
                # this thread must survive whatever a log can raise
                logger.exception("Unable to write the action log entries of views")
                swept = True
            finally:
                with self._state:
                    self._writing = False
                    if swept and not self._pending:
                        self._sweep_now = False
                    self._state.notify_all()

    def _write_first(self, batch: list[_First]) -> None:
        for item, stored in zip(
            batch, self._append([item.entry for item in batch]), strict=True
        ):
            if stored:
                self._grouping.started(item.entry)
            else:
                self._grouping.cancel(item.key, item.span, item.entry)

    def _write_finishes(self, groups: list[Group]) -> None:
        now_ms = int(time.time() * 1000)
        entries = [
            finish_entry(group, now_ms) for group in groups if group.entry is not None
        ]
        for index in range(0, len(entries), BATCH_SIZE):
            self._append(entries[index : index + BATCH_SIZE])

    def _append(self, entries: list[NewActionLogEntry]) -> list[bool]:
        """Hand entries to the log; tell for each whether it took it."""
        if not entries:
            return []
        try:
            self._get_log().append_batch(entries)
        except ActionLogEntryError as err:
            if len(entries) > 1:
                # one entry the log cannot store must not take others with it
                return [self._append([entry])[0] for entry in entries]
            logger.error("Invalid action log entry of a view: %s", err)
            return [False]
        except ActionLogError as err:
            # once per outage: every picture on a page would repeat it
            log = logger.debug if self._failing else logger.error
            log("Unable to write action log entry: %s", err)
            self._failing = True
            return [False] * len(entries)
        self._failing = False
        return [True] * len(entries)


def group_key(entry: NewActionLogEntry, resource: str | None = None) -> tuple:
    """The group an entry belongs to: person, address, kind of view, camera."""
    person = entry.actor if entry.actor_kind == "user" else None
    # one denial per person whatever the address, one view per address
    address = None if person and entry.result == "denied" else entry.ip
    kind = None
    if entry.action == "view.live":
        # a camera that comes back gets a new entry
        details = entry.details or {}
        kind = (details.get("kind"), details.get("no_signal", False))
    return (
        entry.actor_kind,
        person,
        address,
        entry.action,
        kind,
        resource,
        entry.camera,
        entry.result,
    )


def finish_entry(group: Group, now_ms: int) -> NewActionLogEntry:
    """What a group came to: requests, files, and the time of the last one."""
    assert group.entry is not None
    details: dict[str, Any] = {
        "requests": group.requests,
        "last_request_ms": group.last_request_ms,
    }
    if group.files:
        details["files"] = len(group.files)
    return replace(group.entry, ts_ms=now_ms, phase="finish", details=details)
