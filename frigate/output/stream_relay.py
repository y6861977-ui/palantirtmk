"""Relays the go2rtc websocket streams so an ended session stops within seconds.

Browsers reach MSE and WebRTC through nginx, which authorizes the handshake
only. This relay sits between nginx and go2rtc on localhost, learns the user
and session from the headers nginx adds, and closes the browser side when that
session or user ends. go2rtc drops the consumer as soon as the relay
disconnects (verified against go2rtc 1.10: the consumer disappears from
/api/streams within two seconds of the websocket closing), and with it the
WebRTC media that the signaling connection owns.

The relay also adds one server candidate to every WebRTC answer: the address
the browser reached the page on (nginx forwards it as Remote-Dest). Inside
Docker the program cannot know its LAN address (DHCP may change it, there may
be several network cards), while the browser demonstrably reached this one.
go2rtc's own candidates come only from what an installer or administrator set.
"""

import ipaddress
import json
import logging
import random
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

# go2rtc on localhost answers a handshake at once. This limits each wait for it
# until the connection stands, since a go2rtc that hangs would hold the browser,
# and every browser after it, for ever
CONNECT_TIMEOUT_SECONDS = 5

CLOSE_SESSION_ENDED = 4000
CLOSE_UPSTREAM_GONE = 1011


def add_reachable_candidate(
    sdp: str, host: str, port: int, foundation: str
) -> str | None:
    """Add host:port as an extra server candidate of an answer SDP.

    The address is the one the browser reached the page on, so it is by
    definition reachable for this viewer. Returns None when the candidate is
    already there or the SDP is not an answer.
    """
    if "m=" not in sdp:
        return None
    marker = f" {host} {port} "
    if marker in sdp:
        return None
    udp = f"a=candidate:{foundation} 1 udp 2130706428 {host} {port} typ host"
    tcp = (
        f"a=candidate:{foundation} 1 tcp 1671430141 {host} {port} "
        "typ host tcptype passive"
    )
    ending = "\r\n" if "\r\n" in sdp else "\n"
    lines = sdp.splitlines()
    out: list[str] = []
    inserted = False
    for line in lines:
        if not inserted and line.startswith("a=end-of-candidates"):
            out.extend((udp, tcp))
            inserted = True
        out.append(line)
    if not inserted:
        out.extend((udp, tcp))
    return ending.join(out) + ending


def _reachable_destination(environ: dict[str, Any] | None) -> str | None:
    """The Remote-Dest header nginx added, when it names a real interface."""
    if not environ:
        return None
    raw = environ.get("HTTP_REMOTE_DEST")
    if not raw:
        return None
    try:
        address = ipaddress.ip_address(str(raw).strip())
    except ValueError:
        return None
    if address.is_loopback or address.is_unspecified or address.is_link_local:
        return None
    return str(address)


def _answer_with_candidate(
    payload: str, host: str | None, port: int, foundation: str
) -> str:
    """Rewrite a go2rtc text message when it is a WebRTC answer SDP."""
    if host is None:
        return payload
    try:
        message = json.loads(payload)
    except (TypeError, ValueError):
        return payload
    if not isinstance(message, dict) or message.get("type") != "webrtc/answer":
        return payload
    value = message.get("value")
    if not isinstance(value, str):
        return payload
    rewritten = add_reachable_candidate(value, host, port, foundation)
    if rewritten is None:
        return payload
    message["value"] = rewritten
    return json.dumps(message)


def _go2rtc_api_base(config: Any) -> str:
    """Where go2rtc listens, from the same config its yaml is made of."""
    try:
        api = (config.go2rtc.model_dump().get("api") or {}).get("listen")
    except AttributeError:
        api = None
    if not api:
        return "http://127.0.0.1:1984"
    host, _, port = str(api).rpartition(":")
    host = host or "127.0.0.1"
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    return f"http://{host.strip('[]')}:{port or 1984}"


