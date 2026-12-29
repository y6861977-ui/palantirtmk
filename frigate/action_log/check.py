"""Integrity check of the action log in a process of its own.

Walking the hash chain is pure computation: about ten seconds for a million
entries. In a thread it would slow down the web server and everything else in
the main process, so it runs as `python3 -m frigate.action_log.check <file>`
with a low priority. It reads through a read-only connection, so entries can be
written meanwhile, and it never repairs or replaces a file.
"""

import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from frigate.action_log.storage import BUSY_TIMEOUT_SECONDS, ActionLog, _uri

logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SECONDS = 3600
# a finished check is repeated when it is older than this
CHECK_MAX_AGE_SECONDS = 24 * 3600
# a check that could not be done is tried again sooner
ERROR_MAX_AGE_SECONDS = 600
# a check on request is not repeated sooner than this
REQUEST_MIN_AGE_SECONDS = 30

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class CheckResult:
    """Outcome of one check; the fields follow VerificationResult."""

    status: str
    checked_ms: int
    duration_ms: int
    checked_entries: int = 0
    head_seq: int | None = None
    head_hash: str | None = None
    broken_seq: int | None = None
    tail_truncated: bool = False


class IntegrityChecker:
    """Runs one check at a time and remembers the last result."""

    def __init__(self, on_finish: Callable[[CheckResult], None] | None = None) -> None:
        self._on_finish = on_finish
        self._lock = threading.Lock()
        self._running_since_ms: int | None = None
        self._last: CheckResult | None = None

    def state(self) -> tuple[int | None, CheckResult | None]:
        """Return since when a check is running, and the last result."""
        with self._lock:
            return self._running_since_ms, self._last

    def start_if_due(
        self, db_path: str, head_seq: int | None, requested: bool = False
    ) -> None:
        """Start a check in the background when there is a reason to.

        Args:
            db_path: The log file.
            head_seq: Newest number now. A smaller one than in the last result
                means that this is not the checked log any more.
            requested: Someone asked for a new check.
        """
        now = int(time.time() * 1000)
        with self._lock:
            if self._running_since_ms is not None:
                return
            last = self._last
            if last is not None and (last.head_seq or 0) <= (head_seq or 0):
                if requested:
                    max_age = REQUEST_MIN_AGE_SECONDS
                elif last.status == "error":
                    max_age = ERROR_MAX_AGE_SECONDS
                else:
                    max_age = CHECK_MAX_AGE_SECONDS
                # abs: a clock that was set back must not stop the checks
                if abs(now - last.checked_ms) < max_age * 1000:
                    return
        self.start(db_path)

    def seed(self, details: str | None) -> None:
        """Take over a result that an earlier run stored as JSON."""
        try:
            result = CheckResult(**json.loads(details or ""))
        except (TypeError, ValueError):
            return
        if type(result.checked_ms) is not int or not isinstance(result.status, str):
            return
        with self._lock:
            if self._last is None:
                self._last = result

    def start(self, db_path: str) -> None:
        """Start a check in the background unless one is running."""
        now = int(time.time() * 1000)
        with self._lock:
            if self._running_since_ms is not None:
                return
            self._running_since_ms = now

        try:
            threading.Thread(
                target=self._run,
                args=(db_path, now),
                name="action_log_check",
                daemon=True,
            ).start()
        except RuntimeError as err:
            logger.error("Unable to start the action log check: %s", err)
            self._finish(CheckResult(status="error", checked_ms=now, duration_ms=0))

    def _finish(self, result: CheckResult) -> None:
        with self._lock:
            self._last = result
            self._running_since_ms = None
        if self._on_finish is not None:
            self._on_finish(result)

    def _run(self, db_path: str, started_ms: int) -> None:
        started = time.monotonic()
        answer: dict = {"status": "error"}
        try:
            process = subprocess.run(
                [sys.executable, "-m", "frigate.action_log.check", db_path],
                cwd=_PACKAGE_ROOT,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=CHECK_TIMEOUT_SECONDS,
                check=True,
            )
            answer = json.loads(process.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as err:
            logger.error("The action log check did not finish: %s", err)

        result = CheckResult(
            checked_ms=started_ms,
            duration_ms=int((time.monotonic() - started) * 1000),
            **answer,
        )
        if result.status != "intact":
            logger.error("The action log check ended with status %s", result.status)
        self._finish(result)


def check_file(db_path: str) -> dict:
    """Walk the hash chain of a file; the answer can be written as JSON."""
    try:
        conn = sqlite3.connect(
            _uri(db_path, "ro"),
            uri=True,
            timeout=BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
        )
        try:
            # one snapshot, so new entries cannot look like damage
            conn.execute("BEGIN DEFERRED")
            result = ActionLog(db_path)._walk_chain(conn)
        finally:
            conn.close()
    except Exception as err:
        print(f"Unable to check the action log: {err}", file=sys.stderr)
        return {"status": "error"}

    return {
        "status": result.status,
        "checked_entries": result.checked_entries,
        "head_seq": result.head_seq,
        "head_hash": result.head_hash,
        "broken_seq": result.broken_seq,
        "tail_truncated": result.tail_truncated,
    }


if __name__ == "__main__":
    os.nice(10)
    print(json.dumps(check_file(sys.argv[1])))
