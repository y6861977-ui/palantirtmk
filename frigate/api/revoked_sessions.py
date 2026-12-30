"""A small file of its own for sign-outs, beside the database.

On a completely full disk the database cannot store anything, and it does not
say so. A sign-out would then be forgotten at the next restart, and a copied
cookie would work again. This file takes all its space at once, while there is
some, and is only written in place after that.

A file system that never writes in place (btrfs, ZFS) can still refuse it.
"""

import logging
import os
import threading
import time
from hashlib import sha256

from frigate.const import CONFIG_DIR
from frigate.util.ownership import get_runtime_ids

logger = logging.getLogger(__name__)

REVOKED_SESSIONS_PATH = os.path.join(CONFIG_DIR, ".revoked_sessions")

# a power cut can only damage the slot that is being written, and its checksum
# shows that
SLOT_BYTES = 128
SLOTS = 2048


class RevokedSessionsFile:
    """Session ids and when their last token ends. Never raises."""

    def __init__(self, path: str = REVOKED_SESSIONS_PATH, slots: int = SLOTS) -> None:
        self.path = path
        self._slots = slots
        self._lock = threading.Lock()
        # what is in each used slot
        self._used: dict[int, tuple[str, int]] = {}

    def open(self) -> dict[str, int]:
        """Take the space and return the sign-outs that still matter."""
        now = int(time.time())
        size = self._slots * SLOT_BYTES
        with self._lock:
            try:
                fd = self._open_file(os.O_CREAT)
                try:
                    self._secure(fd, size)
                    raw = os.pread(fd, size, 0)
                    if len(raw) < size:
                        # written, not only declared, so the space is ours
                        self._write(fd, b"\n" * (size - len(raw)), len(raw))
                finally:
                    os.close(fd)
            except OSError as err:
                logger.warning("Unable to prepare %s: %s", self.path, err)
                raw = b""
            for slot in range(len(raw) // SLOT_BYTES):
                found = self._parse(raw[slot * SLOT_BYTES : (slot + 1) * SLOT_BYTES])
                if found is not None and found[1] > now:
                    self._used[slot] = found
            return dict(self._used.values())

    def add(self, sid: str, ends_at: int) -> bool:
        """Store a sign-out durably. Returns False when that failed."""
        payload = f"{ends_at} {sid}".encode()
        raw = sha256(payload).hexdigest()[:32].encode() + b" " + payload
        if len(raw) >= SLOT_BYTES:
            logger.warning("Unable to store a sign-out, its session id is too long")
            return False
        with self._lock:
            slot = self._slot_for(sid)
            try:
                fd = self._open_file()
                try:
                    self._write(
                        fd, raw.ljust(SLOT_BYTES - 1) + b"\n", slot * SLOT_BYTES
                    )
                finally:
                    os.close(fd)
            except OSError as err:
                logger.warning("Unable to write %s: %s", self.path, err)
                return False
            self._used[slot] = (sid, ends_at)
            return True

    def _slot_for(self, sid: str) -> int:
        """The slot of the session, a free one, or the one that ends first."""
        now = int(time.time())
        free = None
        for slot in range(self._slots):
            used = self._used.get(slot)
            if used is not None and used[0] == sid:
                return slot
            if free is None and (used is None or used[1] <= now):
                free = slot
        if free is not None:
            return free
        # the database normally has it as well
        return min(self._used, key=lambda slot: self._used[slot][1])

    def _open_file(self, flags: int = 0) -> int:
        # a link planted here must not redirect the write
        return os.open(
            self.path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | flags, 0o600
        )

    def _secure(self, fd: int, size: int) -> None:
        """Bring an existing file to its owner, mode, and size.

        A failure must not cost the sign-outs in it.
        """
        ids = get_runtime_ids()
        try:
            # before the change of owner, which can take away the right to it
            os.fchmod(fd, 0o600)
            if ids is not None:
                os.fchown(fd, *ids)
            if os.fstat(fd).st_size > size:
                os.ftruncate(fd, size)
        except OSError as err:
            logger.warning("Unable to secure %s: %s", self.path, err)

    @staticmethod
    def _write(fd: int, data: bytes, offset: int) -> None:
        while data:
            written = os.pwrite(fd, data, offset)
            data = data[written:]
            offset += written
        os.fsync(fd)

    @staticmethod
    def _parse(raw: bytes) -> tuple[str, int] | None:
        digest, _, payload = raw.strip().partition(b" ")
        if digest.decode("ascii", "replace") != sha256(payload).hexdigest()[:32]:
            return None
        ends_at, _, sid = payload.decode("utf-8", "replace").partition(" ")
        return (sid, int(ends_at)) if ends_at.isdigit() and sid else None
