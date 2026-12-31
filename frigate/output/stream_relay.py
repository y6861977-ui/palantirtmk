"""Relays the go2rtc websocket streams so an ended session stops within seconds.

Browsers reach MSE and WebRTC through nginx, which authorizes the handshake
only. This relay sits between nginx and go2rtc on localhost, learns the user
and session from the headers nginx adds, and closes the browser side when that
session or user ends. go2rtc drops the consumer as soon as the relay
disconnects (verified against go2rtc 1.10: the consumer disappears from
/api/streams within two seconds of the websocket closing), and with it the
WebRTC media that the signaling connection owns.
"""

import logging
import socket
import struct
import threading
from collections.abc import Callable
from typing import Any
from wsgiref.simple_server import make_server

from ws4py.client.threadedclient import WebSocketClient
from ws4py.server.wsgirefserver import (
    WebSocketWSGIHandler,
    WebSocketWSGIRequestHandler,
    WSGIServer,
)
from ws4py.websocket import WebSocket as WebSocket_

from frigate.comms.ws import OriginCheckedWebSocketApplication
from frigate.stream_control import StreamRegistry, identity_from_environ

logger = logging.getLogger(__name__)

# the consumer protocols go2rtc speaks on /api/ws; the browser picks one
SUPPORTED_PROTOCOLS = ["mse", "webrtc", "mp4", "mjpeg", "hls", "jpeg", "png"]

# send timeout like the program websocket, so a stalled client never blocks
# the thread that closes an ended session
SEND_TIMEOUT_SECONDS = 5

CLOSE_SESSION_ENDED = 4000
CLOSE_UPSTREAM_GONE = 1011


def _go2rtc_api_base(config: Any) -> str:
    """Where go2rtc listens, from the same config its yaml is made of."""
    try:
        listen = (config.go2rtc.model_dump().get("api") or {}).get("listen")
    except AttributeError:
        listen = None
    if not listen:
        return "http://127.0.0.1:1984"
    host, _, port = str(listen).rpartition(":")
    host = host or "127.0.0.1"
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    return f"http://{host.strip('[]')}:{port or 1984}"


class _Upstream(WebSocketClient):  # type: ignore[misc]
    """The relay's own connection to go2rtc, one per browser."""

    def __init__(self, url: str, protocols: list[str] | None, downstream: Any) -> None:
        super().__init__(url, protocols=protocols)
        self._downstream = downstream
        self._send_lock = threading.Lock()

    def forward(self, message: Any) -> None:
        """Send a browser message to go2rtc, keeping frame types."""
        with self._send_lock:
            self.send(message.data, binary=not message.is_text)

    def received_message(self, message: Any) -> None:
        self._downstream.forward_from_upstream(message)

    def closed(self, code: int, reason: str | None = None) -> None:
        # go2rtc went away (restart): the browser has no stream any more
        self._downstream.upstream_closed()


def make_relay_app(
    upstream_base: str, registry: StreamRegistry
) -> OriginCheckedWebSocketApplication:
    """Build the WSGI application for one relay server instance."""

    class RelayWebSocket(WebSocket_):  # type: ignore[misc]
        def opened(self) -> None:
            self.relay_upstream: _Upstream | None = None
            self.relay_unregister = None
            self._ended = False
            # a client that stops reading must not block the thread that ends
            # a session, the same limit as the program websocket
            self.sock.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_SNDTIMEO,
                struct.pack("ll", SEND_TIMEOUT_SECONDS, 0),
            )

            username, session = identity_from_environ(self.environ)
            if username:
                # register before connecting: a session end in between must
                # not miss this connection
                self.relay_unregister = self.registry.register(
                    "go2rtc",
                    username,
                    session,
                    self.close_for_ended_session,
                )
            query = self.environ.get("QUERY_STRING", "")
            url = f"{self.upstream_base}/api/ws"
            if query:
                url = f"{url}?{query}"
            try:
                self.relay_upstream = _Upstream(url, list(self.protocols) or None, self)
                self.relay_upstream.connect()
            except Exception:
                logger.exception("The go2rtc relay cannot reach go2rtc")
                self._clear_registration()
                self.close(CLOSE_UPSTREAM_GONE, "stream unavailable")
                return
            if self._ended:
                # the session ended while the upstream was connecting
                self.close_for_ended_session()

        def _clear_registration(self) -> None:
            if self.relay_unregister is not None:
                self.relay_unregister()
                self.relay_unregister = None

        def close_for_ended_session(self) -> None:
            self._ended = True
            upstream = self.relay_upstream
            try:
                self.close(CLOSE_SESSION_ENDED, "session ended")
            except Exception:
                pass
            # the close frame tells the browser why; the shutdown makes the
            # manager clean this instance up even when no echo arrives
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass
            # go2rtc must drop its consumer now, not when the manager catches up
            if upstream is not None:
                try:
                    upstream.close()
                except Exception:
                    pass

        def received_message(self, message: Any) -> None:
            if self.relay_upstream is not None:
                self.relay_upstream.forward(message)

        def forward_from_upstream(self, message: Any) -> None:
            try:
                self.send(message.data, binary=not message.is_text)
            except Exception:
                logger.debug("Relay client is gone, closing the go2rtc side")
                self.close(CLOSE_UPSTREAM_GONE, "client gone")

        def upstream_closed(self) -> None:
            try:
                self.close(CLOSE_UPSTREAM_GONE, "stream ended")
            except Exception:
                pass

        def closed(self, code: int, reason: str | None = None) -> None:
            logger.debug("Relay connection closed (%s): %s", code, reason)
            self._clear_registration()
            upstream = self.relay_upstream
            self.relay_upstream = None
            if upstream is not None:
                try:
                    upstream.close()
                except Exception:
                    logger.debug("Relay upstream close failed", exc_info=True)

        def unhandled_error(self, error: Any) -> None:
            if getattr(error, "errno", None) not in (104,):  # ECONNRESET
                logger.debug("Relay websocket error: %s", error)

    RelayWebSocket.upstream_base = upstream_base.replace("http://", "ws://", 1)
    RelayWebSocket.registry = registry
    return OriginCheckedWebSocketApplication(
        handler_cls=RelayWebSocket,
        protocols=SUPPORTED_PROTOCOLS,
    )


def serve_relay(
    upstream_base: str,
    registry: StreamRegistry,
    port: int,
    on_fatal: Callable[[], None] | None = None,
) -> WSGIServer:
    """Start the relay in the background. Returns the server to stop it.

    If the serving loop dies unexpectedly, the exception is logged and on_fatal
    runs; the output process passes a callback that exits it non-zero, so the
    watchdog restarts the process and with it the relay. A normal shutdown()
    lets the loop return without on_fatal.
    """
    app = make_relay_app(upstream_base, registry)
    WebSocketWSGIHandler.http_version = "1.1"
    server = make_server(
        "127.0.0.1",
        port,
        server_class=WSGIServer,
        handler_class=WebSocketWSGIRequestHandler,
        app=app,
    )
    server.initialize_websockets_manager()

    def _serve() -> None:
        try:
            server.serve_forever()
        except Exception:
            logger.exception("The go2rtc relay stopped unexpectedly")
            if on_fatal is not None:
                try:
                    on_fatal()
                except Exception:
                    logger.exception("The relay fatal callback failed")

    threading.Thread(target=_serve, name="go2rtc_relay", daemon=True).start()
    logger.info("The go2rtc relay listens on 127.0.0.1:%d", port)
    return server
