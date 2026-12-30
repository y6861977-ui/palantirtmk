"""Tests for GET /config/last_good: admin only, and no secrets in logs.

The last-good config copy contains camera stream passwords, so the route
must demand the admin role (same as every other config route) and must
never write the content to the logs.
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

        leaked = [
            r.getMessage()
            for r in records
            if isinstance(r.getMessage(), str) and SECRET in r.getMessage()
        ]
        self.assertEqual(leaked, [])


if __name__ == "__main__":
    unittest.main()
