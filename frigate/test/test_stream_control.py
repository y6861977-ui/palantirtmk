"""Sign-out, password, role, and deletion end the streams that are still open."""

import base64
import contextlib
import os
import socket
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from wsgiref.simple_server import make_server

from ws4py.server.wsgirefserver import (
    WebSocketWSGIHandler,
    WebSocketWSGIRequestHandler,
    WSGIServer,
)
from ws4py.server.wsgiutils import WebSocketWSGIApplication
from ws4py.websocket import WebSocket as Ws4pyWebSocket

import frigate.stream_control as stream_control
from frigate.api.auth import create_encoded_jwt
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.output import stream_relay
from frigate.output.stream_relay import (
    SUPPORTED_PROTOCOLS,
    _go2rtc_api_base,
    make_relay_app,
    serve_relay,
)
from frigate.stream_control import (
    CLOSE_STREAMS_TOPIC,
    StreamRegistry,
    close_streams_event,
    end_streams,
    identity_from_environ,
)
from frigate.test.http_api.base_http_test import AuthTestClient
from frigate.test.http_api.test_http_auth_sessions import SessionTestCase


class TestRegistry(unittest.TestCase):
    def test_close_by_session_leaves_other_sessions(self):
        registry = StreamRegistry()
        closed = []
        for kind, session in (("a", "s1"), ("b", "s2"), ("c", None)):
            registry.register(kind, "alice", session, lambda k=kind: closed.append(k))
        registry.register("other", "bob", "s9", lambda: closed.append("bob"))

        assert registry.close_matching("alice", "s1") == 1
        assert closed == ["a"]
        assert len(registry) == 3

    def test_close_by_user_closes_every_session(self):
        registry = StreamRegistry()
        closed = []
        registry.register("a", "alice", "s1", lambda: closed.append("a"))
        registry.register("b", "alice", None, lambda: closed.append("b"))
        registry.register("c", "bob", "s1", lambda: closed.append("bob"))

        assert registry.close_matching("alice") == 2
        assert sorted(closed) == ["a", "b"]
        assert len(registry) == 1

    def test_unregister_keeps_it_open(self):
        registry = StreamRegistry()
        closed = []
        unregister = registry.register("a", "alice", "s1", lambda: closed.append("a"))
        unregister()
        assert registry.close_matching("alice", "s1") == 0
        assert closed == []

    def test_a_close_error_does_not_stop_the_others(self):
        registry = StreamRegistry()

        def bad():
            raise RuntimeError("stuck client")

        closed = []
        registry.register("a", "alice", "s1", bad)
        registry.register("b", "alice", "s1", lambda: closed.append("b"))
        assert registry.close_matching("alice", "s1") == 2
        assert closed == ["b"]


class TestEndStreams(unittest.TestCase):
    def test_local_close_and_one_message(self):
        registry = StreamRegistry()
        stream_control.the_registry = registry
        closed = []
        registry.register("a", "alice", "s1", lambda: closed.append("a"))
        publisher = MagicMock()

        end_streams(publisher, "alice", "s1")

        assert closed == ["a"]
        publisher.publish.assert_called_once_with(
            CLOSE_STREAMS_TOPIC, close_streams_event("alice", "s1")
        )
        stream_control.the_registry = None

    def test_no_publisher_only_closes_local(self):
        stream_control.the_registry = StreamRegistry()
        closed = []
        stream_control.the_registry.register(
            "a", "alice", "s1", lambda: closed.append("a")
        )
        end_streams(None, "alice", "s1")
        assert closed == ["a"]
        stream_control.the_registry = None

    def test_identity_from_environ(self):
        assert identity_from_environ(None) == (None, None)
        assert identity_from_environ({}) == (None, None)
        assert identity_from_environ(
            {"HTTP_REMOTE_USER": "alice", "HTTP_REMOTE_SESSION": "s1"}
        ) == ("alice", "s1")
        assert identity_from_environ({"HTTP_REMOTE_USER": ""}) == (None, None)


