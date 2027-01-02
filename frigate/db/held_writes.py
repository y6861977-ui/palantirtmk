"""Keep database writes in memory until the database accepts them again."""

import logging
import threading
from collections.abc import Callable, Hashable
from typing import Any

from peewee import IntegrityError, OperationalError, PeeweeException

logger = logging.getLogger(__name__)

# a write is a few KB, so this stays below about 50 MB
MAX_HELD_WRITES = 5000


class HeldWrites:
    """Runs writes in order and repeats those the database could not take.

    A full settings disk refuses every write for as long as it is full. The
    writes wait in memory only, so a restart in that time loses them.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self._writes: dict[Hashable, Callable[[], Any]] = {}
        self._failing = False
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._writes)

    def run(self, key: Hashable, write: Callable[[], Any]) -> bool:
        """Run a write now or keep it. Returns whether it is stored.

        Args:
            key: A newer write with the same key replaces one that still waits,
                so it must contain everything the older one did
            write: Executes the statement and waits for its result
        """
        with self._lock:
            self._writes.pop(key, None)
            self._writes[key] = write

            if len(self._writes) > MAX_HELD_WRITES:
                self._writes.pop(next(iter(self._writes)))
                logger.error("Too many unsaved %s, the oldest one is lost", self.name)

            return self._run_waiting()

    def retry(self) -> bool:
        """Repeat the waiting writes. Returns whether none is left."""
        with self._lock:
            return self._run_waiting()

    def _run_waiting(self) -> bool:
        while self._writes:
            key = next(iter(self._writes))

            try:
                self._writes[key]()
            except OperationalError as e:
                if not self._failing:
                    logger.error("Unable to save %s, trying again: %s", self.name, e)
                    self._failing = True

                return False
            except IntegrityError as e:
                logger.warning("Skipping one of the %s: %s", self.name, e)
            except PeeweeException:
                # this one can never be stored and must not hold up the others
                logger.exception("Unable to save one of the %s", self.name)

            del self._writes[key]

        if self._failing:
            logger.info("Saved all waiting %s", self.name)
            self._failing = False

        return True
