"""Tests for the action log download tracking (work plan row 3).

Covers: classifying media URLs behind /auth, the Range continuation rule,
the client address taken from the nginx-built X-Forwarded-For, /auth
recording downloads and refusing with 403 when a strict download cannot be
logged, and the API clip handlers recording after the permission check and
before the first byte.
"""

import unittest
from unittest.mock import Mock

from frigate.action_log import ActionLogUnavailable
from frigate.action_log.media_auth import (
    classify_media_url,
    client_address_from_headers,
    range_starts_at_zero,
)
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

from .test_action_log_api import read_entries


class TestUrlClassification(unittest.TestCase):
    def test_export_is_a_strict_download(self) -> None:
        media = classify_media_url("/exports/front_door_1766952000.mp4")
        self.assertEqual(media.action, "download.export")
        self.assertEqual(media.object_id, "front_door_1766952000.mp4")
        self.assertTrue(media.strict)

    def test_recording_carries_the_camera(self) -> None:
        media = classify_media_url(
            "/recordings/front_door/2026-12-28/15/front_door.mp4"
        )
        self.assertEqual(media.action, "download.recording")
        self.assertEqual(media.camera, "front_door")
        self.assertTrue(media.strict)

    def test_clip_video_is_a_download_and_images_are_views(self) -> None:
        video = classify_media_url("/clips/front_door-1766952000-person.mp4")
        self.assertEqual(video.action, "download.clip")
        self.assertEqual(video.camera, "front_door")
        self.assertTrue(video.strict)

        image = classify_media_url("/clips/front_door-1766952000-person.jpg")
        self.assertEqual(image.action, "view.images")
        self.assertFalse(image.strict)

    def test_live_streams_are_views_not_downloads(self) -> None:
        for url in (
            "/live/jsmpeg/front_door",
            "/live/mse/front_door",
            "/live/webrtc/front_door",
            "/stream/front_door",
        ):
            media = classify_media_url(url)
            self.assertEqual(media.action, "view.live", url)
            self.assertEqual(media.camera, "front_door", url)
            self.assertFalse(media.strict)

    def test_non_downloads_are_not_classified(self) -> None:
        for url in (
            "/vod/front_door/start/1/end/2/index.m3u8",
            "/recordings/",
            "",
        ):
            self.assertIsNone(classify_media_url(url), url)


class TestRangeRule(unittest.TestCase):
    def test_no_range_or_range_from_zero_is_new(self) -> None:
        self.assertTrue(range_starts_at_zero(None))
        self.assertTrue(range_starts_at_zero(""))
        self.assertTrue(range_starts_at_zero("bytes=0-1023"))
        self.assertTrue(range_starts_at_zero("bytes=0-0"))

    def test_range_not_from_zero_is_a_resume(self) -> None:
        self.assertFalse(range_starts_at_zero("bytes=1024-"))
        self.assertFalse(range_starts_at_zero("bytes=100-200,300-400"))


class TestClientAddress(unittest.TestCase):
    def test_last_forwarded_entry_wins(self) -> None:
        # nginx appends the real peer to whatever the client sent
        headers = {"x-forwarded-for": "1.2.3.4, 10.0.0.9"}
        self.assertEqual(client_address_from_headers(headers), "10.0.0.9")

    def test_missing_header(self) -> None:
        self.assertIsNone(client_address_from_headers({}))


