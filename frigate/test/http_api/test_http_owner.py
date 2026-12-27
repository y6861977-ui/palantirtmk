"""HTTP tests for the owner role against the existing access control."""

import shutil
import tempfile
from unittest.mock import MagicMock, patch

import numpy as np

from frigate.models import Event, Export, ExportCase, Previews, Recordings
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

OWNER_HEADERS = {"remote-user": "owner", "remote-role": "site_owner"}
VIEWER_HEADERS = {"remote-user": "viewer", "remote-role": "viewer"}
LIMITED_HEADERS = {"remote-user": "guard", "remote-role": "limited_guard"}


class TestHttpOwnerRole(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Export, ExportCase, Previews, Recordings])
        self.minimal_config["cameras"]["back_door"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        self.minimal_config["auth"] = {
            "roles": {"limited_guard": ["front_door"]},
        }
        self.app = super().create_app()
        self.app.detected_frames_processor = MagicMock()

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _mock_live_frame(self) -> None:
        self.app.detected_frames_processor.get_current_frame.return_value = np.zeros(
            (180, 320, 3), np.uint8
        )
        self.app.detected_frames_processor.get_current_frame_time.return_value = (
            2000000000.0
        )

    def _insert_recording(self, recording_id: str, camera: str) -> None:
        Recordings.create(
            id=recording_id,
            camera=camera,
            path=f"/tmp/{recording_id}.mp4",
            start_time=100,
            end_time=400,
            duration=300,
            motion=0,
            objects=0,
            dBFS=0,
            segment_size=1,
            regions=0,
            motion_heatmap=[],
        )

    # ── Profile and the action log permission ──────────────────────────

    def test_profile_reports_owner_role(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/profile", headers=OWNER_HEADERS)

        assert response.status_code == 200
        profile = response.json()
        assert profile["role"] == "site_owner"
        assert profile["may_read_action_log"] is True

    def test_profile_grants_action_log_to_admin_and_owner_only(self):
        with AuthTestClient(self.app) as client:
            admin = client.get("/profile")
            owner = client.get("/profile", headers=OWNER_HEADERS)
            viewer = client.get("/profile", headers=VIEWER_HEADERS)
            limited = client.get("/profile", headers=LIMITED_HEADERS)

        assert admin.json()["may_read_action_log"] is True
        assert owner.json()["may_read_action_log"] is True
        assert viewer.json()["may_read_action_log"] is False
        assert limited.json()["may_read_action_log"] is False

    def test_profile_lists_all_cameras_for_owner(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/profile", headers=OWNER_HEADERS)

        allowed = response.json()["allowed_cameras"]
        assert "front_door" in allowed
        assert "back_door" in allowed

    # ── Live, archive, export and download stay available ──────────────

    def test_owner_can_view_live_frame(self):
        self._mock_live_frame()

        with AuthTestClient(self.app) as client:
            response = client.get("/front_door/latest.webp", headers=OWNER_HEADERS)

        assert response.status_code == 200

    def test_owner_can_browse_events(self):
        super().insert_mock_event("event1", camera="front_door")

        with AuthTestClient(self.app) as client:
            response = client.get("/events", headers=OWNER_HEADERS)

        assert response.status_code == 200

    def test_owner_can_start_export(self):
        self._insert_recording("rec-front", "front_door")

        with patch(
            "frigate.api.export.start_export_job",
            side_effect=lambda _config, job: job.id,
        ):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/export/front_door/start/110/end/150",
                    headers=OWNER_HEADERS,
                    json={},
                )

        assert response.status_code == 202
        assert response.json()["success"] is True

    def test_owner_can_download_clip(self):
        self._insert_recording("rec-front", "front_door")

        # the route stages a concat playlist in CACHE_DIR; point it at a temp
        # dir so the test does not depend on the production cache folder
        cache_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache_dir, ignore_errors=True)
        with (
            patch("frigate.api.media.CACHE_DIR", cache_dir),
            patch(
                "frigate.api.media._run_clip_download",
                return_value=iter([b"fake-bytes"]),
            ),
        ):
            with AuthTestClient(self.app) as client:
                response = client.get(
                    "/front_door/start/100/end/200/clip.mp4", headers=OWNER_HEADERS
                )

        assert response.status_code == 200
        assert response.content == b"fake-bytes"

    # ── Camera limits still apply to restricted roles ──────────────────

    def test_limited_role_cannot_access_other_camera_live(self):
        self._mock_live_frame()

        with AuthTestClient(self.app) as client:
            denied = client.get("/back_door/latest.webp", headers=LIMITED_HEADERS)
            allowed = client.get("/front_door/latest.webp", headers=LIMITED_HEADERS)

        assert denied.status_code == 403
        assert allowed.status_code == 200

    def test_owner_is_not_limited_to_a_camera_subset(self):
        self._mock_live_frame()

        with AuthTestClient(self.app) as client:
            response = client.get("/back_door/latest.webp", headers=OWNER_HEADERS)

        assert response.status_code == 200

    # ── Admin-only actions stay admin-only ─────────────────────────────

    def test_owner_cannot_manage_users(self):
        with AuthTestClient(self.app) as client:
            listing = client.get("/users", headers=OWNER_HEADERS)
            creation = client.post(
                "/users",
                headers=OWNER_HEADERS,
                json={
                    "user": "hacker",
                    "password": "averylongpassword",
                    "role": "admin",
                },
            )

        assert listing.status_code == 403
        assert creation.status_code == 403

    def test_owner_cannot_change_configuration(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/config/save", headers=OWNER_HEADERS, json={"mqtt": {"host": "mqtt"}}
            )

        assert response.status_code == 403

    def test_owner_cannot_delete_recordings(self):
        self._insert_recording("rec-front", "front_door")

        with AuthTestClient(self.app) as client:
            response = client.delete(
                "/recordings/start/0/end/99999", headers=OWNER_HEADERS
            )

        assert response.status_code == 403

    def test_viewer_also_cannot_manage_users(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/users", headers=VIEWER_HEADERS)

        assert response.status_code == 403

    # ── Installation property is exposed, not enforced ─────────────────

    def test_config_exposes_installation_property(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/config", headers=OWNER_HEADERS)

        assert response.status_code == 200
        assert response.json()["installation"]["ordinary_pc"] is False

    def test_ordinary_pc_does_not_change_owner_access(self):
        self.minimal_config["installation"] = {"ordinary_pc": True}
        self.app = super().create_app()
        self.app.detected_frames_processor = MagicMock()
        self._mock_live_frame()

        with AuthTestClient(self.app) as client:
            config = client.get("/config", headers=OWNER_HEADERS)
            live = client.get("/front_door/latest.webp", headers=OWNER_HEADERS)
            profile = client.get("/profile", headers=OWNER_HEADERS)

        assert config.json()["installation"]["ordinary_pc"] is True
        assert live.status_code == 200
        assert profile.json()["may_read_action_log"] is True
