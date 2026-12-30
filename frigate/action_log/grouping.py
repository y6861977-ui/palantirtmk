"""In-memory grouping, so frequent requests do not flood the action log.

Nothing here is stored: after a restart every group starts again, which
writes an extra entry at worst and never hides one.
"""

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from frigate.action_log import NewActionLogEntry
from frigate.action_log.storage import INT64_MAX, INT64_MIN

# a group ends after this much silence (design section 2)
GROUP_WINDOW_SECONDS = 600
# or after this much total age, even without silence (design section 2)
GROUP_MAX_AGE_SECONDS = 3600
# groups kept in memory at the same time
GROUP_LIMIT = 10000
# the first failures per address in a window are logged one by one, after that
# there is one summary entry and one with the final count (design section 1.3)
FAILED_LOGIN_WINDOW_SECONDS = 600
FAILED_LOGIN_INDIVIDUAL_LIMIT = 5

HOUR_MS = 3_600_000

# milliseconds since the epoch, both ends on a whole hour
Span = tuple[int, int]


def whole_hours(start_ms: int, end_ms: int) -> Span:
    """Round a video range outward to whole hours (design section 2)."""
    start, end = min(start_ms, end_ms), max(start_ms, end_ms)
    first = start // HOUR_MS * HOUR_MS
    last = max(-(-end // HOUR_MS) * HOUR_MS, first + HOUR_MS)
    return max(first, INT64_MIN), min(last, INT64_MAX)


@dataclass
class Group:
    """Requests that share one entry.

    Attributes:
        entry: The `start` entry when a `finish` is due at the end, else None.
        requests: How many requests came.
        last_request_ms: Wall-clock time of the last one.
        files: The different files that were handed out.
        waiting: The `start` entry is not in the log yet.
    """

    started: float
    last_seen: float
    entry: NewActionLogEntry | None = None
    requests: int = 1
    last_request_ms: int = 0
    files: set[str] = field(default_factory=set)
    waiting: bool = False


class ViewGrouping:
    """Decides which requests of a frequent action write an entry.

    A group is identified by a key the caller builds: person, address, action,
    camera, result, and for denials the refused resource. The rules (design
    section 2):

    * Start: the first request of a key starts a group. begin() returns True
      and the caller writes one entry at once, so a crash cannot hide it.
    * Extension: every later request of the group moves its last-seen time
      and is counted. begin() returns False and nothing is written.
    * End by silence: a request that comes more than GROUP_WINDOW_SECONDS
      after the previous one starts a new group.
    * End by age: a request that comes more than GROUP_MAX_AGE_SECONDS after
      the start of the group starts a new one, even without any silence. The
      age then counts from that request, so a monitor that refreshes all day
      writes about one entry per hour and camera.
    * Range: a request for archive video also has a span of whole hours. It
      belongs to a running group whose span covers it. Otherwise it starts a
      group of its own, and the other one goes on: jumping between two hours
      writes two entries, not one per jump.
    * Finish: a group whose entry has the phase `start` is owed a `finish`.
      take_ended() hands over such groups once they ended, for whatever
      reason, without a new request. close_all() ends the running ones.
    * Order: the caller calls started() once the `start` entry is in the log.
      Until then take_ended() keeps the group back, so that no `finish` can
      come before its `start`, however early the group ends.
    * Failed write: the group is reserved before the entry is written, so
      parallel first requests write one entry. When the write fails, the
      caller calls cancel() and the next request tries again.
    * Memory: at most GROUP_LIMIT groups are kept. Above that the group
      without requests for the longest time ends early, which can cost an
      extra entry but never hides one.

    All methods can be called from any thread.
    """

    def __init__(
        self,
        window_seconds: float = GROUP_WINDOW_SECONDS,
        max_age_seconds: float = GROUP_MAX_AGE_SECONDS,
        limit: int = GROUP_LIMIT,
    ) -> None:
        self._window = window_seconds
        self._max_age = max_age_seconds
        self._limit = limit
        self._lock = threading.Lock()
        # by key and span, ordered by last request, the longest silent first
        self._groups: OrderedDict[tuple[tuple, Span | None], Group] = OrderedDict()
        # the spans of the running groups of a key
        self._spans: dict[tuple, list[Span | None]] = {}
        # ended, with a finish due
        self._ended: list[Group] = []
        # by the identity of a `start` entry that is on its way to the log
        self._waiting: dict[int, Group] = {}
        # running, with a finish due
        self._open_finishes = 0

    def begin(
        self,
        key: tuple,
        *,
        entry: NewActionLogEntry | None = None,
        span: Span | None = None,
        file: str | None = None,
    ) -> bool:
        """Count a request; True means the caller must write the entry.

        Args:
            entry: The entry this request would write.
            span: The hours of archive video it asks for.
            file: The file it gets.
        """
        now = time.monotonic()
        with self._lock:
            for known in list(self._spans.get(key, ())):
                group = self._groups[key, known]
                if self._is_over(group, now):
                    self._end(key, known)
                elif self._covers(known, span):
                    group.last_seen = now
                    self._groups.move_to_end((key, known))
                    self._count(group, entry, file)
                    group.requests += 1
                    return False

            group = Group(started=now, last_seen=now)
            if entry is not None and entry.phase == "start":
                group.entry = entry
                group.waiting = True
                self._waiting[id(entry)] = group
                self._open_finishes += 1
            self._count(group, entry, file)
            self._groups[key, span] = group
            self._spans.setdefault(key, []).append(span)
            while len(self._groups) > self._limit:
                self._end(*next(iter(self._groups)))
            return True

    def started(self, entry: NewActionLogEntry) -> bool:
        """The `start` entry is in the log. True if the group ended meanwhile."""
        with self._lock:
            group = self._waiting.pop(id(entry), None)
            if group is None:
                return False
            group.waiting = False
            return any(ended is group for ended in self._ended)

    def cancel(
        self,
        key: tuple,
        span: Span | None = None,
        entry: NewActionLogEntry | None = None,
    ) -> None:
        """Forget the group: its entry could not be written.

        Args:
            entry: The entry, so that the right group is found when it ended
                meanwhile and another one took its place.
        """
        with self._lock:
            running = self._groups.get((key, span))
            group = self._waiting.get(id(entry)) if entry is not None else None
            if group is not None and group is not running:
                del self._waiting[id(entry)]
                self._ended = [ended for ended in self._ended if ended is not group]
            elif running is not None:
                self._remove(key, span)
                self._waiting.pop(id(running.entry), None)

    def end(self, key: tuple, span: Span | None = None) -> None:
        """End the group now; its finish is due if it has a start."""
        with self._lock:
            if (key, span) in self._groups:
                self._end(key, span)

    def close_all(self) -> None:
        """End every group."""
        with self._lock:
            for key, span in list(self._groups):
                self._end(key, span)

    def take_ended(self) -> list[Group]:
        """End the groups whose time is over; return those owed a finish now."""
        now = time.monotonic()
        with self._lock:
            for (key, span), group in list(self._groups.items()):
                if self._is_over(group, now):
                    self._end(key, span)
            ready = [group for group in self._ended if not group.waiting]
            self._ended = [group for group in self._ended if group.waiting]
            return ready

    @property
    def finishes_due(self) -> int:
        """How many groups will still need a finish."""
        with self._lock:
            return self._open_finishes + len(self._ended)

    def __len__(self) -> int:
        with self._lock:
            return len(self._groups)

    def _is_over(self, group: Group, now: float) -> bool:
        return (
            now - group.last_seen > self._window or now - group.started > self._max_age
        )

    @staticmethod
    def _covers(known: Span | None, asked: Span | None) -> bool:
        if known is None or asked is None:
            return known is asked
        return known[0] <= asked[0] and asked[1] <= known[1]

    @staticmethod
    def _count(group: Group, entry: NewActionLogEntry | None, file: str | None) -> None:
        if entry is not None:
            group.last_request_ms = entry.ts_ms
        if file is not None:
            group.files.add(file)

    def _end(self, key: tuple, span: Span | None) -> None:
        group = self._remove(key, span)
        if group.entry is not None:
            self._ended.append(group)
            # nobody collected them for a long time: do not grow without limit
            del self._ended[: -self._limit]

    def _remove(self, key: tuple, span: Span | None) -> Group:
        group = self._groups.pop((key, span))
        spans = self._spans[key]
        spans.remove(span)
        if not spans:
            del self._spans[key]
        if group.entry is not None:
            self._open_finishes -= 1
        return group


@dataclass
class _FailedLogins:
    started: float
    count: int = 0


class FailedLoginGrouping:
    """Counts failed sign-ins per address (design section 1.3).

    The window of an address starts with its first failure. Failures up to
    FAILED_LOGIN_INDIVIDUAL_LIMIT are logged one by one, the next one writes a
    summary, later ones only count. When the window ends, the final count is
    due, also if nobody tries again: close_expired() is called with every API
    request and close_all() at shutdown.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._windows: dict[str, _FailedLogins] = {}

    def record(self, ip: str) -> int | None:
        """Count a failure of an open window.

        Returns the attempts so far when the failure must be logged, None
        when it is only counted. Call close_expired() first.
        """
        with self._lock:
            window = self._windows.setdefault(ip, _FailedLogins(time.monotonic()))
            window.count += 1
            if window.count <= FAILED_LOGIN_INDIVIDUAL_LIMIT + 1:
                return window.count
            return None

    def close_expired(self) -> list[tuple[str, int]]:
        """Remove ended windows; return the (address, count) still to log."""
        now = time.monotonic()
        with self._lock:
            # windows are inserted in order of their start and never moved
            ended = []
            for ip, window in self._windows.items():
                if now - window.started <= FAILED_LOGIN_WINDOW_SECONDS:
                    break
                ended.append(ip)
            return self._close(ended)

    def close_all(self) -> list[tuple[str, int]]:
        """Remove every window; return the (address, count) still to log."""
        with self._lock:
            return self._close(list(self._windows))

    def _close(self, addresses: list[str]) -> list[tuple[str, int]]:
        due = []
        for ip in addresses:
            count = self._windows.pop(ip).count
            # up to the first summary the log already has the exact number
            if count > FAILED_LOGIN_INDIVIDUAL_LIMIT + 1:
                due.append((ip, count))
        return due