class TestRelayApp(unittest.TestCase):
    def test_supported_protocols_cover_the_ui(self):
        assert "mse" in SUPPORTED_PROTOCOLS
        assert "webrtc" in SUPPORTED_PROTOCOLS

    def test_go2rtc_api_base_defaults_and_custom_listen(self):
        class FakeGo2rtc:
            def __init__(self, api):
                self._api = api

            def model_dump(self):
                return {"api": self._api}

        class FakeConfig:
            def __init__(self, api):
                self.go2rtc = FakeGo2rtc(api)

        assert _go2rtc_api_base(FakeConfig(None)) == "http://127.0.0.1:1984"
        assert (
            _go2rtc_api_base(FakeConfig({"listen": "127.0.0.1:2999"}))
            == "http://127.0.0.1:2999"
        )
        assert (
            _go2rtc_api_base(FakeConfig({"listen": ":2999"})) == "http://127.0.0.1:2999"
        )
        assert (
            _go2rtc_api_base(FakeConfig({"listen": "0.0.0.0:2999"}))
            == "http://127.0.0.1:2999"
        )


class TestRelayServeGuards(unittest.TestCase):
    """A dead serving loop is logged and reported; a clean stop is quiet."""

    def test_serve_loop_failure_is_logged_and_reported(self):
        fatal = []
        with patch.object(
            stream_relay.WSGIServer,
            "serve_forever",
            side_effect=RuntimeError("boom"),
        ):
            with patch.object(stream_relay.logger, "exception") as log_exception:
                server = serve_relay(
                    "http://127.0.0.1:1984",
                    StreamRegistry(),
                    0,
                    on_fatal=lambda: fatal.append(True),
                )
                time.sleep(0.5)
        # shutdown() would wait for a serve_forever that never ran; the loop
        # is already dead here, so only the manager and the socket need a stop
        server.manager.stop()
        server.manager.join(timeout=5)
        server.server_close()
        self.assertEqual(fatal, [True])
        messages = [call.args[0] for call in log_exception.call_args_list]
        self.assertTrue(
            any("stopped unexpectedly" in str(m) for m in messages),
            f"no unexpected-stop log among {messages}",
        )

    def test_clean_shutdown_reports_nothing(self):
        fatal = []
        server = serve_relay(
            "http://127.0.0.1:1984",
            StreamRegistry(),
            0,
            on_fatal=lambda: fatal.append(True),
        )
        server.shutdown()
        server.manager.stop()
        server.manager.join(timeout=5)
        server.server_close()
        self.assertEqual(fatal, [])


def raw_ws_close_code(
    port: int,
    headers: tuple[tuple[str, str], ...] = (),
    path: str = "/api/ws?src=cam",
    timeout: float = 5,
) -> int:
    """Handshake over a raw socket and return the close code the server sends.

    The relay can close the connection at any moment (a failed upstream
    connect, an ended session), and a close racing the ws4py client handshake
    intermittently kills a test with an AttributeError inside ws4py, so these
    tests speak the handshake themselves. Raises AssertionError when the
    server leaves the connection open or answers with an unexpected status.
    The timeout covers the whole call, however much data arrives.
    """
    deadline = time.monotonic() + timeout
    key = base64.b64encode(os.urandom(16)).decode()
    lines = [
        f"GET {path} HTTP/1.1",
        "Host: 127.0.0.1",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
        "Sec-WebSocket-Protocol: mse",
        *[f"{name}: {value}" for name, value in headers],
        "",
        "",
    ]
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        sock.sendall("\r\n".join(lines).encode())
        buffer = b""
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise TimeoutError
                sock.settimeout(remaining)
                chunk = sock.recv(4096)
            except TimeoutError:
                raise AssertionError("the relay kept the connection open") from None
            if not chunk:
                raise AssertionError(
                    "the relay closed the socket without a close frame"
                ) from None
            buffer += chunk
            if b"\r\n\r\n" not in buffer:
                continue
            head, _, frames = buffer.partition(b"\r\n\r\n")
            status = head.split(b"\r\n", 1)[0]
            if not status.startswith(b"HTTP/1.1 101"):
                raise AssertionError(
                    f"unexpected handshake response: {head!r}"
                ) from None
            # server-to-client frames carry no mask
            pos = 0
            while pos + 2 <= len(frames):
                opcode = frames[pos] & 0x0F
                length = frames[pos + 1] & 0x7F
                header = 2
                if length == 126:
                    if pos + 4 > len(frames):
                        break
                    length = int.from_bytes(frames[pos + 2 : pos + 4], "big")
                    header = 4
                elif length == 127:
                    if pos + 10 > len(frames):
                        break
                    length = int.from_bytes(frames[pos + 2 : pos + 10], "big")
                    header = 10
                if pos + header + length > len(frames):
                    break
                payload = frames[pos + header : pos + header + length]
                if opcode == 8:
                    # echo the close so the server side cleans up promptly
                    mask = os.urandom(4)
                    echoed = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                    sock.sendall(bytes([0x88, 0x80 | len(echoed)]) + mask + echoed)
                    if len(payload) >= 2:
                        return int.from_bytes(payload[:2], "big")
                    return 1005
                pos += header + length
    finally:
        sock.close()


