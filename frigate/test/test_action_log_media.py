"""Tests for the action log entries of downloads (work plan row 3).

nginx itself is not involved here: the requests go straight to `/auth`, with
the headers nginx sets. testing-scripts/action_log_nginx_integration.py checks
the same rules with the complete nginx.conf.
"""

import json
import os
import shutil
import tempfile
import unittest
from email.utils import formatdate
from unittest.mock import Mock, patch

from frigate.action_log import (
    ActionLogCause,
    ActionLogUnavailable,
    ActionLogWriteError,
)
from frigate.action_log.media_auth import classify_file, is_partial, media_path
from frigate.action_log.service import ActionLogService
from frigate.api.auth import hash_password
from frigate.config import FrigateConfig
from frigate.const import EXPORT_DIR
from frigate.models import (
    Event,
    Export,
    ExportCase,
    Recordings,
    ReviewSegment,
    User,
)
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

from .test_action_log_api import read_entries

CAMERAS = ("front_door", "front-door", "front-door-2", "cam1", "1-gate")
PASSWORD = "correct horse battery staple"
INTERNAL_PORT = "5000"
EXTERNAL_PORT = "8971"
START = 1766952000.0


def camera_config() -> dict:
    return {
        name: {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        for name in CAMERAS
    }


class TestMediaPath(unittest.TestCase):
    def test_every_spelling_nginx_accepts_gives_the_same_path(self) -> None:
        for url in (
            "/exports/a.mp4",
            "//exports/a.mp4",
            "/exports//a.mp4",
            "/%2Fexports/a.mp4",
            "/exports%2Fa.mp4",
            "/%65xports/a.mp4",
            "/./exports/a.mp4",
            "/x/../exports/a.mp4",
            "/x/%2e%2e/exports/a.mp4",
            "http://host/exports/a.mp4",
            "http://host//exports/a.mp4",
            "/exports/a.mp4?token=secret",
            "/exports/a.mp4#part",
        ):
            self.assertEqual(media_path(url), "/exports/a.mp4", url)

    def test_other_paths_are_ignored(self) -> None:
        for url in (None, "", "/", "/vod/cam1/start/1/end/2", "/exportsx/a.mp4"):
            self.assertIsNone(media_path(url), url)


class TestClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.config = FrigateConfig(
            mqtt={"enabled": False},
            cameras=camera_config(),
        )

    def test_cameras_with_dashes_and_digits(self) -> None:
        for camera in CAMERAS:
            for path in (
                f"/recordings/2025-12-28/20/{camera}/00.00.mp4",
                f"/recordings/2025-12-28/20/{camera}@sub/00.00.mp4",
                f"/clips/{camera}-1766952001.123456-abc123.mp4",
                f"/clips/{camera}-1766952001.123456-abc123-clean.mp4",
            ):
                download = classify_file(path, self.config)
                self.assertEqual(download.camera, camera, path)

    def test_a_recording_names_its_hour_and_file(self) -> None:
        download = classify_file(
            "/recordings/2025-12-28/20/cam1/00.10.mp4", self.config
        )
        self.assertEqual(download.action, "download.recording")
        self.assertEqual(download.object_id, "2025-12-28/20/cam1/00.10.mp4")
        self.assertEqual(download.hour.timestamp(), START)

    def test_pictures_are_viewed_unless_flagged_as_a_download(self) -> None:
        for path in (
            "/clips/previews/cam1/1766952000.0-1766955600.0.mp4",
            "/clips/thumbs/cam1/1766952001.1-abc.webp",
            "/clips/review/thumb-cam1-1766952001.1-abc.webp",
            "/clips/cam1-1766952001.1-abc.JPG",
        ):
            view = classify_file(path, self.config)
            self.assertEqual((view.action, view.camera), ("view.images", "cam1"))
            download = classify_file(path, self.config, download=True)
            self.assertEqual(download.action, "download.image")
        self.assertIsNone(classify_file("/exports", self.config))

    def test_an_export_can_be_played_or_downloaded(self) -> None:
        for played, action in ((True, "play.export"), (False, "download.export")):
            found = classify_file("/exports/a.mp4", self.config, played=played)
            self.assertEqual(found.action, action)
        clip = "/clips/cam1-1766952001.1-abc.mp4"
        self.assertEqual(
            classify_file(clip, self.config, played=True).action, "download.clip"
        )


class TestIsPartial(unittest.TestCase):
    def setUp(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as file:
            file.write(b"x" * 100)
        self.addCleanup(os.remove, file.name)
        os.utime(file.name, (START, START))
        self.file = os.stat(file.name)

    def check(self, requested: str, if_range: str = "") -> bool:
        return is_partial(
            {"x-original-range": requested, "x-original-if-range": if_range},
            self.file,
        )

    def test_a_later_part(self) -> None:
        for requested in ("bytes=1-", "bytes=50-60", "bytes=99999-"):
            self.assertTrue(self.check(requested), requested)

    def test_everything_nginx_could_answer_with_the_whole_file(self) -> None:
        for requested in (
            "",
            "bytes=0-",
            "bytes=00-",
            "bytes=0-0",
            "bytes=-100",
            "bytes=1-,0-",
            "bytes=1-,1-",
            "bytes=5-9,0-",
            "bytes = 1-",
            "bytes=1 -",
            "bytes=+1-",
            "bytes=1_0-",
            "bytes=\u0661-",
            "bytes=1-\n",
            "lines=1-",
            "bytes=" + "9" * 5000 + "-",
        ):
            self.assertFalse(self.check(requested), requested[:20])

    def test_if_range_must_name_this_version_of_the_file(self) -> None:
        etag = f'"{int(START):x}-64"'
        date = formatdate(START, usegmt=True)
        self.assertTrue(self.check("bytes=1-", etag))
        self.assertTrue(self.check("bytes=1-", date))
        for other in ('"nope"', "Wed, 01 Jan 2020 00:00:00 GMT", "W/" + etag):
            self.assertFalse(self.check("bytes=1-", other), other)


class DownloadTestCase(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(
            models=[Event, Export, ExportCase, Recordings, ReviewSegment, User]
        )
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
            "roles": {"only_cam1": ["cam1"]},
        }
        self.minimal_config["cameras"] = camera_config()

        # the users must exist before the app snapshots its session map
        for name, role in (("boss", "admin"), ("bob", "only_cam1")):
            User.insert(
                {
                    User.username: name,
                    User.role: role,
                    User.password_hash: hash_password(PASSWORD),
                }
            ).execute()

        self.media = tempfile.mkdtemp(prefix="frigate_media_")
        self.addCleanup(shutil.rmtree, self.media, True)
        media_patch = patch("frigate.action_log.media_auth.BASE_DIR", self.media)
        media_patch.start()
        self.addCleanup(media_patch.stop)

        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.action_log = self.app.action_log
        self.clients = {}

    def add_file(self, path: str) -> str:
        full_path = self.media + path
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as file:
            file.write(b"x" * 100)
        return path

    def client_of(self, user: str) -> AuthTestClient:
        if user not in self.clients:
            client = AuthTestClient(self.app)
            response = client.post("/login", json={"user": user, "password": PASSWORD})
            self.assertEqual(response.status_code, 200)
            self.clients[user] = client
        return self.clients[user]

    def ask(
        self,
        url: str,
        user: str = "boss",
        *,
        ip: str = "10.0.0.9",
        port: str = EXTERNAL_PORT,
        **headers: str,
    ) -> int:
        """Send what nginx sends to /auth before it serves the URL."""
        return (
            self.client_of(user)
            .get(
                "/auth",
                headers={
                    "x-original-url": url,
                    "x-original-method": "GET",
                    "x-forwarded-for": ip,
                    "x-server-port": port,
                    **{name.replace("_", "-"): v for name, v in headers.items()},
                },
            )
            .status_code
        )

    def entries(self, prefix: str = "download.") -> list[dict]:
        self.app.state.action_log_views.flush()
        return [
            entry
            for entry in read_entries(self.action_log)
            if entry["action"].startswith(prefix)
        ]


class TestPlayedExports(DownloadTestCase):
    def test_playing_is_told_from_downloading(self) -> None:
        url = self.add_file("/exports/a.mp4")
        played = {"x_original_fetch_dest": "video"}
        self.ask(url, x_original_range="bytes=0-", **played)
        # seeking on the page
        self.ask(url, x_original_range="bytes=50-", **played)
        # what was played is no reason to call a download its continuation
        self.ask(url, x_original_range="bytes=50-", x_original_fetch_dest="document")
        self.ask(url)
        self.assertEqual(
            [(entry["action"], entry["result"]) for entry in self.entries("")][-3:],
            [
                ("play.export", "issued"),
                ("download.export", "issued"),
                ("download.export", "issued"),
            ],
        )

    def test_nothing_is_played_without_an_entry(self) -> None:
        url = self.add_file("/exports/a.mp4")
        self.client_of("boss")
        self.app.action_log = ActionLogUnavailable("broken")
        self.assertEqual(self.ask(url, x_original_fetch_dest="video"), 403)


class TestFileDownloads(DownloadTestCase):
    def test_an_entry_says_who_what_and_from_where(self) -> None:
        Export.insert(
            {
                Export.id: "e1",
                Export.camera: "front-door",
                Export.name: "e1",
                Export.date: START,
                Export.video_path: f"{EXPORT_DIR}/a.mp4",
                Export.thumb_path: "",
                Export.in_progress: False,
            }
        ).execute()
        url = self.add_file("/exports/a.mp4")

        self.assertEqual(self.ask(url + "?token=secret"), 202)

        (entry,) = self.entries()
        self.assertEqual(
            {
                name: entry[name]
                for name in ("action", "actor_kind", "actor", "role", "ip", "via")
            },
            {
                "action": "download.export",
                "actor_kind": "user",
                "actor": "boss",
                "role": "admin",
                "ip": "10.0.0.9",
                "via": "nginx",
            },
        )
        self.assertEqual(entry["camera"], "front-door")
        self.assertEqual(entry["object_id"], "a.mp4")
        self.assertEqual(entry["result"], "issued")
        self.assertNotIn("secret", str(entry))

    def test_no_spelling_of_the_address_avoids_the_log(self) -> None:
        self.add_file("/exports/a.mp4")
        urls = ("//exports/a.mp4", "/%2Fexports/a.mp4", "http://h//exports/a.mp4")
        for url in urls:
            self.assertEqual(self.ask(url), 202, url)
        # the external port refuses dots, the internal one lets nginx serve them
        dots = ("/./exports/a.mp4", "/x/../exports/a.mp4")
        for url in dots:
            self.assertEqual(self.ask(url, port=INTERNAL_PORT), 202, url)

        self.assertEqual(len(self.entries()), len(urls) + len(dots))

    def test_full_downloads_count_and_later_parts_do_not(self) -> None:
        url = self.add_file("/exports/a.mp4")
        for _ in range(2):
            self.ask(url)
        self.assertEqual(len(self.entries()), 2)

        self.ask(url, x_original_range="bytes=50-")
        self.assertEqual(len(self.entries()), 2)
        self.ask(url, x_original_range="bytes=1-,0-")
        self.assertEqual(len(self.entries()), 3)
        self.ask(url, x_original_range="bytes=1-", x_original_if_range='"old"')
        self.assertEqual(len(self.entries()), 4)

    def test_parts_that_never_start_at_zero_are_recorded_once(self) -> None:
        url = self.add_file("/exports/a.mp4")
        self.ask(url, x_original_range="bytes=1-50")
        self.ask(url, x_original_range="bytes=51-")

        (entry,) = self.entries()
        self.assertEqual(entry["details"], '{"byte_end":50,"byte_start":1}')

    def test_a_later_part_belongs_to_one_person_and_address(self) -> None:
        url = self.add_file("/exports/a.mp4")
        self.ask(url, port=INTERNAL_PORT, ip="10.0.0.1")
        self.ask(url, port=INTERNAL_PORT, ip="10.0.0.2", x_original_range="bytes=1-")
        self.ask(url, ip="10.0.0.2", x_original_range="bytes=1-")

        self.assertEqual(
            [(e["actor_kind"], e["actor"], e["ip"]) for e in self.entries()],
            [
                ("internal_port", None, "10.0.0.1"),
                ("internal_port", None, "10.0.0.2"),
                ("user", "boss", "10.0.0.2"),
            ],
        )

    def test_head_is_not_a_download(self) -> None:
        url = self.add_file("/exports/a.mp4")
        self.assertEqual(self.ask(url, x_original_method="HEAD"), 202)
        self.assertEqual(self.entries(), [])

        self.ask(url, x_original_range="bytes=1-")
        self.assertEqual(len(self.entries()), 1)

    def test_recordings_are_grouped_by_person_camera_and_hour(self) -> None:
        for minute in range(10):
            self.ask(
                self.add_file(f"/recordings/2025-12-28/20/cam1/{minute:02}.00.mp4")
            )
        self.assertEqual(len(self.entries()), 1)

        self.ask(self.add_file("/recordings/2025-12-28/21/cam1/00.00.mp4"))
        self.ask(self.add_file("/recordings/2025-12-28/21/front-door/00.00.mp4"))
        self.ask("/recordings/2025-12-28/20/cam1/00.00.mp4", "bob")

        self.assertEqual(
            [(e["actor"], e["camera"], e["object_id"]) for e in self.entries()],
            [
                ("boss", "cam1", "2025-12-28/20/cam1/00.00.mp4"),
                ("boss", "cam1", "2025-12-28/21/cam1/00.00.mp4"),
                ("boss", "front-door", "2025-12-28/21/front-door/00.00.mp4"),
                ("bob", "cam1", "2025-12-28/20/cam1/00.00.mp4"),
            ],
        )
        self.assertEqual({e["phase"] for e in self.entries()}, {"start"})

    def test_a_recording_gets_a_finish_with_the_number_of_files(self) -> None:
        for minute in (0, 1, 2, 2, 2):
            self.ask(
                self.add_file(f"/recordings/2025-12-28/20/cam1/{minute:02}.00.mp4")
            )
        self.app.state.action_log_views.close()

        start, finish = self.entries()
        self.assertEqual((start["phase"], finish["phase"]), ("start", "finish"))
        self.assertEqual(finish["result"], "issued")
        self.assertEqual(finish["request_id"], start["request_id"])
        details = json.loads(finish["details"])
        self.assertEqual((details["files"], details["requests"]), (3, 5))

    def test_a_known_recording_waits_for_a_working_log(self) -> None:
        url = self.add_file("/recordings/2025-12-28/20/cam1/00.00.mp4")
        self.ask(url)
        self.app.action_log = ActionLogUnavailable(reason="broken")
        self.assertEqual(self.ask(url), 403)
        self.app.action_log = self.action_log
        self.assertEqual(self.ask(url), 202)

        # the first group is over, a second one began: nothing is hidden
        self.assertEqual(
            [e["phase"] for e in self.entries() if e["phase"] == "start"],
            ["start", "start"],
        )

    def test_a_missing_file_is_not_recorded_as_handed_out(self) -> None:
        for _ in range(3):
            self.assertEqual(self.ask("/exports/gone.mp4"), 202)

        (entry,) = self.entries()
        self.assertEqual(entry["result"], "error")

    def test_folders_and_pictures_are_views(self) -> None:
        self.add_file("/recordings/2025-12-28/20/cam1/00.00.mp4")
        self.add_file("/exports/a.mp4")
        for url in (
            "/exports/",
            "/recordings/2025-12-28/20/",
            "/recordings/2025-12-28/20/cam1",
            "/recordings/2025-12-28/",
            self.add_file("/clips/thumbs/cam1/1.webp"),
            self.add_file("/clips/previews/cam1/1-2.mp4"),
            self.add_file("/clips/previews/front-door/1-2.mp4"),
            "/clips/thumbs/cam1/missing.webp",
        ):
            self.assertEqual(self.ask(url), 202, url)

        self.assertEqual(self.entries(), [])
        self.assertEqual(
            [
                (e["action"], e["camera"], e["object_id"], e["details"])
                for e in self.entries("view.")
            ],
            [
                ("view.files", None, None, '{"path":"/exports"}'),
                ("view.files", None, None, '{"path":"/recordings/2025-12-28/20"}'),
                (
                    "view.files",
                    "cam1",
                    None,
                    '{"path":"/recordings/2025-12-28/20/cam1"}',
                ),
                ("view.images", "cam1", None, None),
                ("view.images", "front-door", None, None),
            ],
        )

    def test_a_flagged_picture_is_a_download_each_time(self) -> None:
        url = self.add_file("/clips/cam1-1766952001.1-abc.jpg")
        self.ask(url)
        for flag in ("download=true", "a=b&download=1", "download=Yes"):
            self.assertEqual(self.ask(f"{url}?{flag}"), 202)
        for flag in ("download=false", "download=0"):
            self.ask(f"{url}?{flag}")
        self.assertEqual(
            [(e["action"], e["camera"], e["result"]) for e in self.entries()],
            [("download.image", "cam1", "issued")] * 3,
        )
        self.assertEqual(len(self.entries("view.")), 1)

        self.app.action_log = ActionLogUnavailable(reason="broken")
        self.assertEqual(self.ask(f"{url}?download=true"), 403)
        self.assertEqual(self.ask(url), 202)

    def test_a_request_without_a_session_is_recorded(self) -> None:
        client = AuthTestClient(self.app)
        for url in (
            "/recordings/2025-12-28/20/cam1/00.00.mp4",
            "/recordings/2025-12-28/20/typed-by-somebody/00.00.mp4",
            "/live/jsmpeg/cam1",
            "/api/config",
        ):
            response = client.get(
                "/auth",
                headers={
                    "x-original-url": url,
                    "x-original-method": "GET",
                    "x-forwarded-for": "10.0.0.7",
                    "x-server-port": EXTERNAL_PORT,
                },
            )
            self.assertEqual(response.status_code, 401)

        self.assertEqual(
            [
                (e["actor_kind"], e["actor"], e["ip"], e["camera"], e["object_id"])
                + (e["details"],)
                for e in self.entries("access.denied")
            ],
            [
                ("unknown", None, "10.0.0.7", None, None, '{"resource":"/recordings"}'),
                (
                    "unknown",
                    None,
                    "10.0.0.7",
                    None,
                    None,
                    '{"resource":"/live/jsmpeg"}',
                ),
            ],
        )

    def test_a_signed_out_session_gives_no_name(self) -> None:
        url = self.add_file("/recordings/2025-12-28/20/cam1/00.00.mp4")
        live = "/live/jsmpeg/cam1"
        self.assertEqual([self.ask(url), self.ask(live)], [202, 202])

        client = self.client_of("boss")
        token = client.cookies["frigate_token"]
        client.get("/logout", follow_redirects=False)
        client.cookies.set("frigate_token", token)
        self.assertEqual([self.ask(url), self.ask(live)], [401, 401])
        self.assertEqual(self.ask(url, x_original_method="HEAD"), 401)

        self.assertEqual(
            [
                (e["actor_kind"], e["actor"], e["role"], e["camera"], e["details"])
                for e in self.entries("access.denied")
            ],
            [
                ("unknown", None, None, None, '{"resource":"/recordings"}'),
                ("unknown", None, None, None, '{"resource":"/live/jsmpeg"}'),
            ],
        )
        self.assertEqual(len(self.entries("download.")), 1)
        self.assertEqual(len(self.entries("view.live")), 1)

    def test_refusals_are_recorded_once_per_camera(self) -> None:
        urls = (
            "/recordings/2025-12-28/20/front-door/00.00.mp4",
            "//recordings/2025-12-28/20/front-door/00.10.mp4",
            "/recordings/2025-12-28/20/front-door-2/00.00.mp4",
            "/clips/front-door-1766952001.1-abc.mp4",
            "/clips/thumbs/front-door/1.webp",
        )
        for url in urls:
            self.assertEqual(self.ask(self.add_file(media_path(url)), "bob"), 403, url)
        self.assertEqual(self.ask("/exports/unknown.mp4", "bob"), 403)

        self.assertEqual(self.entries(), [])
        self.assertEqual(
            [
                (e["actor"], e["camera"], e["result"], e["details"])
                for e in self.entries("access.denied")
            ],
            [
                ("bob", "front-door", "denied", '{"resource":"/recordings"}'),
                ("bob", "front-door-2", "denied", '{"resource":"/recordings"}'),
                ("bob", "front-door", "denied", '{"resource":"/clips"}'),
                ("bob", None, "denied", '{"resource":"/exports"}'),
            ],
        )

    def test_a_broken_log_stops_downloads_and_not_viewing(self) -> None:
        recording = self.add_file("/recordings/2025-12-28/20/cam1/00.00.mp4")
        export = self.add_file("/exports/a.mp4")
        clip = self.add_file("/clips/cam1-1766952001.1-abc.mp4")
        # both have an open group when the log breaks
        self.ask(recording)
        self.ask(export)
        self.app.action_log = ActionLogUnavailable(reason="broken")

        self.assertEqual(self.ask(recording), 403)
        self.assertEqual(self.ask(export, x_original_range="bytes=1-"), 403)
        for url in (export, "/" + export, clip, "/" + clip, "/" + recording):
            self.assertEqual(self.ask(url), 403, url)
            self.assertEqual(self.ask(url, port=INTERNAL_PORT), 403, url)
        for path in ("/clips/previews/cam1/1-2.mp4", "/clips/thumbs/cam1/1.webp"):
            self.assertEqual(self.ask(self.add_file(path)), 202, path)
        # a refusal stays a refusal
        self.assertEqual(
            self.ask("/recordings/2025-12-28/20/front-door/00.00.mp4", "bob"), 403
        )

    def test_an_open_log_that_cannot_be_written_stops_known_groups(self) -> None:
        recording = self.add_file("/recordings/2025-12-28/20/cam1/00.00.mp4")
        with tempfile.TemporaryDirectory() as folder:
            log = ActionLogService(f"{folder}/log/log.db", f"{folder}/head").begin()
            self.addCleanup(log.close)
            self.action_log = self.app.action_log = log
            self.assertEqual(self.ask(recording), 202)
            self.assertEqual(self.ask(recording), 202)

            full = ActionLogWriteError("disk full", ActionLogCause.NO_SPACE)
            with patch.object(log, "_store", side_effect=full):
                self.assertEqual(
                    self.ask(self.add_file("/recordings/2025-12-28/21/cam1/a.mp4")),
                    403,
                )
                self.assertTrue(log.available)
                self.assertEqual(self.ask(recording), 403)
            log.close()

    def test_a_failed_write_does_not_hide_the_next_download(self) -> None:
        url = self.add_file("/recordings/2025-12-28/20/cam1/00.00.mp4")
        with patch.object(
            self.action_log, "append", side_effect=ActionLogWriteError("disk full")
        ):
            self.assertEqual(self.ask(url), 403)

        self.assertEqual(self.ask(url), 202)
        self.assertEqual(len(self.entries()), 1)


class TestApiDownloads(DownloadTestCase):
    CLIP = f"/front-door/start/{START}/end/{START + 10}/clip.mp4"

    def setUp(self) -> None:
        super().setUp()
        self.client = AuthTestClient(self.app)

    def get(self, url: str, **headers: str) -> int:
        return self.client.get(
            url, headers={"x-forwarded-for": "10.0.0.9", **headers}
        ).status_code

    def test_a_clip_without_video_is_not_recorded_as_handed_out(self) -> None:
        self.assertEqual(self.get(self.CLIP), 400)

        entries = self.entries()
        self.assertEqual(
            [(e["phase"], e["result"]) for e in entries],
            [("start", "ok"), ("finish", "error")],
        )
        for entry in entries:
            self.assertEqual(entry["camera"], "front-door")
            self.assertEqual(entry["ip"], "10.0.0.9")

    def test_the_internal_port_is_not_a_person(self) -> None:
        self.get(self.CLIP, **{"remote-user": "anonymous", "remote-role": "admin"})

        for entry in self.entries():
            self.assertEqual(entry["actor_kind"], "internal_port")
            self.assertIsNone(entry["actor"])
            self.assertEqual(entry["ip"], "10.0.0.9")

    def test_a_broken_log_stops_clips_and_zip(self) -> None:
        self.app.action_log = ActionLogUnavailable(reason="broken")
        for url in (
            self.CLIP,
            "/events/1/clip.mp4",
            "/review/1/clip.mp4",
            "/cam1/person/clip.mp4",
            "/cases/1/download",
        ):
            self.assertEqual(self.get(url), 503, url)

    def test_head_is_not_a_download(self) -> None:
        # nginx turns HEAD into GET and names the real method in a header
        Recordings.insert(
            id="r1",
            camera="front-door",
            path="/media/frigate/recordings/r1.mp4",
            start_time=START,
            end_time=START + 10,
            duration=10,
            motion=0,
            objects=0,
        ).execute()
        with patch("frigate.api.media._run_clip_download") as run:
            response = self.client.get(self.CLIP, headers={"x-original-method": "HEAD"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "video/mp4")
            self.assertEqual(response.content, b"")
            run.assert_not_called()
        self.assertEqual(self.entries(), [])


if __name__ == "__main__":
    unittest.main()
