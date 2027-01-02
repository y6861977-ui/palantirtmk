"""The media sync status routes must answer while a job holds camera configs."""

import json
from unittest.mock import patch

from frigate.jobs.manager import clear_current_job
from frigate.jobs.media_sync import MediaSyncRunner
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpMediaSync(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        camera = self.minimal_config["cameras"]["front_door"]
        camera["ffmpeg"]["inputs"][0]["path"] = "rtsp://viewer:S3cretPass@10.0.0.1/v"
        self.app = super().create_app()

    def test_status_routes_answer_after_starting_a_sync(self):
        # the runner thread is not started; the routes must serialize the job
        # state, which carries no camera configs
        with patch.object(MediaSyncRunner, "start", lambda self: None):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/media/sync",
                    json={
                        "dry_run": True,
                        "media_types": ["recordings"],
                        "force": False,
                        "verbose": False,
                    },
                )
                self.assertEqual(response.status_code, 202)
                job_id = response.json()["job"]["id"]
                self.addCleanup(clear_current_job, "media_sync", job_id)

                current = client.get("/media/sync/current")
                self.assertEqual(current.status_code, 200)
                json.dumps(current.json()["job"])

                status = client.get(f"/media/sync/status/{job_id}")
                self.assertEqual(status.status_code, 200)
                json.dumps(status.json()["job"])

                for answer in (response, current, status):
                    self.assertNotIn("S3cretPass", answer.text)
                    self.assertNotIn("cameras", answer.json()["job"])

                missing = client.get("/media/sync/status/not-a-job")
                self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    import unittest

    unittest.main()