class TestRawClient(unittest.TestCase):
    def test_the_timeout_covers_a_server_that_keeps_sending(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        stop = threading.Event()

        def keep_sending():
            connection, _ = server.accept()
            with connection, contextlib.suppress(OSError):
                connection.recv(4096)
                connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
                while not stop.wait(0.05):
                    connection.sendall(b"\x82\x01v")

        sender = threading.Thread(target=keep_sending, daemon=True)
        sender.start()
        # ends the sender even if the client never gives up
        limit = threading.Timer(10, stop.set)
        limit.start()
        try:
            with self.assertRaisesRegex(AssertionError, "kept the connection open"):
                raw_ws_close_code(server.getsockname()[1], timeout=0.5)
        finally:
            limit.cancel()
            stop.set()
            sender.join(timeout=5)


class TestCloseDuringConnect(unittest.TestCase):
    """A session end closes both sides, also between register and connect."""

    def _stop(self, server):
        server.shutdown()
        server.manager.stop()
        server.manager.join(timeout=5)
        server.server_close()

    def _start_upstream(self):
        self.upstream_opened = opened = threading.Event()
        self.upstream_closed = closed = threading.Event()

        class Go2rtcSide(Ws4pyWebSocket):
            def opened(self):
                opened.set()

            def closed(self, code, reason=None):
                closed.set()

        upstream = make_server(
            "127.0.0.1",
            0,
            server_class=WSGIServer,
            handler_class=WebSocketWSGIRequestHandler,
            app=WebSocketWSGIApplication(handler_cls=Go2rtcSide),
        )
        upstream.initialize_websockets_manager()
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        self.addCleanup(self._stop, upstream)
        return upstream

    def _start_relay(self, registry, upstream_port):
        app = make_relay_app(f"http://127.0.0.1:{upstream_port}", registry)
        WebSocketWSGIHandler.http_version = "1.1"
        relay = make_server(
            "127.0.0.1",
            0,
            server_class=WSGIServer,
            handler_class=WebSocketWSGIRequestHandler,
            app=app,
        )
        relay.initialize_websockets_manager()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        self.addCleanup(self._stop, relay)
        return relay

    def test_session_end_during_connect_closes_the_stream(self):
        registry = StreamRegistry()
        upstream = self._start_upstream()
        relay = self._start_relay(registry, upstream.server_address[1])

        original_connect = stream_relay._Upstream.connect

        def connect_after_ending_session(upstream_ws):
            # the session ends in the middle of the upstream connect
            registry.close_matching("alice", "s1")
            original_connect(upstream_ws)

        with patch.object(
            stream_relay._Upstream, "connect", connect_after_ending_session
        ):
            code = raw_ws_close_code(
                relay.server_address[1],
                headers=(("Remote-User", "alice"), ("Remote-Session", "s1")),
            )
        self.assertEqual(code, 4000, "the browser side must be told the session ended")
        self.assertEqual(len(registry), 0)
        self.assertTrue(
            self.upstream_closed.wait(5),
            "go2rtc kept its consumer after the session ended",
        )

    def test_session_end_after_connect_closes_both_sides(self):
        registry = StreamRegistry()
        upstream = self._start_upstream()
        relay = self._start_relay(registry, upstream.server_address[1])

        def end_session():
            if self.upstream_opened.wait(5):
                registry.close_matching("alice", "s1")

        ender = threading.Thread(target=end_session, daemon=True)
        ender.start()
        code = raw_ws_close_code(
            relay.server_address[1],
            headers=(("Remote-User", "alice"), ("Remote-Session", "s1")),
        )
        ender.join(timeout=5)

        self.assertEqual(code, 4000)
        self.assertEqual(len(registry), 0)
        self.assertTrue(self.upstream_closed.wait(5))

    def test_failed_connect_leaves_no_registration(self):
        registry = StreamRegistry()
        # nothing listens on this port
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
        probe.close()

        relay = self._start_relay(registry, dead_port)

        code = raw_ws_close_code(
            relay.server_address[1],
            headers=(("Remote-User", "alice"), ("Remote-Session", "s1")),
        )
        self.assertEqual(code, 1011, "the browser side must be told the stream is gone")
        self.assertEqual(len(registry), 0)

    def test_hanging_go2rtc_closes_both_sides(self):
        registry = StreamRegistry()
        # takes the connection and the request, but never answers
        hanging = socket.create_server(("127.0.0.1", 0))
        relay = self._start_relay(registry, hanging.getsockname()[1])
        # before the relay is stopped, which waits for a pending connect
        self.addCleanup(hanging.close)

        with patch.object(stream_relay, "CONNECT_TIMEOUT_SECONDS", 0.5):
            code = raw_ws_close_code(
                relay.server_address[1],
                headers=(("Remote-User", "alice"), ("Remote-Session", "s1")),
            )
        self.assertEqual(code, 1011, "the browser side must be told the stream is gone")
        self.assertEqual(len(registry), 0)

        connection, _ = hanging.accept()
        with connection:
            connection.settimeout(5)
            while connection.recv(4096):
                pass

    def test_connect_limit_does_not_end_a_silent_stream(self):
        registry = StreamRegistry()
        upstream = self._start_upstream()
        relay = self._start_relay(registry, upstream.server_address[1])

        def end_session():
            if self.upstream_opened.wait(5):
                time.sleep(1)
                registry.close_matching("alice", "s1")

        ender = threading.Thread(target=end_session, daemon=True)
        ender.start()
        with patch.object(stream_relay, "CONNECT_TIMEOUT_SECONDS", 0.3):
            code = raw_ws_close_code(
                relay.server_address[1],
                headers=(("Remote-User", "alice"), ("Remote-Session", "s1")),
            )
        ender.join(timeout=5)

        self.assertEqual(code, 4000, "the stream ended before its session")


@patch.dict(os.environ, {JWT_SECRET_ENV_VAR: "test-secret"})
class TestAuthEndsStreams(SessionTestCase):
    """The four account events close streams; nothing else does."""

    def setUp(self):
        super().setUp()
        self.registry = StreamRegistry()
        stream_control.the_registry = self.registry
        self.addCleanup(setattr, stream_control, "the_registry", None)

    def _create_app(self):
        from frigate.test.http_api.base_http_test import open_test_action_log

        app = super()._create_app()
        # user.create and the other user changes are strict actions
        app.action_log = open_test_action_log(self)
        return app

    def _register(self, user="admin", session="s1"):
        """An open stream of the user, as the program websocket would hold it."""
        closed = []
        self.registry.register("websocket", user, session, lambda: closed.append(True))
        return closed

    def _make_bob(self, client):
        response = client.post(
            "/users",
            json={
                "username": "bob",
                "password": "a-valid-password-1",
                "role": "viewer",
            },
        )
        assert response.status_code == 200

    def test_auth_names_the_session(self):
        app = self._create_app()
        token = create_encoded_jwt(
            "admin",
            "admin",
            int(time.time()) + 3600,
            app.jwt_token,
            sid="session-1",
        )
        with AuthTestClient(app) as client:
            response = self._auth(client, token)
        assert response.status_code == 202
        assert response.headers["remote-session"] == "session-1"

    def test_logout_closes_only_that_session(self):
        app = self._create_app()
        token = self._token(app, sid="session-1")
        mine = self._register(session="session-1")
        other = self._register(session="session-2")

        with AuthTestClient(app) as client:
            client.cookies.set("frigate_token", token)
            assert client.get("/logout", follow_redirects=False).status_code == 303

        assert mine == [True]
        assert other == []

    def test_password_change_closes_every_session_of_the_user(self):
        app = self._create_app()
        mine = self._register(user="bob", session="s1")
        mine_too = self._register(user="bob", session="s2")
        other = self._register(user="admin", session="s9")

        with AuthTestClient(app) as client:
            self._make_bob(client)
            assert (
                client.put(
                    "/users/bob/password", json={"password": "a-new-password-12"}
                ).status_code
                == 200
            )

        assert mine == [True] and mine_too == [True]
        assert other == []

    def test_role_change_and_deletion_close_the_streams(self):
        app = self._create_app()

        changed = self._register(user="bob", session="s1")
        with AuthTestClient(app) as client:
            self._make_bob(client)
            assert (
                client.put("/users/bob/role", json={"role": "admin"}).status_code == 200
            )
        assert changed == [True]

        deleted = self._register(user="bob", session="s1")
        with AuthTestClient(app) as client:
            assert client.delete("/users/bob").status_code == 200
        assert deleted == [True]

    def test_nothing_else_closes_streams(self):
        """A network hiccup or an unrelated request must not sign anybody out."""
        app = self._create_app()
        open_streams = self._register()

        with AuthTestClient(app) as client:
            assert client.get("/profile").status_code == 200

        assert open_streams == []


class TestRelayCandidate(unittest.TestCase):
    """The relay offers the browser its own page address as a WebRTC candidate."""

    def test_candidate_lines_are_added(self):
        from frigate.output.stream_relay import add_reachable_candidate

        sdp = (
            "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
            "a=candidate:1 1 udp 1 10.0.0.5 8555 typ host\r\n"
        )
        out = add_reachable_candidate(sdp, "192.168.1.20", 8555, "0123456789")
        self.assertIsNotNone(out)
        assert out is not None
        self.assertIn(
            "a=candidate:0123456789 1 udp 2130706428 192.168.1.20 8555 typ host", out
        )
        self.assertIn(
            "a=candidate:0123456789 1 tcp 1671430141 192.168.1.20 8555 "
            "typ host tcptype passive",
            out,
        )
        self.assertEqual(out.count("a=candidate:"), 3)
        self.assertTrue(out.endswith("\r\n"))

    def test_existing_candidate_is_not_duplicated(self):
        from frigate.output.stream_relay import add_reachable_candidate

        sdp = (
            "v=0\nm=video 9 UDP/TLS/RTP/SAVPF 96\n"
            "a=candidate:1 1 udp 1 192.168.1.20 8555 typ host\n"
        )
        self.assertIsNone(
            add_reachable_candidate(sdp, "192.168.1.20", 8555, "0123456789")
        )

    def test_non_sdp_is_left_alone(self):
        from frigate.output.stream_relay import add_reachable_candidate

        self.assertIsNone(add_reachable_candidate("hello", "192.168.1.20", 8555, "0"))

    def test_destination_validation(self):
        from frigate.output.stream_relay import _reachable_destination

        self.assertEqual(
            _reachable_destination({"HTTP_REMOTE_DEST": "192.168.1.20"}),
            "192.168.1.20",
        )
        self.assertEqual(
            _reachable_destination({"HTTP_REMOTE_DEST": "203.0.113.7"}), "203.0.113.7"
        )
        self.assertIsNone(_reachable_destination({"HTTP_REMOTE_DEST": "127.0.0.1"}))
        self.assertIsNone(_reachable_destination({"HTTP_REMOTE_DEST": "0.0.0.0"}))
        self.assertIsNone(_reachable_destination({"HTTP_REMOTE_DEST": "fe80::1"}))
        self.assertIsNone(_reachable_destination({"HTTP_REMOTE_DEST": "not-an-ip"}))
        self.assertIsNone(_reachable_destination({}))
        self.assertIsNone(_reachable_destination(None))

    def test_only_webrtc_answers_are_rewritten(self):
        from frigate.output.stream_relay import _answer_with_candidate

        sdp = (
            "v=0\nm=video 9 UDP/TLS/RTP/SAVPF 96\n"
            "a=candidate:1 1 udp 1 10.0.0.5 8555 typ host\n"
        )
        offer = '{"type":"webrtc/offer","value":"v=0"}'
        mse = '{"type":"mse","value":"video/mp4"}'
        answer = (
            '{"type":"webrtc/answer","value":"'
            + sdp.replace(chr(10), chr(92) + "n")
            + '"}'
        )

        self.assertEqual(
            _answer_with_candidate(offer, "192.168.1.20", 8555, "0"), offer
        )
        self.assertEqual(_answer_with_candidate(mse, "192.168.1.20", 8555, "0"), mse)
        rewritten = _answer_with_candidate(answer, "192.168.1.20", 8555, "0123456789")
        self.assertNotEqual(rewritten, answer)
        self.assertIn("192.168.1.20", rewritten)
        # without a reachable destination nothing changes
        self.assertEqual(_answer_with_candidate(answer, None, 8555, "0"), answer)


class TestAnalyticsEnvDefault(unittest.TestCase):
    def test_frigate_analytics_url_stays_the_default(self):
        import os
        from unittest.mock import patch

        from frigate.config import FrigateConfig

        minimal = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "c": {
                    "ffmpeg": {"inputs": [{"path": "rtsp://x", "roles": ["detect"]}]},
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }
        with patch.dict(
            os.environ, {"FRIGATE_ANALYTICS_URL": "https://collector.example/r"}
        ):
            config = FrigateConfig.parse_object(
                {**minimal, "telemetry": {"analytics": True}}
            )
        self.assertEqual(config.telemetry.analytics_url, "https://collector.example/r")

        with patch.dict(os.environ, {}, clear=True):
            config = FrigateConfig.parse_object(minimal)
        self.assertEqual(config.telemetry.analytics_url, "")