def go2rtc_media_port(config: Any) -> int:
    """The WebRTC media port go2rtc listens on (8555 unless configured)."""
    try:
        listen = (config.go2rtc.model_dump().get("webrtc") or {}).get("listen")
    except AttributeError:
        listen = None
    if listen:
        _, _, port = str(listen).rpartition(":")
        if port.isdigit():
            return int(port)
    return 8555


class _Upstream(WebSocketClient):  # type: ignore[misc]
    """The relay's own connection to go2rtc, one per browser."""

    def __init__(self, url: str, protocols: list[str] | None, downstream: Any) -> None:
        super().__init__(url, protocols=protocols)
        self._downstream = downstream
        self._send_lock = threading.Lock()

    def connect(self) -> None:
        sock = self.sock
        sock.settimeout(CONNECT_TIMEOUT_SECONDS)
        try:
            super().connect()
        except Exception:
            # ws4py leaves the socket open after most errors
            self.close_connection()
            sock.close()
            raise

    def handshake_ok(self) -> None:
        # an open stream may be silent for any time
        self.sock.settimeout(None)
        super().handshake_ok()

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
    upstream_base: str, registry: StreamRegistry, media_port: int = 8555
) -> OriginCheckedWebSocketApplication:
    """Build the WSGI application for one relay server instance."""

    class RelayWebSocket(WebSocket_):  # type: ignore[misc]
        def opened(self) -> None:
            self.relay_upstream: _Upstream | None = None
            self._upstream_connected = False
            self.relay_unregister = None
            self._ended = False
            self.relay_candidate_host = _reachable_destination(self.environ)
            self.relay_foundation = f"{random.randint(0, 10**10 - 1):010d}"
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
            # set before _ended is read, and close_for_ended_session does it the
            # other way round, so at least one of the two closes the upstream
            self._upstream_connected = True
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
            # go2rtc must drop its consumer now, not when the manager catches up.
            # ws4py only closes once: a close before the connection stands would
            # have no effect and make the one after it do nothing either
            if upstream is not None and self._upstream_connected:
                try:
                    upstream.close()
                except Exception:
                    pass

        def received_message(self, message: Any) -> None:
            if self.relay_upstream is not None:
                self.relay_upstream.forward(message)

        def forward_from_upstream(self, message: Any) -> None:
            try:
                if message.is_text:
                    payload = _answer_with_candidate(
                        message.data,
                        self.relay_candidate_host,
                        self.media_port,
                        self.relay_foundation,
                    )
                    self.send(payload)
                else:
                    self.send(message.data, binary=True)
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
    RelayWebSocket.media_port = media_port
    return OriginCheckedWebSocketApplication(
        handler_cls=RelayWebSocket,
        protocols=SUPPORTED_PROTOCOLS,
    )


def serve_relay(
    upstream_base: str,
    registry: StreamRegistry,
    port: int,
    media_port: int = 8555,
    bind_host: str = "127.0.0.1",
    on_fatal: Callable[[], None] | None = None,
) -> WSGIServer:
    """Start the relay in the background. Returns the server to stop it.

    Binds localhost: nginx is the only intended client. Tests pass a
    different bind host to reach the relay through a published port. If the
    serving loop dies unexpectedly, the exception is logged and on_fatal
    runs; the output process passes a callback that exits it non-zero, so
    the watchdog restarts the process and with it the relay. A normal
    shutdown() lets the loop return without on_fatal.
    """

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

    app = make_relay_app(upstream_base, registry, media_port)
    WebSocketWSGIHandler.http_version = "1.1"
    server = make_server(
        bind_host,
        port,
        server_class=WSGIServer,
        handler_class=WebSocketWSGIRequestHandler,
        app=app,
    )
    server.initialize_websockets_manager()
    threading.Thread(target=_serve, name="go2rtc_relay", daemon=True).start()
    logger.info("The go2rtc relay listens on %s:%d", bind_host, port)
    return server
