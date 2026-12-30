"""Disk space set aside for the action log (design section 5).

The file is filled with random data, so neither a sparse file nor a compressing
filesystem makes it smaller than it looks. When the disk is full it is given
back in small steps: another program that writes at the same moment can then
take one step, but not the whole reserve.
"""

import logging
import os
import shutil
import threading

logger = logging.getLogger(__name__)

RESERVE_NAME = "reserve.bin"
RESERVE_BYTES = 64 * 1024 * 1024
STEP_BYTES = 4 * 1024 * 1024
# the reserve grows only while this much stays free for everything else
KEEP_FREE_BYTES = 256 * 1024 * 1024


class Reserve:
    """A file that can be made smaller when the log needs space."""

    def __init__(
        self,
        path: str,
        size: int = RESERVE_BYTES,
        step: int = STEP_BYTES,
        keep_free: int = KEEP_FREE_BYTES,
    ) -> None:
        self.path = path
        self.size = size
        self._step = step
        self._keep_free = keep_free
        self._lock = threading.Lock()
        # set when space was given back, for the warning
        self.used = False

    def current(self) -> int:
        """Return how many bytes are set aside now."""
        try:
            return os.lstat(self.path).st_size
        except OSError:
            return 0

    def release(self) -> bool:
        """Give one step back to the disk. Returns False when nothing is left."""
        with self._lock:
            try:
                fd = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW)
            except OSError:
                return False
            try:
                left = os.fstat(fd).st_size
                if left == 0:
                    return False
                left = max(0, left - self._step)
                os.ftruncate(fd, left)
                os.fsync(fd)
            except OSError as err:
                logger.error("Unable to use the action log reserve: %s", err)
                return False
            finally:
                os.close(fd)
        self.used = True
        logger.warning(
            "The disk is full, the action log took space from its reserve, "
            "%d MB are left",
            left // (1024 * 1024),
        )
        return True

    def grow(self) -> bool:
        """Add one step if there is room. Returns True when the file is full."""
        with self._lock:
            current = self.current()
            if current >= self.size:
                return True
            step = min(self._step, self.size - current)
            try:
                folder = os.path.dirname(self.path)
                if shutil.disk_usage(folder).free - step < self._keep_free:
                    return False
                fd = os.open(
                    self.path,
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
                    0o600,
                )
                try:
                    view = memoryview(os.urandom(step))
                    while view:
                        view = view[os.write(fd, view) :]
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError as err:
                logger.warning("Unable to extend the action log reserve: %s", err)
                return False
            return self.current() >= self.size
