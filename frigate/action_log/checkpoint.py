"""Checkpoint of the action log, kept outside its folder (design section 4).

The hash chain cannot show that the newest entries, or the whole file, were
replaced by an older copy. The checkpoint can: it holds the number and the hash
of an entry that was in the log, on the recordings volume. It does not protect
against someone who changes both files.

The file has two slots that are written in turn, in place and with a checksum.
A power cut while writing therefore leaves the older slot, and a full disk does
not matter because no new space is needed.
"""

import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Any

from frigate.const import BASE_DIR
from frigate.util.ownership import get_runtime_ids

logger = logging.getLogger(__name__)

CHECKPOINT_NAME = ".action_log_head"

_SLOT_BYTES = 512
_SLOT_OFFSETS = (0, 4096)
_HASH = re.compile(r"[0-9a-f]{64}")
# far more than any log can hold; a bigger number was not written by this code
_MAX_SEQ = 10**12


def default_checkpoint_path() -> str:
    """Return the default path, on the recordings volume."""
    return os.path.join(BASE_DIR, CHECKPOINT_NAME)


@dataclass(frozen=True)
class Checkpoint:
    """What the program knew about its log at some moment.

    Attributes:
        seq: Number of an entry that was stored, 0 for an empty log.
        hash: Hash of that entry.
        written_ms: When this was written.
        waiting: Entries that were only in memory then.
        lost: Entries that did not fit into the memory any more.
        since_ms: Since when the log could not be written, if so.
        stopped: Written at an orderly stop, so the counts are exact.
    """

    seq: int = 0
    hash: str = ""
    written_ms: int = 0
    waiting: int = 0
    lost: int = 0
    since_ms: int | None = None
    stopped: bool = False


def _valid(data: dict[str, Any]) -> Checkpoint | None:
    try:
        checkpoint = Checkpoint(**data)
    except TypeError:
        return None
    numbers = (checkpoint.seq, checkpoint.written_ms, checkpoint.waiting)
    if any(type(number) is not int or number < 0 for number in numbers):
        return None
    if type(checkpoint.lost) is not int or checkpoint.seq > _MAX_SEQ:
        return None
    if checkpoint.seq and not (
        isinstance(checkpoint.hash, str) and _HASH.fullmatch(checkpoint.hash)
    ):
        return None
    return checkpoint


class CheckpointFile:
    """Reads and writes the checkpoint. Never raises."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or default_checkpoint_path()
        self._turn = 0

    def read(self) -> tuple[Checkpoint | None, str]:
        """Return the newest valid checkpoint and "ok", "missing" or "unreadable"."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None, "missing"
        except OSError as err:
            logger.error("Unable to read the action log checkpoint: %s", err)
            return None, "unreadable"

        newest: Checkpoint | None = None
        try:
            for offset in _SLOT_OFFSETS:
                found = self._parse(os.pread(fd, _SLOT_BYTES, offset))
                if found is not None and found[0] >= self._turn:
                    self._turn, newest = found
        except OSError as err:
            logger.error("Unable to read the action log checkpoint: %s", err)
        finally:
            os.close(fd)
        return newest, "ok" if newest else "unreadable"

    @staticmethod
    def _parse(raw: bytes) -> tuple[int, Checkpoint] | None:
        digest, _, payload = raw.partition(b" ")
        payload = payload.rstrip(b" \n\0")
        if digest.decode("ascii", "replace") != sha256(payload).hexdigest():
            return None
        try:
            data = json.loads(payload)
            turn = data.pop("turn")
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        checkpoint = _valid(data)
        if checkpoint is None or type(turn) is not int or turn < 0:
            return None
        return turn, checkpoint

    def write(self, checkpoint: Checkpoint) -> bool:
        """Store a checkpoint durably. Returns False when that failed."""
        turn = self._turn + 1
        data = {**asdict(checkpoint), "turn": turn}
        data["written_ms"] = int(time.time() * 1000)
        payload = json.dumps(data, separators=(",", ":")).encode("ascii")
        raw = sha256(payload).hexdigest().encode("ascii") + b" " + payload
        if len(raw) >= _SLOT_BYTES:
            logger.error("The action log checkpoint is too long")
            return False
        try:
            # a link planted here must not redirect the write
            fd = os.open(
                self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
            )
            try:
                self._own(fd)
                end = _SLOT_OFFSETS[-1] + _SLOT_BYTES
                if os.fstat(fd).st_size < end:
                    # take all the space at once, while there is some
                    os.pwrite(fd, b"\n" * end, 0)
                os.pwrite(
                    fd,
                    raw.ljust(_SLOT_BYTES - 1) + b"\n",
                    _SLOT_OFFSETS[turn % len(_SLOT_OFFSETS)],
                )
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as err:
            logger.error("Unable to write the action log checkpoint: %s", err)
            return False
        self._turn = turn
        return True

    def _own(self, fd: int) -> None:
        """Let the user the services run as read it after a start as root."""
        ids = get_runtime_ids()
        if ids is None:
            return
        stat = os.fstat(fd)
        if (stat.st_uid, stat.st_gid) == ids:
            return
        try:
            os.fchown(fd, *ids)
        except OSError as err:
            # some network shares do not know owners
            logger.warning("Unable to set ownership of %s: %s", self.path, err)
