"""Tests for the model download failure notice."""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from frigate.util import downloader
from frigate.util.downloader import (
    ModelDownloader,
    ModelUnavailableError,
    load_model,
)


class TestModelDownloadNotice(unittest.TestCase):
    """The function that needs the file has the notice, not the download."""

    def setUp(self):
        self.download_path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.download_path, ignore_errors=True)
        downloader.last_download_error.clear()
        resolve_patch = patch("frigate.util.downloader.resolve_notice")
        self.resolve_notice = resolve_patch.start()
        self.addCleanup(resolve_patch.stop)

    def _downloader(self, download_func) -> ModelDownloader:
        with patch("frigate.util.downloader.InterProcessRequestor"):
            return ModelDownloader(
                "facedet", self.download_path, ["facedet.onnx"], download_func
            )

    def test_a_failure_leaves_its_reason_for_load_model(self):
        def failing(path: str) -> None:
            raise RuntimeError("HTTP 503 from upstream\nmore detail")

        with self.assertRaises(RuntimeError):
            self._downloader(failing)._download_models()

        with self.assertRaises(ModelUnavailableError) as caught:
            load_model("facedet", self.download_path, ["facedet.onnx"], MagicMock())

        self.assertIn("HTTP 503 from upstream", str(caught.exception))
        self.assertNotIn("more detail", str(caught.exception))
        self.resolve_notice.assert_not_called()

    def test_success_removes_the_notice_of_an_earlier_version(self):
        def succeeding(path: str) -> None:
            with open(path, "w") as f:
                f.write("model")

        self._downloader(succeeding)._download_models()

        self.resolve_notice.assert_called_once_with(
            "model_download_failed", "facedet/facedet.onnx"
        )
        self.assertEqual(downloader.last_download_error, {})


class TestModelDownloadState(unittest.TestCase):
    """A failed download marks the model state as error, not stuck downloading."""

    def setUp(self):
        self.download_path = tempfile.mkdtemp()
        downloader.last_download_error.clear()

    def _state_calls(self, requestor: MagicMock) -> list[dict]:
        return [
            call.args[1]
            for call in requestor.send_data.call_args_list
            if call.args[0] == "update_model_state"
        ]

    def _downloader(self, download_func) -> ModelDownloader:
        with patch("frigate.util.downloader.InterProcessRequestor"):
            return ModelDownloader(
                "facedet", self.download_path, ["facedet.onnx"], download_func
            )

    def test_raising_download_marks_error(self):
        def failing(path: str) -> None:
            raise RuntimeError("boom")

        model_downloader = self._downloader(failing)

        with self.assertRaises(RuntimeError):
            model_downloader._download_models()

        states = self._state_calls(model_downloader.requestor)
        self.assertEqual(states[-1]["state"], "error")
        self.assertEqual(states[-1]["model"], "facedet-facedet.onnx")

    def test_raising_download_releases_waiters(self):
        def failing(path: str) -> None:
            raise RuntimeError("boom")

        model_downloader = self._downloader(failing)

        with self.assertRaises(RuntimeError):
            model_downloader._download_models()

        self.assertTrue(model_downloader.download_complete.is_set())
        model_downloader.requestor.stop.assert_called_once()

    def test_lock_timeout_releases_waiters(self):
        model_downloader = self._downloader(lambda path: None)

        with patch("frigate.util.downloader.FileLock") as file_lock:
            file_lock.return_value.__enter__.side_effect = TimeoutError("lock")

            with self.assertRaises(TimeoutError):
                model_downloader._download_models()

        self.assertTrue(model_downloader.download_complete.is_set())
        states = self._state_calls(model_downloader.requestor)
        self.assertEqual([s["state"] for s in states], ["error"])

    def test_missing_file_marks_error(self):
        def swallowing(path: str) -> None:
            pass

        model_downloader = self._downloader(swallowing)
        model_downloader._download_models()

        states = self._state_calls(model_downloader.requestor)
        self.assertEqual([s["state"] for s in states], ["error"])

    def test_success_marks_downloaded(self):
        def succeeding(path: str) -> None:
            with open(path, "w") as f:
                f.write("model")

        model_downloader = self._downloader(succeeding)
        model_downloader._download_models()

        states = self._state_calls(model_downloader.requestor)
        self.assertEqual([s["state"] for s in states], ["downloaded"])


class TestDownloadFromUrl(unittest.TestCase):
    def test_a_failed_download_leaves_no_part_file(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        target = os.path.join(directory, "weights.h5")

        # the download fails after the target file was opened
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.side_effect = OSError("down")

        with patch("frigate.util.downloader.requests.get", return_value=response):
            with self.assertRaises(OSError):
                ModelDownloader.download_from_url("http://mirror/weights.h5", target)

        self.assertEqual(os.listdir(directory), [])
