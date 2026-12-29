"""In-memory grouping, so frequent requests do not flood the action log.

Nothing here is stored: after a restart every group starts again, which
writes an extra entry at worst and never hides one.
"""

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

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


@dataclass
class _Group:
    started: float
    last_seen: float


class ViewGrouping:
    """Decides which requests of a frequent action write an entry.

    A group is identified by a key the caller builds: person, address, action,
    camera, result, and for denials the refused resource. The rules (design
    section 2):

    * Start: the first request of a key starts a group. begin() returns True
      and the caller writes one entry at once, so a crash cannot hide it.
    * Extension: every later request of the group moves its last-seen time.
      begin() returns False and nothing is written.
    * End by silence: a request that comes more than GROUP_WINDOW_SECONDS
      after the previous one starts a new group.
    * End by age: a request that comes more than GROUP_MAX_AGE_SECONDS after
      the start of the group starts a new one, even without any silence. The
      age then counts from that request, so a monitor that refreshes all day
      writes about one entry per hour and camera.
    * Failed write: the group is reserved before the entry is written, so
      parallel first requests write one entry. When the write fails, the
      caller calls cancel() and the next request tries again.
    * Memory: at most GROUP_LIMIT groups are kept. Above that the group
      without requests for the longest time is dropped, which can cost an
      extra entry but never hides one.

    Groups end lazily, on the next request of the same key: there is no timer
    and no callback at the end. Part 4, which writes `finish` entries for the
    archive, has to add both the request count and a sweep over ended groups.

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
        # ordered by last request, the longest silent group first
        self._groups: OrderedDict[tuple, _Group] = OrderedDict()

    def begin(self, key: tuple) -> bool:
        """Count a request; True means the caller must write the entry."""
        now = time.monotonic()
        with self._lock:
            group = self._groups.get(key)
            if (
                group is not None
                and now - group.last_seen <= self._window
                and now - group.started <= self._max_age
            ):
                group.last_seen = now
                self._groups.move_to_end(key)
                return False

            self._groups[key] = _Group(started=now, last_seen=now)
            self._groups.move_to_end(key)
            while len(self._groups) > self._limit:
                self._groups.popitem(last=False)
            return True

    def cancel(self, key: tuple) -> None:
        """Forget the group: its entry could not be written."""
        with self._lock:
            self._groups.pop(key, None)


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
