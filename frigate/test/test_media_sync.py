"""Tests for media sync orphan cleanup."""

import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from frigate.config import FrigateConfig
from frigate.jobs.manager import clear_current_job
from frigate.jobs.media_sync import (
    MediaSyncJob,
    MediaSyncRunner,
    get_media_sync_job_by_id,
    start_media_sync_job,
)
from frigate.models import Export, ExportCase
from frigate.util.media import sync_exports


def job_state_config() -> FrigateConfig:
    """A config whose camera carries credentials, like a customer system."""
    return FrigateConfig(
        **{
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://admin:secret123@10.0.0.1:554/video",
                                "roles": ["detect", "record"],
                            }
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }
    )


class TestSyncExports(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.enterContext(self.db.bind_ctx([Export, ExportCase]))
        self.db.create_tables([Export, ExportCase])

        self.tmp = tempfile.TemporaryDirectory()
        self.clips_dir = os.path.join(self.tmp.name, "clips")
        self.export_dir = os.path.join(self.tmp.name, "exports")
        self.thumb_dir = os.path.join(self.clips_dir, "export")
        os.makedirs(self.thumb_dir)
        os.makedirs(self.export_dir)

        patcher_clips = patch("frigate.util.media.CLIPS_DIR", self.clips_dir)
        patcher_exports = patch("frigate.util.media.EXPORT_DIR", self.export_dir)
        patcher_clips.start()
        patcher_exports.start()
        self.addCleanup(patcher_clips.stop)
        self.addCleanup(patcher_exports.stop)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _touch(self, path: str) -> str:
        open(path, "wb").close()
        return path

    def test_orphaned_webp_and_jpg_thumbnails_are_removed(self):
        for i, ext in enumerate(("webp", "jpg")):
            Export.insert(
                id=f"front_{i}",
                camera="front",
                name=f"export {i}",
                date=0,
                video_path=self._touch(os.path.join(self.export_dir, f"{i}.mp4")),
                thumb_path=self._touch(os.path.join(self.thumb_dir, f"{i}.{ext}")),
                in_progress=False,
            ).execute()

        orphan_webp = self._touch(os.path.join(self.thumb_dir, "gone.webp"))
        orphan_jpg = self._touch(os.path.join(self.thumb_dir, "gone.jpg"))

        result = sync_exports()

        self.assertEqual(sorted(result.orphan_paths), sorted([orphan_jpg, orphan_webp]))
        self.assertEqual(result.orphans_deleted, 2)
        self.assertEqual(sorted(os.listdir(self.thumb_dir)), ["0.webp", "1.jpg"])


class TestMediaSyncJobState(unittest.TestCase):
    """The job state goes to every subscriber, so it holds no camera data."""

    def test_the_job_dictionary_has_no_camera_data_and_serializes(self):
        # the runner thread is not started; only the job state is examined
        with patch.object(MediaSyncRunner, "start", lambda self: None):
            job_id = start_media_sync_job(
                dry_run=True,
                media_types=["recordings"],
                cameras=job_state_config().cameras,
            )

        self.assertIsNotNone(job_id)
        self.addCleanup(clear_current_job, "media_sync", job_id)
        job = get_media_sync_job_by_id(job_id)
        self.assertIsNotNone(job)

        for status in ("queued", "running", "success"):
            with self.subTest(status=status):
                job.status = status
                if status != "queued":
                    job.start_time = time.time()
                if status == "success":
                    job.end_time = time.time()
                    job.results = {
                        "recordings": {"orphans_found": 0, "orphans_deleted": 0}
                    }

                state = job.to_dict()
                self.assertNotIn("cameras", state)
                json.dumps(state)

    def test_the_runner_hands_the_camera_configs_to_the_sync(self):
        config = job_state_config()
        job = MediaSyncJob()
        runner = MediaSyncRunner(job, cameras=config.cameras)
        runner.requestor = MagicMock()

        with patch("frigate.jobs.media_sync.sync_all_media") as sync:
            sync.return_value = MagicMock()
            runner.run()

        self.assertIs(sync.call_args.kwargs["cameras"], config.cameras)


if __name__ == "__main__":
    unittest.main()
