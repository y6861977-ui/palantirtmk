"""Tests for reading and restoring the last good config.

The copy contains camera stream passwords, so both routes must demand the
admin role and must never write the content to the logs. A damaged config is
replaced only after a copy of it was made.
"""

import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from frigate.models import Event
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

SECRET = "s3cret-stream-passw0rd"

LAST_GOOD = f"""mqtt:
  enabled: false
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://cam:{SECRET}@10.0.0.1:554/video
          roles: [detect]
    detect: {{width: 640, height: 360, fps: 5}}
"""


class TestLastGoodConfigRoute(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event])
        self.app = AuthTestClient(self.create_app())

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_file = os.path.join(self.tmp.name, "config.yml")
        with open(self.config_file, "w") as f:
            f.write("mqtt:\n  enabled: false\n")
        with open(f"{self.config_file}.last_good", "w") as f:
            f.write(LAST_GOOD)

        find = patch("frigate.api.app.find_config_file", return_value=self.config_file)
        find.start()
        self.addCleanup(find.stop)

    def test_admin_gets_the_last_good_content(self):
        resp = self.app.get("config/last_good")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["exists"])
        self.assertEqual(body["content"], LAST_GOOD)
        self.assertIn(SECRET, body["content"])

    def test_viewer_is_refused(self):
        resp = self.app.get(
            "config/last_good",
            headers={"remote-user": "seller", "remote-role": "viewer"},
        )

        self.assertEqual(resp.status_code, 403)
        self.assertNotIn(SECRET, resp.text)

    def test_missing_last_good_reports_absent(self):
        os.remove(f"{self.config_file}.last_good")

        resp = self.app.get("config/last_good")

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["exists"])
        self.assertEqual(resp.json()["content"], "")

    def test_the_password_never_reaches_the_logs(self):
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = Capture()
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

        self.app.get("config/last_good")

        self.app.post("config/last_good/restore")

        leaked = [
            r.getMessage()
            for r in records
            if isinstance(r.getMessage(), str) and SECRET in r.getMessage()
        ]
        self.assertEqual(leaked, [])

    def _kept(self) -> list[str]:
        return [n for n in os.listdir(self.tmp.name) if ".replaced-" in n]

    def _damage(self, content: bytes) -> None:
        with open(self.config_file, "wb") as f:
            f.write(content)

    def test_restore_replaces_a_damaged_file_and_keeps_it(self):
        damaged = b"\x00\xff mqtt: [\n"
        self._damage(damaged)

        resp = self.app.post("config/last_good/restore")

        self.assertEqual(resp.status_code, 200, resp.text)
        with open(self.config_file) as f:
            self.assertEqual(f.read(), LAST_GOOD)
        self.assertEqual(self._kept(), [resp.json()["replaced"]])
        with open(os.path.join(self.tmp.name, self._kept()[0]), "rb") as f:
            self.assertEqual(f.read(), damaged)

    def test_restore_is_for_admins(self):
        resp = self.app.post(
            "config/last_good/restore",
            headers={"remote-user": "seller", "remote-role": "viewer"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self._kept(), [])

    def test_restore_replaces_nothing_without_a_copy_of_the_old_file(self):
        self._damage(b"mqtt: [\n")
        with patch("frigate.util.config.os.fsync", side_effect=OSError(28, "full")):
            resp = self.app.post("config/last_good/restore")

        self.assertEqual(resp.status_code, 500)
        with open(self.config_file) as f:
            self.assertEqual(f.read(), "mqtt: [\n")

    def test_restore_refuses_a_damaged_copy_and_offers_the_previous(self):
        self._damage(b"")
        os.rename(
            f"{self.config_file}.last_good", f"{self.config_file}.last_good.previous"
        )
        self.assertEqual(self.app.post("config/last_good/restore").status_code, 404)

        with open(f"{self.config_file}.last_good", "wb") as f:
            f.write(b"\x00\x00")
        self.assertEqual(self.app.post("config/last_good/restore").status_code, 400)

        self.assertTrue(self.app.get("config/last_good").json()["previous_exists"])
        resp = self.app.post("config/last_good/restore?previous=true")
        self.assertEqual(resp.status_code, 200, resp.text)
        with open(self.config_file) as f:
            self.assertEqual(f.read(), LAST_GOOD)

    def test_damaged_file_can_be_shown_and_saved_over(self):
        damaged = b"\xff\xfe broken"
        self._damage(damaged)
        self.assertEqual(self.app.get("config/raw").status_code, 200)

        resp = self.app.post(
            "config/save?save_option=saveonly",
            content=LAST_GOOD,
            headers={"content-type": "text/plain"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        with open(os.path.join(self.tmp.name, self._kept()[0]), "rb") as f:
            self.assertEqual(f.read(), damaged)

    def test_save_of_a_healthy_file_keeps_no_extra_copy(self):
        self._damage(LAST_GOOD.encode())
        resp = self.app.post(
            "config/save?save_option=saveonly",
            content=LAST_GOOD.replace("fps: 5", "fps: 6"),
            headers={"content-type": "text/plain"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self._kept(), [])
        with open(f"{self.config_file}.last_good") as f:
            self.assertIn("fps: 6", f.read())

    def test_config_with_an_ignored_setting_still_counts_as_good(self):
        """Frigate starts without the setting, so the copy must stay usable."""
        content = LAST_GOOD + "ffmpeg:\n  path: /config/custom-ffmpeg\n"
        with open(f"{self.config_file}.last_good", "w") as f:
            f.write(content)
        self._damage(b"mqtt: [\n")

        resp = self.app.post("config/last_good/restore")
        self.assertEqual(resp.status_code, 200, resp.text)
        with open(self.config_file) as f:
            self.assertEqual(f.read(), content)

        kept = self._kept()
        resp = self.app.post(
            "config/save?save_option=saveonly",
            content=content.replace("fps: 5", "fps: 6"),
            headers={"content-type": "text/plain"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self._kept(), kept)

    def test_removed_camera_leaves_the_file_and_the_copy(self):
        self._damage(LAST_GOOD.encode())
        with (
            patch("frigate.api.camera.find_config_file", return_value=self.config_file),
            patch("frigate.api.camera.swap_runtime_config"),
            patch("frigate.api.camera.cleanup_camera_db", return_value=({}, [])),
            patch("frigate.api.camera.cleanup_camera_files"),
            patch("frigate.api.camera.requests.delete"),
            patch.object(self.app.app, "config_publisher", create=True),
        ):
            resp = self.app.delete("cameras/front_door")

        self.assertEqual(resp.status_code, 200, resp.text)
        for path in (self.config_file, f"{self.config_file}.last_good"):
            with open(path) as f:
                self.assertNotIn("front_door", f.read())

    def test_set_reports_a_file_that_cannot_be_written(self):
        self._damage(LAST_GOOD.encode())
        with patch(
            "frigate.api.app.atomic_write_file", side_effect=OSError(28, "full")
        ):
            resp = self.app.put(
                "config/set",
                json={"config_data": {"mqtt": {"enabled": False, "port": 1884}}},
            )

        self.assertEqual(resp.status_code, 500)
        self.assertIn("disk", resp.json()["message"])
        with open(self.config_file) as f:
            self.assertEqual(f.read(), LAST_GOOD)


if __name__ == "__main__":
    unittest.main()
