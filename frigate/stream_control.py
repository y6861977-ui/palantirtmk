"""Closing the open streams of a session that ended.

nginx authorizes a long connection only at its start, so a sign-out, a changed
password or role, or a deleted user does not stop video that is already open.
Every serving point (the program websocket, the jsmpeg server, the go2rtc
relay) registers its connections in the registry of its process and closes the
matching ones when such an event arrives. Closing happens only on these
events: a network hiccup never signs anybody out.

Events reach the other processes as one config-publisher message; the registry
of the main process is closed directly, in the request that made the change.
"""

import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# config-publisher topic with the payload of close_streams_event()
CLOSE_STREAMS_TOPIC = "auth/streams/close"

#: the registry of this process; set at startup by FrigateApp / the output process
the_registry: "StreamRegistry | None" = None


def close_streams_event(username: str, session: str | None) -> dict[str, Any]:
    """The payload: whose streams end. session None means every session of the user."""
    return {"user": username, "session": session}


def identity_from_environ(
    environ: dict[str, Any] | None,
) -> tuple[str | None, str | None]:
    """The (user, session) nginx authenticated, from the headers it forwards."""
    if not environ:
        return None, None
    user = environ.get("HTTP_REMOTE_USER") or None
    session = environ.get("HTTP_REMOTE_SESSION") or None
    return user, session


class StreamHandle:
    """One open connection that can be closed."""

    def __init__(
        self,
        kind: str,
        username: str | None,
        session: str | None,
        close: Callable[[], None],
    ) -> None:
        self.kind = kind
        self.username = username
        self.session = session
        self._close = close

    def matches(self, username: str, session: str | None) -> bool:
        if self.username is None or self.username != username:
            return False
        return session is None or self.session == session

    def close(self) -> None:
        try:
            self._close()
        except Exception:
            logger.exception("Unable to close a %s stream", self.kind)


class StreamRegistry:
    """The open streams of one process, closable by user or by one session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handles: set[StreamHandle] = set()

    def register(
        self,
        kind: str,
        username: str | None,
        session: str | None,
        close: Callable[[], None],
    ) -> Callable[[], None]:
        """Add a connection. Returns a function that removes it again."""
        handle = StreamHandle(kind, username, session, close)
        with self._lock:
            self._handles.add(handle)

        def unregister() -> None:
            with self._lock:
                self._handles.discard(handle)

        return unregister

    def close_matching(self, username: str, session: str | None = None) -> int:
        """Close every matching connection. Returns how many were closed."""
        with self._lock:
            matched = [h for h in self._handles if h.matches(username, session)]
            for handle in matched:
                self._handles.discard(handle)
        for handle in matched:
            logger.info(
                "Closing the %s stream of %s (session %s)",
                handle.kind,
                handle.username,
                "ended" if session is None else "signed out",
            )
            handle.close()
        return len(matched)

    def __len__(self) -> int:
        with self._lock:
            return len(self._handles)


def end_streams(publisher: Any, username: str, session: str | None = None) -> None:
    """Close the streams of a user or session everywhere.

    Directly in this process, and in the other processes through one
    config-publisher message. The caller is the request that made the change,
    so the local close happens before the answer goes out.
    """
    if the_registry is not None:
        the_registry.close_matching(username, session)
    if publisher is not None:
        try:
            publisher.publish(
                CLOSE_STREAMS_TOPIC, close_streams_event(username, session)
            )
        except Exception:
            logger.exception("Unable to publish the stream closing")
