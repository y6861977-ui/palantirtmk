"""Sign-out, password, role, and deletion end the streams that are still open."""

import os
import time
from unittest.mock import MagicMock, patch

import frigate.stream_control as stream_control
from frigate.api.auth import create_encoded_jwt
from frigate.const import JWT_SECRET_ENV_VAR
from frigate.output.stream_relay import SUPPORTED_PROTOCOLS, _go2rtc_api_base
from frigate.stream_control import (
    CLOSE_STREAMS_TOPIC,
    StreamRegistry,
    close_streams_event,
    end_streams,
    identity_from_environ,
)
from frigate.test.http_api.base_http_test import AuthTestClient
from frigate.test.http_api.test_http_auth_sessions import SessionTestCase


class TestRegistry:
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


class TestEndStreams:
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


class TestRelayApp:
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


class TestRelayCandidate:
    """The relay offers the browser its own page address as a WebRTC candidate."""

    def test_candidate_lines_are_added(self):
        from frigate.output.stream_relay import add_reachable_candidate

        sdp = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=candidate:1 1 udp 1 10.0.0.5 8555 typ host\r\n"
        out = add_reachable_candidate(sdp, "192.168.1.20", 8555, "0123456789")
        assert out is not None
        assert (
            "a=candidate:0123456789 1 udp 2130706428 192.168.1.20 8555 typ host" in out
        )
        assert (
            "a=candidate:0123456789 1 tcp 1671430141 192.168.1.20 8555 typ host tcptype passive"
            in out
        )
        assert out.count("a=candidate:") == 3
        assert out.endswith("\r\n")

    def test_existing_candidate_is_not_duplicated(self):
        from frigate.output.stream_relay import add_reachable_candidate

        sdp = "v=0\nm=video 9 UDP/TLS/RTP/SAVPF 96\na=candidate:1 1 udp 1 192.168.1.20 8555 typ host\n"
        assert add_reachable_candidate(sdp, "192.168.1.20", 8555, "0123456789") is None

    def test_non_sdp_is_left_alone(self):
        from frigate.output.stream_relay import add_reachable_candidate

        assert add_reachable_candidate("hello", "192.168.1.20", 8555, "0") is None

    def test_destination_validation(self):
        from frigate.output.stream_relay import _reachable_destination

        assert (
            _reachable_destination({"HTTP_REMOTE_DEST": "192.168.1.20"})
            == "192.168.1.20"
        )
        assert (
            _reachable_destination({"HTTP_REMOTE_DEST": "203.0.113.7"}) == "203.0.113.7"
        )
        assert _reachable_destination({"HTTP_REMOTE_DEST": "127.0.0.1"}) is None
        assert _reachable_destination({"HTTP_REMOTE_DEST": "0.0.0.0"}) is None
        assert _reachable_destination({"HTTP_REMOTE_DEST": "fe80::1"}) is None
        assert _reachable_destination({"HTTP_REMOTE_DEST": "not-an-ip"}) is None
        assert _reachable_destination({}) is None
        assert _reachable_destination(None) is None

    def test_only_webrtc_answers_are_rewritten(self):
        from frigate.output.stream_relay import _answer_with_candidate

        sdp = "v=0\nm=video 9 UDP/TLS/RTP/SAVPF 96\na=candidate:1 1 udp 1 10.0.0.5 8555 typ host\n"
        offer = '{"type":"webrtc/offer","value":"v=0"}'
        mse = '{"type":"mse","value":"video/mp4"}'
        answer = '{"type":"webrtc/answer","value":"' + sdp.replace("\n", "\n") + '"}'

        assert _answer_with_candidate(offer, "192.168.1.20", 8555, "0") == offer
        assert _answer_with_candidate(mse, "192.168.1.20", 8555, "0") == mse
        rewritten = _answer_with_candidate(answer, "192.168.1.20", 8555, "0123456789")
        assert rewritten != answer
        assert "192.168.1.20" in rewritten
        # without a reachable destination nothing changes
        assert _answer_with_candidate(answer, None, 8555, "0") == answer


class TestAnalyticsEnvDefault:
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
        assert config.telemetry.analytics_url == "https://collector.example/r"

        with patch.dict(os.environ, {}, clear=True):
            config = FrigateConfig.parse_object(minimal)
        assert config.telemetry.analytics_url == ""
