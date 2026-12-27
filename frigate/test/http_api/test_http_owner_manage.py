"""HTTP tests for owner management rights: cameras, users, settings.

The owner may manage cameras, users and settings but may never delete video,
never touch the built-in admin account, and (until the product owner decides)
cannot change retention, turn recording off, or change storage paths.
"""

import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.models import (
    Event,
    Export,
    ExportCase,
    Previews,
    Recordings,
    ReviewSegment,
    User,
)
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

OWNER_HEADERS = {"remote-user": "owner", "remote-role": "site_owner"}
VIEWER_HEADERS = {"remote-user": "viewer", "remote-role": "viewer"}
LIMITED_HEADERS = {"remote-user": "guard", "remote-role": "limited_guard"}


class TestHttpOwnerManage(BaseTestHttp):
    def setUp(self):
        super().setUp(
            [Event, Export, ExportCase, Previews, Recordings, ReviewSegment, User]
        )
        self.minimal_config["cameras"]["back_door"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        self.minimal_config["cameras"]["front_door"]["record"] = {"enabled": True}
        self.minimal_config["auth"] = {
            "roles": {"limited_guard": ["front_door"]},
        }
        self.app = super().create_app(enforce_default_admin=True)
        self.app.config_publisher = MagicMock()

        User.create(
            username="admin",
            role="admin",
            password_hash="x$y$z$w",
            password_changed_at=datetime.now(),
            notification_tokens=[],
        )
        User.create(
            username="bob",
            role="viewer",
            password_hash="x$y$z$w",
            password_changed_at=datetime.now(),
            notification_tokens=[],
        )

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _config_yaml(self, overrides: dict | None = None) -> str:
        config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                    "record": {"enabled": True},
                },
                "back_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
            },
        }
        if overrides:
            config["cameras"]["front_door"].update(overrides)
        import io

        import ruamel.yaml

        yaml = ruamel.yaml.YAML()
        stream = io.StringIO()
        yaml.dump(config, stream)
        return stream.getvalue()

    def _write_config_file(self) -> str:
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        f.write(self._config_yaml())
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    # ── Users: what the owner may do ───────────────────────────────────

    def test_owner_can_list_users(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/users", headers=OWNER_HEADERS)
        assert response.status_code == 200
        names = [u["username"] for u in response.json()]
        assert "admin" in names and "bob" in names

    def test_owner_can_create_viewer_user(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/users",
                headers=OWNER_HEADERS,
                json={
                    "username": "carol",
                    "password": "averylongpassword",
                    "role": "viewer",
                },
            )
        assert response.status_code == 200
        assert User.get_by_id("carol").role == "viewer"

    def test_owner_can_change_role_of_non_admin(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/users/bob/role", headers=OWNER_HEADERS, json={"role": "limited_guard"}
            )
        assert response.status_code == 200
        assert User.get_by_id("bob").role == "limited_guard"

    def test_owner_can_delete_non_admin_user(self):
        with AuthTestClient(self.app) as client:
            response = client.delete("/users/bob", headers=OWNER_HEADERS)
        assert response.status_code == 200
        assert User.get_or_none(User.username == "bob") is None

    def test_owner_can_change_own_password(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/users/owner/password",
                headers=OWNER_HEADERS,
                json={"password": "newlongenoughpassword"},
            )
        assert response.status_code == 404  # owner account does not exist in db

    # ── Users: admin account protection ────────────────────────────────

    def test_owner_cannot_create_admin(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/users",
                headers=OWNER_HEADERS,
                json={
                    "username": "mallory",
                    "password": "averylongpassword",
                    "role": "admin",
                },
            )
        assert response.status_code == 403
        assert User.get_or_none(User.username == "mallory") is None

    def test_owner_cannot_grant_admin_role(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/users/bob/role", headers=OWNER_HEADERS, json={"role": "admin"}
            )
        assert response.status_code == 403
        assert User.get_by_id("bob").role == "viewer"

    def test_owner_cannot_change_admin_role(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/users/admin/role", headers=OWNER_HEADERS, json={"role": "viewer"}
            )
        assert response.status_code == 403
        assert User.get_by_id("admin").role == "admin"

    def test_owner_cannot_delete_admin(self):
        with AuthTestClient(self.app) as client:
            response = client.delete("/users/admin", headers=OWNER_HEADERS)
        assert response.status_code == 403
        assert User.get_by_id("admin") is not None

    def test_owner_cannot_reset_admin_password(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/users/admin/password",
                headers=OWNER_HEADERS,
                json={"password": "newlongenoughpassword"},
            )
        assert response.status_code == 403
        assert User.get_by_id("admin").password_hash == "x$y$z$w"

    # ── Settings: what the owner may do ────────────────────────────────

    def test_owner_can_save_config_without_retention_change(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml(
                        {"detect": {"height": 720, "width": 1280, "fps": 5}}
                    ),
                )
        assert response.status_code == 200

    def test_owner_can_set_benign_config(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "config_data": {"ui": {"timezone": "UTC"}},
                        "update_topic": "config/ui",
                        "requires_restart": 0,
                    },
                )
        assert response.status_code == 200

    def test_owner_can_restart(self):
        with patch("frigate.api.app.restart_frigate", return_value=None):
            with AuthTestClient(self.app) as client:
                response = client.post("/restart", headers=OWNER_HEADERS)
        assert response.status_code == 200

    def test_owner_can_use_camera_probe_endpoints(self):
        with (
            patch(
                "frigate.api.hardware.hwaccel_options",
                return_value=("", []),
            ),
            patch(
                "frigate.api.hardware.hardware_prober.probe",
                return_value=[],
            ),
        ):
            with AuthTestClient(self.app) as client:
                presets = client.get("/ffmpeg/presets", headers=OWNER_HEADERS)
                ffprobe = client.get("/ffprobe", headers=OWNER_HEADERS)
                onvif = client.get("/onvif/probe", headers=OWNER_HEADERS)
                keyframe = client.get("/keyframe_analysis", headers=OWNER_HEADERS)
                reolink = client.get("/reolink/detect", headers=OWNER_HEADERS)
                hwaccel = client.get("/hardware/hwaccel", headers=OWNER_HEADERS)
                hwprobe = client.get("/hardware/probe", headers=OWNER_HEADERS)

        assert presets.status_code == 200
        assert hwprobe.status_code == 200
        for response in (ffprobe, onvif, keyframe, reolink, hwaccel):
            assert response.status_code != 403

    # ── Settings: retention, recording and storage stay admin-only ─────

    def test_owner_cannot_shorten_retention_via_save(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml(
                        {"record": {"enabled": True, "continuous": {"days": 1}}}
                    ),
                )
        assert response.status_code == 403

    def test_owner_cannot_disable_recording_via_save(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml(
                        {"record": {"enabled": False, "continuous": {"days": 3}}}
                    ),
                )
        assert response.status_code == 403

    def test_owner_cannot_change_storage_path_via_save(self):
        config_path = self._write_config_file()
        changed = self._config_yaml() + "database:\n  path: /somewhere/else.db\n"
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=changed,
                )
        assert response.status_code == 403

    def test_owner_cannot_change_retention_via_set(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {"record": {"continuous": {"days": 1}}}
                            }
                        },
                        "update_topic": "config/record",
                        "requires_restart": 0,
                    },
                )
        assert response.status_code == 403

    def test_owner_cannot_disable_recording_via_set(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "config_data": {
                            "cameras": {"front_door": {"record": {"enabled": False}}}
                        },
                        "update_topic": "config/record",
                        "requires_restart": 0,
                    },
                )
        assert response.status_code == 403

    def test_owner_cannot_change_database_path_via_set(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "config_data": {"database": {"path": "/somewhere/else.db"}},
                        "update_topic": "config/database",
                        "requires_restart": 0,
                    },
                )
        assert response.status_code == 403

    # ── Video deletion stays admin-only, by every route ────────────────

    def _put_set(self, client, config_data):
        return client.put(
            "/config/set",
            headers=OWNER_HEADERS,
            json={
                "config_data": config_data,
                "update_topic": "config/test",
                "requires_restart": 0,
            },
        )

    def _assert_set_refused(self, config_data):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(client, config_data)
        assert response.status_code == 403, response.text[:200]

    def test_owner_cannot_change_global_record_via_set(self):
        self._assert_set_refused({"record": {"enabled": False}})
        self._assert_set_refused({"record": {"continuous": {"days": 1}}})

    def test_owner_cannot_disable_camera_via_set(self):
        self._assert_set_refused({"cameras": {"front_door": {"enabled": False}}})

    def test_owner_cannot_change_snapshot_retention_via_set(self):
        self._assert_set_refused(
            {"cameras": {"front_door": {"snapshots": {"retain": {"days": 1}}}}}
        )

    def test_owner_cannot_touch_auth_or_proxy_via_set(self):
        self._assert_set_refused({"auth": {"enabled": False}})
        self._assert_set_refused({"auth": {"reset_admin_password": True}})
        self._assert_set_refused({"auth": {"roles": {"guard": ["front_door"]}}})
        self._assert_set_refused({"proxy": {"default_role": "admin"}})
        self._assert_set_refused({"proxy": {"header_map": {"role": "x-role"}}})

    def test_owner_cannot_touch_system_surface_via_set(self):
        self._assert_set_refused({"environment_vars": {"FOO": "bar"}})
        self._assert_set_refused({"go2rtc": {"streams": {"cam": "exec:evil"}}})
        self._assert_set_refused({"ffmpeg": {"ffmpeg_path": "/bin/evil"}})
        self._assert_set_refused({"mqtt": {"host": "evil"}})

    def test_owner_cannot_change_export_or_ai_via_set(self):
        self._assert_set_refused(
            {"cameras": {"front_door": {"record": {"export": {"timelapse": 2}}}}}
        )
        self._assert_set_refused(
            {"cameras": {"front_door": {"genai": {"test": {"provider": "openai"}}}}}
        )

    def test_owner_cannot_change_ffmpeg_path_via_set(self):
        self._assert_set_refused(
            {"cameras": {"front_door": {"ffmpeg": {"path": "/bin/evil"}}}}
        )

    def test_owner_cannot_add_restricted_stream_source(self):
        with AuthTestClient(self.app) as client:
            for source in ("exec:echo owned", "echo:owned", "/etc/passwd"):
                with self.subTest(source=source):
                    response = client.put(
                        f"/go2rtc/streams/evil?src={source.replace(' ', '%20').replace(':', '%3A')}",
                        headers=OWNER_HEADERS,
                    )
                    assert response.status_code == 403, response.text[:200]

    def test_owner_can_add_camera_stream_source(self):
        with patch("frigate.api.camera.requests.put") as mock_put:
            mock_put.return_value.ok = True
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/go2rtc/streams/front_door_main?src=rtsp%3A%2F%2F10.0.0.1%3A554%2Fvideo",
                    headers=OWNER_HEADERS,
                )
        assert response.status_code == 200, response.text[:200]

    def test_owner_cannot_probe_local_file_via_ffprobe(self):
        with AuthTestClient(self.app) as client:
            for target in ("/etc/passwd", "exec:echo owned", "pipe:0"):
                with self.subTest(target=target):
                    response = client.get(
                        f"/ffprobe?paths={target.replace(':', '%3A').replace('/', '%2F')}",
                        headers=OWNER_HEADERS,
                    )
                    assert response.status_code == 403, response.text[:200]

    def test_owner_can_probe_camera_url_via_ffprobe(self):
        failed_probe = SimpleNamespace(returncode=1, stderr=b"unreachable", stdout=b"")
        with patch("frigate.api.camera.ffprobe_stream", return_value=failed_probe):
            with AuthTestClient(self.app) as client:
                response = client.get(
                    "/ffprobe?paths=rtsp%3A%2F%2F10.0.0.99%3A554%2Fvideo",
                    headers=OWNER_HEADERS,
                )
        assert response.status_code != 403

    def test_owner_cannot_snapshot_local_file(self):
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/ffprobe/snapshot?url=%2Fetc%2Fpasswd", headers=OWNER_HEADERS
            )
        assert response.status_code == 403

    def test_owner_cannot_use_custom_global_or_hwaccel_args_via_set(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {"ffmpeg": {"global_args": ["-i", "/etc/passwd"]}}
                }
            }
        )
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {"ffmpeg": {"hwaccel_args": "-init_hw_device vaapi"}}
                }
            }
        )

    def test_owner_can_use_preset_hwaccel_args_via_set(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {
                        "cameras": {
                            "front_door": {
                                "ffmpeg": {"hwaccel_args": "preset-intel-qsv-h264"}
                            }
                        }
                    },
                )
        assert response.status_code == 200, response.text[:200]

    def test_owner_can_add_wizard_style_camera_via_set(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {
                        "cameras": {
                            "garage": {
                                "ffmpeg": {
                                    "inputs": [
                                        {
                                            "path": "rtsp://10.0.0.9:554/video",
                                            "roles": ["detect"],
                                            "global_args": [],
                                            "hwaccel_args": [],
                                            "input_args": [],
                                        }
                                    ]
                                },
                                "detect": {"height": 1080, "width": 1920, "fps": 5},
                            }
                        }
                    },
                )
        assert response.status_code == 200, response.text[:200]

    def test_owner_cannot_set_local_camera_input_via_set(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [{"path": "/etc/passwd", "roles": ["detect"]}]
                        }
                    }
                }
            }
        )

    def test_owner_cannot_set_custom_ffmpeg_args_via_set(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "ffmpeg": {"input_args": "-f lavfi -i movie=/etc/passwd"}
                    }
                }
            }
        )

    def test_owner_can_resubmit_existing_camera_inputs_via_set(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {
                        "cameras": {
                            "front_door": {
                                "ffmpeg": {
                                    "inputs": [
                                        {
                                            "path": "rtsp://10.0.0.1:554/video",
                                            "roles": ["detect"],
                                        }
                                    ]
                                }
                            }
                        }
                    },
                )
        assert response.status_code == 200, response.text[:200]

    def test_owner_cannot_add_local_file_camera_via_save(self):
        config_path = self._write_config_file()

        def add_local_camera(config):
            config["cameras"]["garage"] = {
                "ffmpeg": {
                    "inputs": [
                        {"path": "/media/frigate/secret.mp4", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml_mutated(add_local_camera),
                )
        assert response.status_code == 403

    def test_owner_cannot_use_unknown_setting_via_set(self):
        self._assert_set_refused({"future_feature": {"enabled": True}})

    def _config_yaml_mutated(self, mutate) -> str:
        import io

        import ruamel.yaml

        yaml = ruamel.yaml.YAML()
        current = yaml.load(self._config_yaml())
        mutate(current)
        stream = io.StringIO()
        yaml.dump(current, stream)
        return stream.getvalue()

    def test_owner_can_add_camera_via_save(self):
        config_path = self._write_config_file()

        def add_camera(config):
            config["cameras"]["garage"] = {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml_mutated(add_camera),
                )
        assert response.status_code == 200, response.text[:200]

    def test_owner_cannot_remove_camera_via_save(self):
        config_path = self._write_config_file()

        def remove_camera(config):
            del config["cameras"]["back_door"]

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml_mutated(remove_camera),
                )
        assert response.status_code == 403

    def test_owner_cannot_add_unknown_section_via_save(self):
        config_path = self._write_config_file()

        def add_unknown(config):
            config["future_feature"] = {"enabled": True}

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml_mutated(add_unknown),
                )
        # the schema rejects unknown sections before the owner guard runs
        assert response.status_code in (400, 403), response.text[:200]

    def test_owner_cannot_delete_recordings(self):
        with AuthTestClient(self.app) as client:
            response = client.delete(
                "/recordings/start/0/end/99999", headers=OWNER_HEADERS
            )
        assert response.status_code == 403

    def test_owner_cannot_delete_event(self):
        super().insert_mock_event("event1", camera="front_door")
        with AuthTestClient(self.app) as client:
            response = client.delete("/events/event1", headers=OWNER_HEADERS)
        assert response.status_code == 403

    def test_owner_cannot_bulk_delete_exports(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/exports/delete", headers=OWNER_HEADERS, json={"ids": ["x"]}
            )
        assert response.status_code == 403

    def test_owner_cannot_delete_case(self):
        ExportCase.create(
            id="case1", name="c", description="", created_at=10, updated_at=10
        )
        with AuthTestClient(self.app) as client:
            response = client.delete("/cases/case1", headers=OWNER_HEADERS)
        assert response.status_code == 403

    def test_owner_cannot_delete_camera(self):
        with AuthTestClient(self.app) as client:
            response = client.delete("/cameras/front_door", headers=OWNER_HEADERS)
        assert response.status_code == 403
        assert "front_door" in self.app.frigate_config.cameras

    def test_owner_cannot_use_chat_tools(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/chat/tools", headers=OWNER_HEADERS)
        assert response.status_code == 403

    # ── Viewer and custom roles gain nothing ───────────────────────────

    def test_viewer_cannot_manage_users_or_settings(self):
        with AuthTestClient(self.app) as client:
            users = client.get("/users", headers=VIEWER_HEADERS)
            create = client.post(
                "/users",
                headers=VIEWER_HEADERS,
                json={
                    "username": "dave",
                    "password": "averylongpassword",
                    "role": "viewer",
                },
            )
            save = client.post(
                "/config/save?save_option=none",
                headers=VIEWER_HEADERS,
                content=self._config_yaml(),
            )
            probe = client.get("/ffmpeg/presets", headers=VIEWER_HEADERS)
            restart = client.post("/restart", headers=VIEWER_HEADERS)
        assert users.status_code == 403
        assert create.status_code == 403
        assert save.status_code == 403
        assert probe.status_code == 403
        assert restart.status_code == 403

    def test_custom_role_cannot_manage_users_or_settings(self):
        with AuthTestClient(self.app) as client:
            users = client.get("/users", headers=LIMITED_HEADERS)
            save = client.post(
                "/config/save?save_option=none",
                headers=LIMITED_HEADERS,
                content=self._config_yaml(),
            )
            probe = client.get("/ffprobe", headers=LIMITED_HEADERS)
        assert users.status_code == 403
        assert save.status_code == 403
        assert probe.status_code == 403

    # ── Admin keeps full rights ────────────────────────────────────────

    def test_admin_can_create_admin_and_change_retention(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                create = client.post(
                    "/users",
                    json={
                        "username": "second_admin",
                        "password": "averylongpassword",
                        "role": "admin",
                    },
                )
                save = client.post(
                    "/config/save?save_option=none",
                    content=self._config_yaml(
                        {"record": {"enabled": True, "continuous": {"days": 1}}}
                    ),
                )
        assert create.status_code == 200
        assert save.status_code == 200


if __name__ == "__main__":
    unittest.main()
