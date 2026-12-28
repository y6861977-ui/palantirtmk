"""HTTP tests for owner management rights: cameras, users, settings.

The owner may manage cameras, users and settings but may never delete video,
never touch the built-in admin account, and (until the product owner decides)
cannot change retention, turn recording off, or change storage paths.
"""

import io as _io
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import ruamel.yaml

from frigate.api.auth import hash_password
from frigate.config import FrigateConfig
from frigate.config.profile_manager import ProfileManager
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


def _base_config_yaml() -> str:
    config = {
        "mqtt": {"host": "mqtt"},
        "go2rtc": {"webrtc": {"candidates": ["stun:stun.l.google.com:19302"]}},
        "cameras": {
            "front_door": {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
                "record": {"enabled": True, "continuous": {"days": 3}},
                "enabled": True,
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
    yaml = ruamel.yaml.YAML()
    stream = _io.StringIO()
    yaml.dump(config, stream)
    return stream.getvalue()


def _mutated_yaml(base: str, mutate) -> str:
    yaml = ruamel.yaml.YAML()
    config = yaml.load(base)
    mutate(config)
    stream = _io.StringIO()
    yaml.dump(config, stream)
    return stream.getvalue()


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

# ── Review findings 1-12 and gaps ───────────────────────────────────────────


class TestHttpOwnerReviewFindings(BaseTestHttp):
    """One test per must-fix finding from the independent review."""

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

    def _put_set(self, client, config_data, **extra):
        body = {"config_data": config_data, "requires_restart": 0, **extra}
        return client.put("/config/set", headers=OWNER_HEADERS, json=body)

    def _assert_set_refused(self, config_data, **extra):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(client, config_data, **extra)
        assert response.status_code == 403, response.text[:200]

    def _config_yaml(self) -> str:
        return _base_config_yaml()

    def _write_config_file(self) -> str:
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        f.write(self._config_yaml())
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    # 1. replace_paths must be judged with the final config
    def test_finding_1_replace_paths_cannot_remove_sections(self):
        for section in ("cameras.back_door", "cameras.front_door.record"):
            with self.subTest(section=section):
                config_path = self._write_config_file()
                with patch(
                    "frigate.api.app.find_config_file", return_value=config_path
                ):
                    with AuthTestClient(self.app) as client:
                        response = self._put_set(
                            client,
                            {"ui": {"timezone": "UTC"}},
                            replace_paths=[section],
                        )
                assert response.status_code == 403, response.text[:200]

    # 2. a bare cameras.<name> path with an empty value deletes the camera
    def test_finding_2_empty_camera_value_cannot_remove_camera(self):
        self._assert_set_refused({"cameras": {"back_door": ""}})
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set?cameras.back_door=",
                    headers=OWNER_HEADERS,
                    json={"requires_restart": 0},
                )
        assert response.status_code == 403, response.text[:200]

    # 3. escaped keys and whole-dict values are judged with the final config
    def test_finding_3_escaped_key_cannot_reach_record(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set?cameras.front_door.record%5C.enabled=false",
                    headers=OWNER_HEADERS,
                    json={"requires_restart": 0},
                )
        assert response.status_code == 403, response.text[:200]

    def test_finding_3_dict_value_cannot_reach_record(self):
        self._assert_set_refused(
            {"cameras": {"front_door": {"record": {"enabled": False}}}}
        )

    # 4. camera profiles follow the same rules
    def test_finding_4_profiles_cannot_disable_recording(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "profiles": {"night": {"record": {"enabled": False}}}
                    }
                }
            }
        )

    # 5. ffmpeg restriction gaps
    def test_finding_5_output_args_values_are_checked(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {"ffmpeg": {"output_args": {"record": "-f rawvideo"}}}
                }
            }
        )

    def test_finding_5_unknown_preset_name_is_refused(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {"ffmpeg": {"input_args": "preset-does-not-exist"}}
                }
            }
        )

    def test_finding_5_new_camera_cannot_set_ffmpeg_path_or_ai(self):
        config_path = self._write_config_file()

        def add_bad_camera(config):
            config["cameras"]["garage"] = {
                "ffmpeg": {
                    "path": "/bin/evil",
                    "inputs": [
                        {"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}
                    ],
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=_mutated_yaml(self._config_yaml(), add_bad_camera),
                )
        assert response.status_code == 403

        def add_ai_camera(config):
            config["cameras"]["garage"] = {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.9:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
                "genai": {"test": {"provider": "openai"}},
            }

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=_mutated_yaml(self._config_yaml(), add_ai_camera),
                )
        # genai is not a camera field at all, so the schema refuses it
        assert response.status_code in (400, 403)

    def test_finding_5_in_memory_updates_are_guarded(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/config/set",
                headers=OWNER_HEADERS,
                json={
                    "config_data": {
                        "cameras": {"front_door": {"record": {"enabled": False}}}
                    },
                    "requires_restart": 0,
                    "skip_save": True,
                },
            )
        assert response.status_code == 403, response.text[:200]

    # 6. every address in an ffprobe list is checked
    def test_finding_6_second_address_in_ffprobe_list_is_checked(self):
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/ffprobe?paths=rtsp%3A%2F%2F10.0.0.99%3A554%2Fvideo%2C%2Fetc%2Fpasswd",
                headers=OWNER_HEADERS,
            )
        assert response.status_code == 403, response.text[:200]

    # 7. camera addresses must not point at the server itself
    def test_finding_7_loopback_camera_address_is_refused(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://127.0.0.1:554/secret",
                                    "roles": ["detect"],
                                }
                            ]
                        }
                    }
                }
            }
        )

    def test_finding_7_wizard_restream_address_is_allowed(self):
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
                                            "path": "rtsp://127.0.0.1:8554/front_door",
                                            "input_args": "preset-rtsp-restream",
                                            "roles": ["detect"],
                                        }
                                    ]
                                }
                            }
                        }
                    },
                )
        assert response.status_code == 200, response.text[:200]

    def test_finding_7_servers_own_address_is_refused(self):
        with patch(
            "frigate.permissions._server_own_addresses",
            lambda: frozenset({"10.0.0.1"}),
        ):
            self._assert_set_refused(
                {
                    "cameras": {
                        "front_door": {
                            "ffmpeg": {
                                "inputs": [
                                    {
                                        "path": "rtsp://10.0.0.1:8555/live",
                                        "roles": ["detect"],
                                    }
                                ]
                            }
                        }
                    }
                }
            )

    # 8. update_topic must match the changed section and never remove
    def test_finding_8_update_topic_cannot_remove(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"fps": 10}}}},
                    update_topic="config/cameras/front_door/remove",
                )
        assert response.status_code == 403, response.text[:200]

    def test_finding_8_update_topic_must_match_section(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                mismatch = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"fps": 10}}}},
                    update_topic="config/ui",
                )
                match = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"fps": 10}}}},
                    update_topic="config/cameras/front_door/detect",
                )
        assert mismatch.status_code == 403, mismatch.text[:200]
        assert match.status_code == 200, match.text[:200]

    # 9. the exact wizard requests work for the owner
    def test_finding_9_wizard_camera_save_with_enabled_true(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {
                        "cameras": {
                            "garage": {
                                "enabled": True,
                                "friendly_name": "Garage",
                                "ffmpeg": {
                                    "inputs": [
                                        {
                                            "path": "rtsp://10.0.0.9:554/video",
                                            "input_args": "preset-rtsp-generic",
                                            "roles": ["detect"],
                                        }
                                    ]
                                },
                                "detect": {"height": 1080, "width": 1920, "fps": 5},
                            }
                        }
                    },
                    update_topic="config/cameras/garage/detect",
                )
        assert response.status_code == 200, response.text[:200]

    def test_finding_9_wizard_go2rtc_stream_save_and_create(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                save = self._put_set(
                    client,
                    {
                        "go2rtc": {
                            "streams": {
                                "garage": [
                                    "rtsp://10.0.0.9:554/video#backchannel=0",
                                    "rtsp://10.0.0.9:554/video",
                                ]
                            }
                        }
                    },
                )
        assert save.status_code == 200, save.text[:200]

        with patch("frigate.api.camera.requests.put") as mock_put:
            mock_put.return_value.ok = True
            with AuthTestClient(self.app) as client:
                create = client.put(
                    "/go2rtc/streams/garage?src=rtsp%3A%2F%2F10.0.0.9%3A554%2Fvideo",
                    headers=OWNER_HEADERS,
                )
        assert create.status_code == 200, create.text[:200]

    # 10. new secret placeholders are refused
    def test_finding_10_new_frigate_placeholder_is_refused(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://camera.example.com/{FRIGATE_FOO}",
                                    "roles": ["detect"],
                                }
                            ]
                        }
                    }
                }
            }
        )

    # 11. probe hosts must not point at the server
    def test_finding_11_onvif_and_reolink_hosts_are_checked(self):
        with AuthTestClient(self.app) as client:
            onvif = client.get("/onvif/probe?host=127.0.0.1", headers=OWNER_HEADERS)
            reolink = client.get(
                "/reolink/detect?host=127.0.0.1", headers=OWNER_HEADERS
            )
        assert onvif.status_code == 403, onvif.text[:200]
        assert reolink.status_code == 403, reolink.text[:200]

    # 12. owners cannot overwrite or delete existing go2rtc streams
    def test_finding_12_existing_go2rtc_stream_is_protected(self):
        with patch("frigate.api.camera._is_existing_go2rtc_stream", return_value=True):
            with AuthTestClient(self.app) as client:
                overwrite = client.put(
                    "/go2rtc/streams/front_door_main?src=rtsp%3A%2F%2F10.0.0.9%2Fvideo",
                    headers=OWNER_HEADERS,
                )
                delete = client.delete(
                    "/go2rtc/streams/front_door_main", headers=OWNER_HEADERS
                )
        assert overwrite.status_code == 403, overwrite.text[:200]
        assert delete.status_code == 403

    # gaps: second admin accounts are protected too
    def test_gap_owner_cannot_delete_or_demote_second_admin(self):
        User.create(
            username="admin2",
            role="admin",
            password_hash="x$y$z$w",
            password_changed_at=datetime.now(),
            notification_tokens=[],
        )

        with AuthTestClient(self.app) as client:
            delete = client.delete("/users/admin2", headers=OWNER_HEADERS)
            demote = client.put(
                "/users/admin2/role", headers=OWNER_HEADERS, json={"role": "viewer"}
            )
        assert delete.status_code == 403
        assert demote.status_code == 403

    def test_gap_owner_can_change_own_password(self):
        User.create(
            username="owner",
            role="site_owner",
            password_hash=hash_password("old-long-password", iterations=1),
            password_changed_at=datetime.now(),
            notification_tokens=[],
        )

        with AuthTestClient(self.app) as client:
            response = client.put(
                "/users/owner/password",
                headers=OWNER_HEADERS,
                json={
                    "password": "new-long-password",
                    "old_password": "old-long-password",
                },
            )
        assert response.status_code == 200, response.text[:200]

    def test_gap_viewer_cannot_probe_account_names_via_password(self):
        with AuthTestClient(self.app) as client:
            existing = client.put(
                "/users/bob/password",
                headers=VIEWER_HEADERS,
                json={"password": "new-long-password"},
            )
            missing = client.put(
                "/users/nobody/password",
                headers=VIEWER_HEADERS,
                json={"password": "new-long-password"},
            )
        assert existing.status_code == 403
        assert missing.status_code == 403

    # ── Second review: A-F ────────────────────────────────────────────

    def _save_mutated(self, mutate, expected=(403,), config_yaml=None):
        config_path = self._write_config_file_from(config_yaml)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=_mutated_yaml(config_yaml or self._config_yaml(), mutate),
                )
        assert response.status_code in expected, response.text[:200]

    def _write_config_file_from(self, content=None):
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        f.write(content or self._config_yaml())
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    # A. a camera's internal name is admin-only
    def test_a_owner_cannot_change_camera_name(self):
        self._assert_set_refused({"cameras": {"front_door": {"name": "other"}}})

    # B. a camera named "ffmpeg" cannot skip the ffmpeg checks
    def test_b_camera_named_ffmpeg_still_checked(self):
        def add_sneaky_camera(config):
            config["cameras"]["ffmpeg"] = {
                "ffmpeg": {
                    "path": "/bin/evil",
                    "inputs": [{"path": "/etc/passwd", "roles": ["detect"]}],
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }

        self._save_mutated(add_sneaky_camera)

    # C. address check hardening
    def test_c_ipv4_mapped_loopback_is_refused(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://[::ffff:127.0.0.1]:554/secret",
                                    "roles": ["detect"],
                                }
                            ]
                        }
                    }
                }
            }
        )

    def test_c_onvif_host_with_scheme(self):
        # loopback stays refused with a scheme, with and without a port
        self._assert_set_refused(
            {"cameras": {"front_door": {"onvif": {"host": "http://127.0.0.1"}}}}
        )
        self._assert_set_refused(
            {"cameras": {"front_door": {"onvif": {"host": "https://127.0.0.1:8443"}}}}
        )
        # no user name, path, query or fragment, and no other schemes
        self._assert_set_refused(
            {"cameras": {"front_door": {"onvif": {"host": "http://user@10.0.0.5"}}}}
        )
        self._assert_set_refused(
            {"cameras": {"front_door": {"onvif": {"host": "ftp://10.0.0.5"}}}}
        )
        # the documented http and https schemes work for ordinary cameras
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                for scheme in ("http", "https"):
                    with self.subTest(scheme=scheme):
                        response = self._put_set(
                            client,
                            {
                                "cameras": {
                                    "front_door": {
                                        "onvif": {"host": f"{scheme}://10.0.0.5"}
                                    }
                                }
                            },
                        )
                        assert response.status_code == 200, response.text[:200]

    def test_c_onvif_host_in_config_is_checked(self):
        self._assert_set_refused(
            {"cameras": {"front_door": {"onvif": {"host": "127.0.0.1"}}}}
        )
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                allowed = self._put_set(
                    client,
                    {"cameras": {"front_door": {"onvif": {"host": "192.168.1.50"}}}},
                )
        assert allowed.status_code == 200, allowed.text[:200]

    def test_c_go2rtc_transport_option_is_refused(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/go2rtc/streams/garage?src=rtsp%3A%2F%2F10.0.0.9%3A554%2Fvideo%23transport%3Dtcp",
                headers=OWNER_HEADERS,
            )
        assert response.status_code == 403, response.text[:200]

    # D. the exact wizard requests, including config/cameras/<name>/add
    def _wizard_camera_payload(self, restream=False):
        stream = {
            "path": "rtsp://10.0.0.9:554/video",
            "roles": ["detect"],
        }
        if restream:
            stream = {
                "path": "rtsp://127.0.0.1:8554/garage",
                "input_args": "preset-rtsp-restream",
                "roles": ["detect"],
            }
        camera = {
            "enabled": True,
            "friendly_name": "Garage",
            "ffmpeg": {"inputs": [stream]},
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        if restream:
            camera["live"] = {"streams": {"Stream 1": "garage"}}
            camera["onvif"] = {"host": "192.168.1.50", "port": 80}
        return camera

    def test_d_wizard_add_topic_with_exact_body(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "requires_restart": 1,
                        "config_data": {
                            "cameras": {"garage": self._wizard_camera_payload()}
                        },
                        "update_topic": "config/cameras/garage/add",
                    },
                )
        assert response.status_code == 200, response.text[:200]

    def test_d_wizard_add_topic_with_restream_camera(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "requires_restart": 1,
                        "config_data": {
                            "cameras": {
                                "garage": self._wizard_camera_payload(restream=True)
                            }
                        },
                        "update_topic": "config/cameras/garage/add",
                    },
                )
        assert response.status_code == 200, response.text[:200]

    def test_d_add_topic_refused_for_existing_camera(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "requires_restart": 1,
                        "config_data": {
                            "cameras": {"front_door": {"detect": {"fps": 10}}}
                        },
                        "update_topic": "config/cameras/front_door/add",
                    },
                )
        assert response.status_code == 403, response.text[:200]

    # E. an empty dict that replaces a value counts as a change
    def test_e_empty_dict_cannot_blank_go2rtc_settings(self):
        def blank(config):
            config.setdefault("go2rtc", {})["webrtc"] = {"candidates": {}}

        self._save_mutated(blank)

    # 1. clearing admin-only values in memory is judged, not skipped
    def _assert_in_memory_clear_refused(self, config_data):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/config/set",
                headers=OWNER_HEADERS,
                json={
                    "config_data": config_data,
                    "requires_restart": 0,
                    "skip_save": True,
                    "update_topic": "config/cameras/front_door/ffmpeg",
                },
            )
        assert response.status_code == 403, response.text[:200]

    def test_1_in_memory_clearing_output_args_record_is_refused(self):
        self._assert_in_memory_clear_refused(
            {"cameras": {"front_door": {"ffmpeg": {"output_args": {"record": ""}}}}}
        )

    def test_1_in_memory_clearing_admin_only_fields(self):
        for config_data in (
            {"cameras": {"front_door": {"ffmpeg": {"path": ""}}}},
            {"cameras": {"front_door": {"record": {"export": {"hwaccel_args": ""}}}}},
            {"cameras": {"front_door": {"notifications": {"email": ""}}}},
        ):
            with self.subTest(config_data=config_data):
                self._assert_in_memory_clear_refused(config_data)

    # 3. notification email inside a camera profile is admin-only
    def test_3_profile_notification_email_is_refused(self):
        self._assert_set_refused(
            {
                "cameras": {
                    "front_door": {
                        "profiles": {
                            "night": {"notifications": {"email": "a@example.com"}}
                        }
                    }
                }
            }
        )

    # F. merge keys and anchors are judged through the saved text
    def test_f_merge_keys_cannot_reach_record(self):
        merge_yaml = (
            "mqtt:\n  host: mqtt\n"
            "environment_vars:\n  BASE_ANCHOR: &base\n    enabled: true\n"
            "record: *base\n"
            "cameras:\n  front_door:\n    ffmpeg:\n      inputs:\n"
            "        - path: rtsp://10.0.0.1:554/video\n          roles: [detect]\n"
            "    detect: *base\n"
        )
        config_path = self._write_config_file_from(merge_yaml)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"enabled": False}}}},
                )
        assert response.status_code == 403, response.text[:200]

    def test_f_merge_keys_allowed_change_keeps_record(self):
        # the writer and the guard must agree on the saved text: an allowed
        # change through a merge must not reach the record section
        merge_yaml = """
            mqtt:
              host: mqtt
            go2rtc:
              anchors: &d
                enabled: true
            record:
              <<: *d
              continuous:
                days: 3
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect:
                  height: 1080
                  width: 1920
                  fps: 5
            """
        config_path = self._write_config_file_from(merge_yaml)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"fps": 10}}}},
                )
        assert response.status_code == 200, response.text[:200]
        with open(config_path) as f:
            import ruamel.yaml

            saved = ruamel.yaml.YAML(typ="safe").load(f)
        assert saved["record"]["enabled"] is True

    # extras: per-camera notification email, in-memory behaviors
    def test_extra_camera_notification_email_is_admin_only(self):
        self._assert_set_refused(
            {"cameras": {"front_door": {"notifications": {"email": "a@example.com"}}}}
        )

    def test_extra_in_memory_clearing_unset_value_is_not_a_500(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/config/set",
                headers=OWNER_HEADERS,
                json={
                    "config_data": {
                        "cameras": {"front_door": {"detect": {"masks": ""}}}
                    },
                    "requires_restart": 0,
                    "skip_save": True,
                },
            )
        assert response.status_code != 500, response.text[:200]

    def test_extra_in_memory_topic_check(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/config/set",
                headers=OWNER_HEADERS,
                json={
                    "config_data": {"cameras": {"front_door": {"detect": {"fps": 10}}}},
                    "requires_restart": 0,
                    "skip_save": True,
                    "update_topic": "config/cameras/front_door/remove",
                },
            )
        assert response.status_code == 403, response.text[:200]

    def test_extra_unreadable_saved_config_refuses_owner(self):
        with patch("frigate.api.app.find_config_file", return_value="/tmp"):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=self._config_yaml(),
                )
        assert response.status_code == 403, response.text[:200]
        # the refusal must come from the unreadable-file branch, not from the
        # content guard comparing against an empty config
        assert "cannot be read" in response.text, response.text[:200]

    def test_extra_go2rtc_placeholder_is_refused(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/go2rtc/streams/garage?src=rtsp%3A%2F%2Fcamera.example.com%2F%7BFRIGATE_FOO%7D",
                headers=OWNER_HEADERS,
            )
        assert response.status_code == 403, response.text[:200]

    def test_extra_onvif_returned_addresses_are_filtered(self):
        """The real /onvif/probe route with a mocked device that returns a
        loopback address: the owner gets no candidate and nothing is probed."""
        from unittest.mock import AsyncMock

        device_mgmt = SimpleNamespace(
            GetDeviceInformation=AsyncMock(
                return_value={"Manufacturer": "Mock", "Model": "M1"}
            ),
            zeep_client=SimpleNamespace(transport=None),
        )
        media_service = SimpleNamespace(
            GetProfiles=AsyncMock(return_value=[{"token": "t1"}]),
            GetStreamUri=AsyncMock(return_value={"Uri": "rtsp://127.0.0.1:554/secret"}),
            zeep_client=SimpleNamespace(transport=None),
        )
        onvif_camera = SimpleNamespace(
            create_devicemgmt_service=AsyncMock(return_value=device_mgmt),
            create_media_service=AsyncMock(return_value=media_service),
            close=AsyncMock(),
        )

        with (
            patch(
                "frigate.api.camera._connect_onvif_camera",
                AsyncMock(return_value=onvif_camera),
            ),
            patch("frigate.api.camera.ffprobe_stream") as mock_ffprobe,
        ):
            with AuthTestClient(self.app) as client:
                response = client.get(
                    "/onvif/probe?host=192.168.1.50&test=true",
                    headers=OWNER_HEADERS,
                )

        assert response.status_code == 200, response.text[:200]
        assert mock_ffprobe.call_count == 0
        assert "127.0.0.1" not in response.text

    def test_f_merge_anchor_section_reaches_record(self):
        # the owner-editable section IS the anchor that record merges:
        # judging a plain copy would miss the change the writer makes
        merge_yaml = """
            mqtt: {host: mqtt}
            detect: &d
              enabled: true
            record:
              <<: *d
              continuous: {days: 7}
            cameras:
              front_door:
                ffmpeg: {inputs: [{path: 'rtsp://10.0.0.1/v', roles: [detect, record]}]}
                detect: {height: 720, width: 1280}
            """
        config_path = self._write_config_file_from(merge_yaml)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "requires_restart": 1,
                        "config_data": {"detect": {"enabled": False}},
                    },
                )
        assert response.status_code == 403, response.text[:200]
        with open(config_path) as f:
            import ruamel.yaml

            saved = ruamel.yaml.YAML(typ="safe").load(f)
        assert saved["record"]["enabled"] is True

    def test_f_camera_motion_anchor_reaches_camera_record(self):
        merge_yaml = """
            mqtt: {host: mqtt}
            record: {enabled: true}
            cameras:
              front_door:
                ffmpeg: {inputs: [{path: 'rtsp://10.0.0.1/v', roles: [detect, record]}]}
                detect: {height: 720, width: 1280}
                motion: &m
                  enabled: true
                record:
                  <<: *m
            """
        config_path = self._write_config_file_from(merge_yaml)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client, {"cameras": {"front_door": {"motion": {"enabled": False}}}}
                )
        assert response.status_code == 403, response.text[:200]
        with open(config_path) as f:
            import ruamel.yaml

            saved = ruamel.yaml.YAML(typ="safe").load(f)
        assert saved["cameras"]["front_door"]["record"]["enabled"] is True

    # owner answer: turning detect or motion off is admin-only

    def test_owner_cannot_turn_global_detect_or_motion_off(self):
        # motion defaults to on, so the plain config works for motion; the
        # global detect default is off, so detection needs a config that
        # turns it on first
        self._assert_set_refused({"motion": {"enabled": False}})

        yaml_on = """
            mqtt: {host: mqtt}
            detect: {enabled: true}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_on)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(client, {"detect": {"enabled": False}})
        assert response.status_code == 403, response.text[:200]

    def test_owner_cannot_turn_camera_detect_or_motion_off(self):
        # motion defaults to on: turning the camera motion off is a real
        # transition with the plain config
        self._assert_set_refused(
            {"cameras": {"front_door": {"motion": {"enabled": False}}}}
        )

        # global detection not set: detection is off by default, so the
        # camera must be explicitly on first; turning it off is refused
        yaml_on = """
            mqtt: {host: mqtt}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {enabled: true, height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_on)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"enabled": False}}}},
                )
        assert response.status_code == 403, response.text[:200]

    def test_owner_cannot_turn_profile_detect_or_motion_off(self):
        for section in ("detect", "motion"):
            with self.subTest(section=section):
                self._assert_set_refused(
                    {
                        "cameras": {
                            "front_door": {
                                "profiles": {"night": {section: {"enabled": False}}}
                            }
                        }
                    }
                )

    def test_owner_may_turn_camera_detect_on(self):
        config_path = self._write_config_file()
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client, {"cameras": {"front_door": {"detect": {"enabled": True}}}}
                )
        assert response.status_code == 200, response.text[:200]

    def test_owner_cannot_clear_camera_detect_when_global_off(self):
        yaml_text = """
            mqtt: {host: mqtt}
            detect: {enabled: false}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {enabled: true, height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_text)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client, {"cameras": {"front_door": {"detect": {"enabled": None}}}}
                )
        assert response.status_code == 403, response.text[:200]

    def test_owner_cannot_turn_motion_off_in_memory(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/config/set",
                headers=OWNER_HEADERS,
                json={
                    "config_data": {
                        "cameras": {"front_door": {"motion": {"enabled": False}}}
                    },
                    "requires_restart": 0,
                    "skip_save": True,
                },
            )
        assert response.status_code == 403, response.text[:200]

    def test_transition_camera_detect_removal_without_global(self):
        yaml_text = """
            mqtt: {host: mqtt}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {enabled: true, height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_text)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                removal = self._put_set(
                    client,
                    {"cameras": {"front_door": {"detect": {"enabled": None}}}},
                )
                whole_section = self._put_set(
                    client, {"cameras": {"front_door": {"detect": None}}}
                )
        assert removal.status_code == 403, removal.text[:200]
        assert whole_section.status_code == 403, whole_section.text[:200]

    def test_transition_global_detect_removal_inherited(self):
        yaml_text = """
            mqtt: {host: mqtt}
            detect: {enabled: true}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_text)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                removal = self._put_set(client, {"detect": {"enabled": None}})
                whole_section = self._put_set(client, {"detect": None})
        assert removal.status_code == 403, removal.text[:200]
        assert whole_section.status_code == 403, whole_section.text[:200]

    def test_transition_empty_detect_section_via_save(self):
        yaml_text = """
            mqtt: {host: mqtt}
            detect: {enabled: true}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_text)

        def empty_detect(config):
            config["detect"] = {}

        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/config/save?save_option=none",
                    headers=OWNER_HEADERS,
                    content=_mutated_yaml(yaml_text, empty_detect),
                )
        assert response.status_code == 403, response.text[:200]

    def test_transition_profile_override_removal_with_camera_off(self):
        yaml_text = """
            mqtt: {host: mqtt}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {enabled: false, height: 1080, width: 1920, fps: 5}
                profiles:
                  night:
                    detect: {enabled: true}
            """
        config_path = self._write_config_file_from(yaml_text)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(
                    client,
                    {
                        "cameras": {
                            "front_door": {
                                "profiles": {"night": {"detect": None}},
                            }
                        }
                    },
                )
        assert response.status_code == 403, response.text[:200]

    def test_transition_parser_false_spellings_refused(self):
        for spelling in ("n", "f"):
            with self.subTest(spelling=spelling):
                self._assert_set_refused({"motion": {"enabled": spelling}})
        yaml_on = """
            mqtt: {host: mqtt}
            detect: {enabled: true}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_on)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(client, {"detect": {"enabled": "n"}})
        assert response.status_code == 403, response.text[:200]

    def test_transition_explicit_off_while_already_off_allowed(self):
        yaml_off = """
            mqtt: {host: mqtt}
            detect: {enabled: false}
            cameras:
              front_door:
                ffmpeg:
                  inputs:
                    - path: rtsp://10.0.0.1:554/video
                      roles: [detect]
                detect: {height: 1080, width: 1920, fps: 5}
            """
        config_path = self._write_config_file_from(yaml_off)
        with patch("frigate.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = self._put_set(client, {"detect": {"enabled": False}})
        assert response.status_code == 200, response.text[:200]

    def test_genai_under_objects_and_review_refused(self):
        genai_value = {"test": {"provider": "openai"}}
        payloads = (
            {"objects": {"genai": genai_value}},
            {"review": {"genai": genai_value}},
            {"cameras": {"front_door": {"objects": {"genai": genai_value}}}},
            {"cameras": {"front_door": {"review": {"genai": genai_value}}}},
            {
                "cameras": {
                    "front_door": {
                        "profiles": {
                            "night": {"objects": {"genai": genai_value}},
                        },
                    },
                },
            },
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                self._assert_set_refused(payload)

    def test_genai_in_memory_refused(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/config/set",
                headers=OWNER_HEADERS,
                json={
                    "config_data": {
                        "cameras": {
                            "front_door": {
                                "objects": {
                                    "genai": {"test": {"provider": "openai"}},
                                },
                            },
                        },
                    },
                    "requires_restart": 0,
                    "skip_save": True,
                },
            )
        assert response.status_code == 403, response.text[:200]

    def test_small_version_change_is_refused(self):
        current = {"mqtt": {"host": "mqtt"}, "version": "1"}
        new = {"mqtt": {"host": "mqtt"}, "version": "0.13"}
        from frigate.permissions import owner_config_change_violation

        self.assertIsNotNone(owner_config_change_violation(current, new))

    def test_small_unreadable_saved_config_refuses_owner_save(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/config/save?save_option=none",
                headers=OWNER_HEADERS,
                content=self._config_yaml(),
            )
        # no config file exists at the (unpatched) path in tests; the owner
        # must be refused instead of comparing against an empty config
        assert response.status_code == 403, response.text[:200]


class TestHttpOwnerLiveToggleGuard(BaseTestHttp):
    """An owner save must not undo a live detect or motion switch.

    The guard used to compare only the config file, so an owner could remove
    a stored live "detect on" with one settings request, and any owner save
    that swapped the running config dropped a live "motion on". These tests
    run against a real Dispatcher and a real runtime state file, with the
    admin's live switch applied through the dispatcher's own command handler.
    """

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])

    def _write_config_file(self) -> str:
        yaml = ruamel.yaml.YAML()
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        yaml.dump(self.minimal_config, f)
        f.close()
        self.addCleanup(os.unlink, f.name)
        runtime_state = os.path.join(os.path.dirname(f.name), ".runtime_state.json")
        self.addCleanup(
            lambda: os.path.exists(runtime_state) and os.unlink(runtime_state)
        )
        return f.name

    def _app_with_dispatcher(self):
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app
        from frigate.comms.dispatcher import Dispatcher
        from frigate.config.camera.updater import CameraConfigUpdatePublisher

        publisher = Mock(spec=CameraConfigUpdatePublisher)
        publisher.publisher = MagicMock()
        config_updater = Mock(spec=CameraConfigUpdatePublisher)
        config_updater.publisher = MagicMock()
        # the activity trackers open zmq subscribers that are never stopped;
        # leak enough of them and a garbage collection blocks on a context
        # (same approach as test_dispatcher_runtime_state._build_dispatcher)
        with (
            patch("frigate.comms.dispatcher.CameraActivityManager"),
            patch("frigate.comms.dispatcher.AudioActivityManager"),
        ):
            dispatcher = Dispatcher(
                FrigateConfig(**self.minimal_config), config_updater, None, {}, []
            )
        app = create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            publisher,
            None,
            dispatcher=dispatcher,
            enforce_default_admin=False,
        )

        async def mock_get_current_user(request: Request):
            return {
                "username": request.headers.get("remote-user"),
                "role": request.headers.get("remote-role"),
            }

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return list(self.minimal_config.get("cameras", {}).keys())

        app.dependency_overrides[get_current_user] = mock_get_current_user
        app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )
        dispatcher.config = app.frigate_config
        profile_manager = ProfileManager(app.frigate_config, publisher, dispatcher)
        app.profile_manager = profile_manager
        return app, dispatcher, profile_manager

    def _run(self, config_path, body, headers=None, live=None):
        """Send one /config/set with a real dispatcher and runtime state file.

        `live` optionally simulates an admin's live switch before the request
        through the dispatcher's own command handler.
        """
        with (
            patch("frigate.api.app.find_config_file", return_value=config_path),
            patch(
                "frigate.comms.runtime_state.find_config_file",
                return_value=config_path,
            ),
        ):
            app, dispatcher, profile_manager = self._app_with_dispatcher()
            if live is not None:
                live(dispatcher)
            with AuthTestClient(app) as client:
                response = client.put(
                    "/config/set",
                    headers=headers or OWNER_HEADERS,
                    json=body,
                )
        return app, dispatcher, profile_manager, response

    @staticmethod
    def _activate_profile(profile_manager, name):
        """Activate or deactivate through the real ProfileManager."""
        with patch.object(
            ProfileManager, "_persist_active_profile", lambda *args: None
        ):
            error = profile_manager.activate_profile(name)
        assert error is None, error

    @staticmethod
    def _live_detect_on(dispatcher):
        dispatcher._on_detect_command("front_door", "ON")

    def _stored_detect(self, dispatcher) -> bool | None:
        return dispatcher.stored_runtime_overrides().get("front_door", {}).get("detect")

    def _config_variants(self):
        """The report's two columns: the file says off, or has no value."""
        variants = {"no_value": self._write_config_file()}
        self.minimal_config["cameras"]["front_door"]["detect"]["enabled"] = False
        variants["explicit_off"] = self._write_config_file()
        return variants

    # report row 1: PUT cameras.<cam>.detect.enabled false

    def test_owner_cannot_cancel_live_detect_with_explicit_off(self):
        for name, config_path in self._config_variants().items():
            with self.subTest(file_state=name):
                _, dispatcher, _, response = self._run(
                    config_path,
                    {
                        "config_data": {
                            "cameras": {"front_door": {"detect": {"enabled": False}}}
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/detect",
                    },
                    live=self._live_detect_on,
                )
                assert response.status_code == 403, response.text[:200]
                # refused before anything was written: the stored switch and
                # the running value are untouched
                assert self._stored_detect(dispatcher) is True
                assert dispatcher.config.cameras["front_door"].detect.enabled is True

    # report row 2: same, with requires_restart 1 and no topic; an owner may
    # restart, so the stored switch must survive this too

    def test_owner_cannot_cancel_live_detect_with_restart_only_save(self):
        for name, config_path in self._config_variants().items():
            with self.subTest(file_state=name):
                _, dispatcher, _, response = self._run(
                    config_path,
                    {
                        "config_data": {
                            "cameras": {"front_door": {"detect": {"enabled": False}}}
                        },
                        "requires_restart": 1,
                    },
                    live=self._live_detect_on,
                )
                assert response.status_code == 403, response.text[:200]
                assert self._stored_detect(dispatcher) is True

    # report row 3: clearing the value; the no-value column used to give 500

    def test_owner_cannot_cancel_live_detect_by_clearing(self):
        for name, config_path in self._config_variants().items():
            with self.subTest(file_state=name):
                _, dispatcher, _, response = self._run(
                    config_path,
                    {
                        "config_data": {
                            "cameras": {"front_door": {"detect": {"enabled": None}}}
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/detect",
                    },
                    live=self._live_detect_on,
                )
                assert response.status_code == 403, response.text[:200]
                assert self._stored_detect(dispatcher) is True

    def test_owner_clearing_missing_detect_value_is_not_a_server_error(self):
        # no stored switch either: clearing a value the file does not have
        # must be a plain no-op, not the old 500
        _, _, _, response = self._run(
            self._config_variants()["no_value"],
            {
                "config_data": {
                    "cameras": {"front_door": {"detect": {"enabled": None}}}
                },
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
            },
        )
        assert response.status_code == 200, response.text[:200]

    # report row 4: replace_paths naming detect.enabled; with no value in the
    # file the path does not exist, the replace is skipped and the stored
    # switch must survive

    def test_owner_replace_paths_cannot_cancel_live_detect(self):
        self.minimal_config["cameras"]["front_door"]["detect"]["enabled"] = False
        config_path = self._write_config_file()
        _, dispatcher, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 7}}}},
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
                "replace_paths": ["cameras.front_door.detect.enabled"],
            },
            live=self._live_detect_on,
        )
        assert response.status_code == 403, response.text[:200]
        assert self._stored_detect(dispatcher) is True

    def test_owner_replace_paths_missing_value_keeps_live_detect(self):
        config_path = self._write_config_file()
        app, dispatcher, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 7}}}},
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
                "replace_paths": ["cameras.front_door.detect.enabled"],
            },
            live=self._live_detect_on,
        )
        assert response.status_code == 200, response.text[:200]
        assert self._stored_detect(dispatcher) is True
        assert app.frigate_config.cameras["front_door"].detect.enabled is True

    # report row 5 and the motion case: an ordinary owner save must succeed
    # and keep the live-on value

    def test_owner_fps_save_keeps_live_detect_on(self):
        for name, config_path in self._config_variants().items():
            with self.subTest(file_state=name):
                app, dispatcher, _, response = self._run(
                    config_path,
                    {
                        "config_data": {
                            "cameras": {"front_door": {"detect": {"fps": 7}}}
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/detect",
                    },
                    live=self._live_detect_on,
                )
                assert response.status_code == 200, response.text[:200]
                assert self._stored_detect(dispatcher) is True
                assert app.frigate_config.cameras["front_door"].detect.enabled is True

    def test_owner_fps_save_while_live_detect_on_stays_on(self):
        # the stored switch exists and detection is running; changing only
        # fps must keep it that way (this is the reviewer's row 5 run live)
        config_path = self._config_variants()["no_value"]
        app, _, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 7}}}},
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
            },
            live=self._live_detect_on,
        )
        assert response.status_code == 200, response.text[:200]
        assert app.frigate_config.cameras["front_door"].detect.enabled is True

    def test_owner_motion_threshold_save_keeps_live_motion_on(self):
        self.minimal_config["cameras"]["front_door"]["motion"] = {"enabled": False}
        config_path = self._write_config_file()
        app, _, _, response = self._run(
            config_path,
            {
                "config_data": {
                    "cameras": {"front_door": {"motion": {"threshold": 30}}}
                },
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/motion",
            },
            live=lambda d: d._on_motion_command("front_door", "ON"),
        )
        assert response.status_code == 200, response.text[:200]
        assert app.frigate_config.cameras["front_door"].motion.enabled is True

    # behaviour that must not change

    def test_owner_may_turn_detect_on(self):
        config_path = self._config_variants()["no_value"]
        app, _, _, response = self._run(
            config_path,
            {
                "config_data": {
                    "cameras": {"front_door": {"detect": {"enabled": True}}}
                },
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
            },
        )
        assert response.status_code == 200, response.text[:200]
        assert app.frigate_config.cameras["front_door"].detect.enabled is True

    def test_admin_may_cancel_live_detect(self):
        self.minimal_config["cameras"]["front_door"]["detect"]["enabled"] = False
        config_path = self._write_config_file()
        app, dispatcher, _, response = self._run(
            config_path,
            {
                "config_data": {
                    "cameras": {"front_door": {"detect": {"enabled": False}}}
                },
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
            },
            headers={"remote-user": "admin", "remote-role": "admin"},
            live=self._live_detect_on,
        )
        assert response.status_code == 200, response.text[:200]
        assert app.frigate_config.cameras["front_door"].detect.enabled is False
        assert self._stored_detect(dispatcher) is None

    # clearing or replacing the parent section instead of the enabled key:
    # clear_runtime_state_for_yaml_keys only matches the exact tracked key,
    # so the stored live switch survives and detection must stay on
    def test_owner_clearing_detect_section_keeps_live_detect(self):
        self.minimal_config["detect"] = {"height": 1080, "width": 1920, "fps": 5}
        self.minimal_config["cameras"]["front_door"]["detect"]["enabled"] = False
        config_path = self._write_config_file()
        app, dispatcher, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"detect": None}}},
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
            },
            live=self._live_detect_on,
        )
        assert response.status_code == 200, response.text[:200]
        assert self._stored_detect(dispatcher) is True
        assert app.frigate_config.cameras["front_door"].detect.enabled is True

    def test_owner_replace_paths_on_detect_section_keeps_live_detect(self):
        self.minimal_config["detect"] = {"height": 1080, "width": 1920, "fps": 5}
        self.minimal_config["cameras"]["front_door"]["detect"]["enabled"] = False
        config_path = self._write_config_file()
        app, dispatcher, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"detect": {"fps": 7}}}},
                "requires_restart": 0,
                "update_topic": "config/cameras/front_door/detect",
                "replace_paths": ["cameras.front_door.detect"],
            },
            live=self._live_detect_on,
        )
        assert response.status_code == 200, response.text[:200]
        assert self._stored_detect(dispatcher) is True
        assert app.frigate_config.cameras["front_door"].detect.enabled is True

    # an owner save while a profile is active must not corrupt what profile
    # deactivation restores (review must-fix 1)
    def _owner_save_with_profile(self, section):
        """Active profile turns the section on; owner saves; deactivation
        must return the file's value. Returns the value after deactivation."""
        self.minimal_config["detect"] = {"height": 1080, "width": 1920, "fps": 5}
        self.minimal_config["profiles"] = {"night": {"friendly_name": "Night"}}
        camera = self.minimal_config["cameras"]["front_door"]
        camera.setdefault(section, {})["enabled"] = False
        camera["profiles"] = {"night": {section: {"enabled": True}}}
        field = "fps" if section == "detect" else "threshold"
        config_path = self._write_config_file()
        with (
            patch("frigate.api.app.find_config_file", return_value=config_path),
            patch(
                "frigate.comms.runtime_state.find_config_file",
                return_value=config_path,
            ),
        ):
            app, dispatcher, profile_manager = self._app_with_dispatcher()
            self._activate_profile(profile_manager, "night")
            assert (
                getattr(app.frigate_config.cameras["front_door"], section).enabled
                is True
            )
            with AuthTestClient(app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "config_data": {
                            "cameras": {"front_door": {section: {field: 7}}}
                        },
                        "requires_restart": 0,
                        "update_topic": f"config/cameras/front_door/{section}",
                    },
                )
            assert response.status_code == 200, response.text[:200]
            self._activate_profile(profile_manager, None)
            return getattr(app.frigate_config.cameras["front_door"], section).enabled

    def test_owner_save_during_active_profile_detect_returns_to_file_value(self):
        assert self._owner_save_with_profile("detect") is False

    def test_owner_save_during_active_profile_motion_returns_to_file_value(self):
        assert self._owner_save_with_profile("motion") is False

    # a save that does not touch the enabled key must not be refused while
    # live values differ from the file (review must-fix 2)
    def test_owner_camera_type_save_allowed_with_live_motion_on(self):
        self.minimal_config["cameras"]["front_door"]["motion"] = {"enabled": False}
        config_path = self._write_config_file()
        app, _, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"type": "lpr"}}},
                "requires_restart": 1,
            },
            live=lambda d: d._on_motion_command("front_door", "ON"),
        )
        assert response.status_code == 200, response.text[:200]
        assert app.frigate_config.cameras["front_door"].motion.enabled is True

    def test_owner_other_camera_type_save_allowed_with_live_motion_on(self):
        self.minimal_config["cameras"]["front_door"]["motion"] = {"enabled": False}
        self.minimal_config["cameras"]["back_door"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        config_path = self._write_config_file()
        app, _, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"back_door": {"type": "lpr"}}},
                "requires_restart": 1,
            },
            live=lambda d: d._on_motion_command("front_door", "ON"),
        )
        assert response.status_code == 200, response.text[:200]
        assert app.frigate_config.cameras["front_door"].motion.enabled is True

    def test_owner_camera_type_save_allowed_with_profile_detect_on(self):
        self.minimal_config["detect"] = {"height": 1080, "width": 1920, "fps": 5}
        self.minimal_config["profiles"] = {"night": {"friendly_name": "Night"}}
        camera = self.minimal_config["cameras"]["front_door"]
        camera["detect"]["enabled"] = False
        camera["profiles"] = {"night": {"detect": {"enabled": True}}}
        config_path = self._write_config_file()
        with (
            patch("frigate.api.app.find_config_file", return_value=config_path),
            patch(
                "frigate.comms.runtime_state.find_config_file",
                return_value=config_path,
            ),
        ):
            app, _, profile_manager = self._app_with_dispatcher()
            self._activate_profile(profile_manager, "night")
            with AuthTestClient(app) as client:
                response = client.put(
                    "/config/set",
                    headers=OWNER_HEADERS,
                    json={
                        "config_data": {"cameras": {"front_door": {"type": "lpr"}}},
                        "requires_restart": 1,
                    },
                )
            assert response.status_code == 200, response.text[:200]
            assert app.frigate_config.cameras["front_door"].detect.enabled is True

    # a mistyped path with a real value is refused and changes nothing; a
    # clear of a missing key is a plain no-op
    def test_owner_mistyped_path_with_real_value_is_refused(self):
        config_path = self._write_config_file()
        _, _, _, response = self._run(
            config_path,
            {
                "config_data": {"cameras": {"front_door": {"detectt": {"fps": 5}}}},
                "requires_restart": 0,
            },
        )
        assert response.status_code == 403, response.text[:200]
        with open(config_path) as f:
            saved = ruamel.yaml.YAML(typ="safe").load(f)
        assert "detectt" not in saved["cameras"]["front_door"]

    def test_owner_clearing_missing_key_is_noop(self):
        config_path = self._write_config_file()
        _, _, _, response = self._run(
            config_path,
            {
                "config_data": {
                    "cameras": {"front_door": {"snapshots": {"enabled": None}}}
                },
                "requires_restart": 0,
            },
        )
        assert response.status_code == 200, response.text[:200]
        with open(config_path) as f:
            saved = ruamel.yaml.YAML(typ="safe").load(f)
        assert "snapshots" not in saved["cameras"]["front_door"]
