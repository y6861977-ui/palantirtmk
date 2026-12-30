"""Keeps the long running loops alive when one step of them fails."""

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from multiprocessing.synchronize import Event as MpEvent

# an error that comes back at once must not take a whole CPU core
ERROR_PAUSE_SECONDS = 0.02
# the same error is written to the log at most this often
REPEAT_SECONDS = 60


class LoopGuard:
    """Runs the steps of a loop, and goes on after one that fails.

    The first error of a step is logged with its traceback. While it keeps
    failing, it is logged once a minute with the number of failures.
    """

    def __init__(
        self,
        logger: logging.Logger,
        stop_event: MpEvent | threading.Event,
        pause: float = ERROR_PAUSE_SECONDS,
    ) -> None:
        self._logger = logger
        self._stop_event = stop_event
        self._pause = pause
        # time of the last message and failures since then, for each error
        self._reported: dict[tuple[str, type[Exception]], tuple[float, int]] = {}

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Log an error of the block instead of letting it end the loop."""
        try:
            yield
        except Exception as err:
            self._report(name, err)
            if self._pause:
                self._stop_event.wait(self._pause)

    def _report(self, name: str, err: Exception) -> None:
        key = (name, type(err))
        now = time.monotonic()
        reported = self._reported.get(key)

        if reported is not None and now - reported[0] < REPEAT_SECONDS:
            self._reported[key] = (reported[0], reported[1] + 1)
            return

        failures = 1 if reported is None else reported[1] + 1
        self._reported[key] = (now, 0)
        self._logger.error(
            "Error in %s, going on (failures: %d)", name, failures, exc_info=err
        )
