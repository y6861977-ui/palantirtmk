"""A deletion is complete, or it is refused while the video is still there."""

import os
import tempfile
from unittest.mock import patch

from peewee import ModelDelete, OperationalError

from frigate.models import (
    Event,
    Export,
    ExportCase,
    Recordings,
    ReviewSegment,
    Timeline,
    User,
    UserReviewStatus,
)
from frigate.record.pending import PendingEntries
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

FULL = OperationalError("database or disk is full")


class TestDeletionOnFullDisk(BaseTestHttp):
    def setUp(self):
        super().setUp(
            [
                Event,
                Export,
                ExportCase,
                Recordings,
                ReviewSegment,
                Timeline,
                User,
                UserReviewStatus,
            ]
        )
        self.app = super().create_app()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.pending = PendingEntries(os.path.join(self.folder, "pending.jsonl"))
        journal = patch("frigate.api.deletion.pending_entries", self.pending)
        journal.start()
        self.addCleanup(journal.stop)

    def video(self, name, start=100.0):
        path = os.path.join(self.folder, f"{name}.mp4")
        with open(path, "wb") as f:
            f.write(b"video")
        Recordings.insert(
            id=name,
            path=path,
            camera="front_door",
            start_time=start,
            end_time=start + 10,
            duration=10,
        ).execute()
        return path

    def full_disk(self):
        return patch.object(ModelDelete, "execute", side_effect=FULL)

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 503, response.text)
        self.assertIn("settings disk is full", response.json()["detail"])

    def test_recordings(self):
        paths = [self.video("a"), self.video("b", 110.0)]
        url = "/recordings/start/50/end/200?cameras=front_door"

        with AuthTestClient(self.app) as client:
            with self.full_disk():
                self.assert_refused(client.delete(url))
            self.assertTrue(all(map(os.path.exists, paths)))
            self.assertEqual(Recordings.select().count(), 2)

            self.assertEqual(client.delete(url).status_code, 200)

        self.assertFalse(any(map(os.path.exists, paths)))
        self.assertEqual(Recordings.select().count(), 0)

    def test_disk_fills_up_halfway(self):
        paths = [self.video("a"), self.video("b", 110.0), self.video("c", 120.0)]
        real = ModelDelete.execute
        calls = []

        def second_fails(query, *args):
            calls.append(1)
            if len(calls) == 2:
                raise FULL
            return real(query, *args)

        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.deletion.GROUP_SIZE", 1),
            patch.object(ModelDelete, "execute", second_fails),
        ):
            response = client.delete("/recordings/start/50/end/200?cameras=all")

        self.assert_refused(response)
        self.assertIn("only 1 recordings were deleted", response.json()["detail"])
        # an entry and its file are always both there or both gone
        self.assertEqual(sum(map(os.path.exists, paths)), 2)
        for row in Recordings.select():
            self.assertTrue(os.path.exists(row.path))
        self.assertEqual(Recordings.select().count(), 2)

    def test_file_that_cannot_be_deleted_keeps_its_entry(self):
        path = self.video("a")

        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.deletion.Path.unlink", side_effect=OSError(30, "ro")),
        ):
            response = client.delete("/recordings/start/50/end/200?cameras=all")

        self.assertEqual(response.status_code, 200)
        self.assertIn("1 file deletion error", response.json()["message"])
        self.assertEqual(Recordings.get().path, path)

    def test_recording_without_an_entry_is_not_missed(self):
        path = self.video("a")
        row = Recordings.select().dicts().get()
        Recordings.delete().execute()
        url = "/recordings/start/50/end/200?cameras=all"

        with patch("frigate.record.pending._insert", side_effect=FULL):
            self.pending.insert("recordings", [row])

            with AuthTestClient(self.app) as client:
                self.assert_refused(client.delete(url))
        self.assertTrue(os.path.exists(path))

        with AuthTestClient(self.app) as client:
            self.assertEqual(client.delete(url).status_code, 200)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(Recordings.select().count(), 0)

    def test_review_items(self):
        path = self.video("a")
        self.insert_mock_review_segment("review", 100.0, 105.0)

        with AuthTestClient(self.app) as client:
            with self.full_disk():
                self.assert_refused(
                    client.post("/reviews/delete", json={"ids": ["review"]})
                )
            self.assertTrue(os.path.exists(path))
            self.assertEqual(ReviewSegment.select().count(), 1)

            response = client.post("/reviews/delete", json={"ids": ["review"]})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(ReviewSegment.select().count(), 0)

    def test_events(self):
        self.insert_mock_event("event")
        Event.update(has_snapshot=True).execute()
        snapshot = os.path.join(self.folder, "front_door-event.jpg")
        open(snapshot, "wb").close()

        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.event.CLIPS_DIR", self.folder),
        ):
            with self.full_disk():
                self.assert_refused(client.delete("/events/event"))
            self.assertTrue(os.path.exists(snapshot))
            self.assertEqual(Event.select().count(), 1)

            self.assertEqual(client.delete("/events/event").status_code, 200)

        self.assertFalse(os.path.exists(snapshot))
        self.assertEqual(Event.select().count(), 0)

    def test_exports(self):
        path = os.path.join(self.folder, "export.mp4")
        open(path, "wb").close()
        Export.insert(
            id="export",
            camera="front_door",
            name="export",
            date=100,
            video_path=path,
            thumb_path="",
            in_progress=False,
        ).execute()

        with AuthTestClient(self.app) as client:
            with self.full_disk():
                self.assert_refused(
                    client.post("/exports/delete", json={"ids": ["export"]})
                )
            self.assertTrue(os.path.exists(path))

            with patch("frigate.api.deletion.Path.unlink", side_effect=OSError):
                response = client.post("/exports/delete", json={"ids": ["export"]})
            self.assertEqual(response.status_code, 500)
            self.assertEqual(Export.select().count(), 1)

            response = client.post("/exports/delete", json={"ids": ["export"]})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(Export.select().count(), 0)