class TestAuthDownloadLogging(BaseTestHttp):
    PASSWORD = "correct horse battery staple"

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
        }

        from frigate.api.auth import hash_password
        from frigate.models import User

        # the user must exist before the app snapshots its session map
        User.insert(
            {
                User.username: "admin",
                User.role: "admin",
                User.password_hash: hash_password(self.PASSWORD),
            }
        ).execute()

        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

        response = self.client.post(
            "/login", json={"user": "admin", "password": self.PASSWORD}
        )
        self.assertEqual(response.status_code, 200)

    def auth_get(self, url: str, **kwargs):
        headers = {
            "x-original-url": url,
            "x-original-range": kwargs.pop("range", None) or "",
            "x-forwarded-for": "10.0.0.9",
            "x-server-port": "18971",
        }
        return self.client.get("/auth", headers=headers)

    def downloads(self, action: str) -> list[dict]:
        return [e for e in read_entries(self.action_log) if e["action"] == action]

    def test_direct_link_download_is_recorded(self) -> None:
        response = self.auth_get("/recordings/front_door/2026-12-28/15/front_door.mp4")
        self.assertEqual(response.status_code, 202)

        entries = self.downloads("download.recording")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["camera"], "front_door")
        self.assertEqual(entries[0]["actor"], "admin")
        self.assertEqual(entries[0]["via"], "nginx")
        self.assertEqual(entries[0]["ip"], "10.0.0.9")
        self.assertEqual(entries[0]["result"], "issued")

    def test_two_full_downloads_give_two_entries(self) -> None:
        url = "/recordings/front_door/2026-12-28/15/front_door.mp4"
        for _ in range(2):
            self.assertEqual(self.auth_get(url).status_code, 202)

        self.assertEqual(len(self.downloads("download.recording")), 2)

    def test_range_resume_adds_no_entry(self) -> None:
        url = "/recordings/front_door/2026-12-28/15/front_door.mp4"
        self.assertEqual(self.auth_get(url).status_code, 202)
        self.assertEqual(self.auth_get(url, range="bytes=1000000-").status_code, 202)

        self.assertEqual(len(self.downloads("download.recording")), 1)

    def test_first_range_not_from_zero_is_recorded(self) -> None:
        url = "/recordings/front_door/2026-12-28/15/other.mp4"
        response = self.auth_get(url, range="bytes=1000000-")
        self.assertEqual(response.status_code, 202)

        self.assertEqual(len(self.downloads("download.recording")), 1)

    def test_range_from_zero_is_a_new_entry(self) -> None:
        url = "/recordings/front_door/2026-12-28/15/front_door.mp4"
        self.assertEqual(self.auth_get(url).status_code, 202)
        self.assertEqual(self.auth_get(url, range="bytes=0-99").status_code, 202)

        self.assertEqual(len(self.downloads("download.recording")), 2)

    def test_exports_and_clips_are_recorded(self) -> None:
        self.assertEqual(self.auth_get("/exports/front_door_1.mp4").status_code, 202)
        self.assertEqual(
            self.auth_get("/clips/front_door-1766952000-person.mp4").status_code,
            202,
        )

        self.assertEqual(len(self.downloads("download.export")), 1)
        clips = self.downloads("download.clip")
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0]["camera"], "front_door")

    def test_broken_log_refuses_strict_download_with_403(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")

        response = self.auth_get("/recordings/front_door/2026-12-28/15/front_door.mp4")
        self.assertEqual(response.status_code, 403)

    def test_broken_log_still_serves_mild_views(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")

        response = self.auth_get("/clips/front_door-1766952000-person.jpg")
        self.assertEqual(response.status_code, 202)


class TestApiClipLogging(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)
        self.action_log = self.app.action_log

    def test_clip_download_refused_when_log_unavailable(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")

        response = self.client.get("/front_door/start/1/end/2/clip.mp4")

        self.assertEqual(response.status_code, 503)

    def test_clip_download_recorded_before_streaming(self) -> None:
        # no recordings exist, so the handler answers 400, but the strict
        # entry was stored first
        response = self.client.get("/front_door/start/1/end/2/clip.mp4")

        self.assertEqual(response.status_code, 400)
        entries = [
            e for e in read_entries(self.action_log) if e["action"] == "download.clip"
        ]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["camera"], "front_door")
        self.assertEqual(entries[0]["result"], "issued")


if __name__ == "__main__":
    unittest.main()
