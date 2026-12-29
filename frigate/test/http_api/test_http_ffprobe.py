"""Tests for the ffprobe API."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from frigate.log import LOG_HANDLER
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util.services import ffprobe_stream


class TestHttpFfprobe(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        self.app = self.create_app()

    def client(self) -> TestClient:
        return AuthTestClient(self.app)

    def test_failed_probe_scrubs_credentials_from_stderr(self):
        failed = SimpleNamespace(
            returncode=1,
            stdout=b"",
            stderr=(
                b"[tcp @ 0x1] Connection to tcp://10.0.0.1:554 failed\n"
                b"rtsp://admin:hunter2@10.0.0.1:554/video: Connection refused\n"
            ),
        )

        with patch("frigate.api.camera.ffprobe_stream", return_value=failed):
            with self.client() as client:
                response = client.get("/ffprobe", params={"paths": "camera:front_door"})

        self.assertEqual(response.status_code, 200)
        lines = response.json()[0]["stderr"]
        self.assertEqual(len(lines), 2)
        self.assertNotIn("hunter2", " ".join(lines))
        self.assertEqual(lines[1], "rtsp://*:*@10.0.0.1:554/video: Connection refused")

    def test_address_is_probed_from_the_body_only(self):
        """An address can hold a password and access logs record the query."""
        address = "rtsp://admin:invented-pw@10.0.0.1:554/video"
        done = SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")

        with patch("frigate.api.camera.ffprobe_stream", return_value=done) as probe:
            with self.client() as client:
                in_query = client.get("/ffprobe", params={"paths": address})
                probe.assert_not_called()
                in_body = client.post(
                    "/ffprobe", json={"paths": address, "detailed": True}
                )

        self.assertEqual(in_query.status_code, 400)
        self.assertNotIn("invented-pw", in_query.text)
        self.assertEqual(in_body.status_code, 200)
        self.assertEqual(probe.call_args.args[1], address)
        self.assertTrue(probe.call_args.kwargs["detailed"])

    def test_probe_routes_do_not_answer_to_a_query(self):
        """Every route that takes a camera password reads it from the body."""
        with self.client() as client:
            for path in ("/ffprobe/snapshot", "/onvif/probe", "/reolink/detect"):
                with self.subTest(path=path):
                    response = client.get(path, params={"password": "invented-pw"})
                    self.assertEqual(response.status_code, 405)

    def test_snapshot_failure_is_logged_without_the_password(self):
        error = "Error opening input file rtsp://admin:invented-pw@10.0.0.1/video."

        with (
            patch(
                "frigate.api.camera.run_ffmpeg_snapshot", return_value=(None, error)
            ) as snapshot,
            self.assertLogs("frigate.api.camera", "ERROR") as logs,
            self.client() as client,
        ):
            response = client.post(
                "/ffprobe/snapshot",
                json={"url": "rtsp://admin:invented-pw@10.0.0.1/video", "timeout": 3},
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(snapshot.call_args.kwargs["timeout"], 3)
        written = LOG_HANDLER.format(logs.records[0])
        self.assertIn("ffmpeg failed", written)
        self.assertNotIn("invented-pw", written)

    def test_onvif_probe_result_is_logged_without_the_password(self):
        camera = MagicMock()
        media = MagicMock()
        media.GetProfiles = AsyncMock(return_value=[{"token": "p1"}])
        media.GetStreamUri = AsyncMock(return_value={"Uri": "rtsp://10.0.0.1/live"})
        camera.create_media_service = AsyncMock(return_value=media)
        camera.create_devicemgmt_service = AsyncMock(side_effect=RuntimeError)
        camera.create_ptz_service = AsyncMock(side_effect=RuntimeError)
        camera.close = AsyncMock()

        with (
            patch(
                "frigate.api.camera._connect_onvif_camera",
                AsyncMock(return_value=camera),
            ) as connect,
            self.assertLogs("frigate.api.camera", "DEBUG") as logs,
            self.client() as client,
        ):
            response = client.post(
                "/onvif/probe",
                json={
                    "host": "10.0.0.1",
                    "port": 8000,
                    "username": "admin",
                    "password": "invented-pw",
                    "auth_type": "digest",
                },
            )

        self.assertEqual(response.status_code, 200)
        # the wizard needs the working address, only the log is masked
        self.assertEqual(
            response.json()["rtsp_candidates"][0]["uri"],
            "rtsp://admin:invented-pw@10.0.0.1/live",
        )
        args = connect.call_args.args
        self.assertEqual(args[:4], ("10.0.0.1", 8000, "admin", "invented-pw"))
        self.assertEqual(args[5], "digest")
        written = "\n".join(LOG_HANDLER.format(record) for record in logs.records)
        self.assertIn("ONVIF probe successful", written)
        self.assertNotIn("invented-pw", written)


class TestFfprobeStream(unittest.TestCase):
    def test_requests_codec_type(self):
        ffmpeg = SimpleNamespace(ffprobe_path="ffprobe")
        done = SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")

        for detailed in (False, True):
            with patch("frigate.util.services.sp.run", return_value=done) as run:
                ffprobe_stream(ffmpeg, "rtsp://10.0.0.1/live", detailed=detailed)

            cmd = run.call_args.args[0]
            entries = cmd[cmd.index("-show_entries") + 1]
            self.assertIn("codec_type", entries.removeprefix("stream=").split(","))
