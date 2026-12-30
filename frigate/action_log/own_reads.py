"""Archive video the program reads for itself.

Exports, motion search, and debug replay read recordings with ffmpeg through
the internal port, as if a person without a name watched them. The person who
started the job is recorded with it, so the reading itself is no event.

A job says what it is going to read. A request without a name that comes from
the server itself and stays within that is left out of the log.
"""

import ipaddress
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from frigate.action_log import NewActionLogEntry

# recordings begin a little before a range and end a little after it
_MARGIN_MS = 60_000

_lock = threading.Lock()
_reads: list[tuple[str, int, int]] = []


@contextmanager
def own_read(camera: str, start_ts: float, end_ts: float) -> Iterator[None]:
    """Leave out the reading of this video while the block runs."""
    read = (
        camera,
        int(start_ts * 1000) - _MARGIN_MS,
        int(end_ts * 1000) + _MARGIN_MS,
    )
    with _lock:
        _reads.append(read)
    try:
        yield
    finally:
        with _lock:
            _reads.remove(read)


def is_own_read(entry: NewActionLogEntry) -> bool:
    """Whether an entry of a view stands for reading by a running job."""
    if (
        entry.actor_kind != "internal_port"
        or entry.range_start is None
        or entry.range_end is None
        or not _is_this_server(entry.ip)
    ):
        return False
    with _lock:
        return any(
            camera == entry.camera
            and start <= entry.range_start
            and entry.range_end <= end
            for camera, start, end in _reads
        )


def _is_this_server(address: str | None) -> bool:
    try:
        return ipaddress.ip_address(address or "").is_loopback
    except ValueError:
        return False
