"""Tests for offline behavior of smart-feature model loading.

Without internet and without the model files on disk, the embeddings process
must keep running (no restart loop), a notice must say what is missing, and
the failure must be distinguishable from a real model error.
"""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.embeddings.onnx.base_embedding import BaseEmbedding
from frigate.util.downloader import ModelUnavailableError


class _StubEmbedding(BaseEmbedding):
    """Minimal embedding with a load path that fails like a missing file."""

    def __init__(self, download_path: str, load_error: Exception | None = None):
        super().__init__(
            model_name="test/model",
            model_file="model.onnx",
            download_urls={"model.onnx": "https://example.invalid/model.onnx"},
        )
        self.download_path = download_path
        self.load_error = load_error
        self.runner = None

    def _load_model_and_utils(self):
        if self.load_error is not None:
            raise self.load_error
        self.runner = MagicMock()

    def _preprocess_inputs(self, raw_inputs):
        return raw_inputs


class TestModelUnavailable(unittest.TestCase):
    def test_missing_files_map_to_model_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            embedding = _StubEmbedding(tmp, load_error=FileNotFoundError("gone"))

            with self.assertRaises(ModelUnavailableError) as ctx:
                embedding._ensure_model()

            self.assertEqual(ctx.exception.model_name, "test/model")
            self.assertEqual(ctx.exception.files, ["model.onnx"])

    def test_a_real_load_error_without_missing_files_propagates(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "model.onnx"), "w").close()
            embedding = _StubEmbedding(tmp, load_error=RuntimeError("corrupt"))

            with self.assertRaises(RuntimeError):
                embedding._ensure_model()

    def test_success_resolves_the_notice_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "model.onnx"), "w").close()
            embedding = _StubEmbedding(tmp)

            with patch("frigate.embeddings.onnx.base_embedding.resolve_notice") as r:
                embedding._ensure_model()
                embedding._unavailable_reported = True
                embedding._ensure_model()

            r.assert_called_once_with("models_missing", "test/model")
            self.assertIsNotNone(embedding.runner)


class TestEmbeddingMaintainerOffline(unittest.TestCase):
    def _maintainer(self) -> EmbeddingMaintainer:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer._models_missing_reported = None
        maintainer.stop_event = MagicMock()
        maintainer.stop_event.is_set.side_effect = [False, True]
        maintainer.realtime_processors = []
        for attr in (
            "config_updater",
            "enrichment_config_subscriber",
            "event_subscriber",
            "event_end_subscriber",
            "recordings_subscriber",
            "detection_subscriber",
            "detection_publisher",
            "event_metadata_publisher",
            "event_metadata_subscriber",
            "embeddings_responder",
            "requestor",
        ):
            setattr(maintainer, attr, MagicMock())
        return maintainer

    def test_run_survives_model_unavailable(self):
        maintainer = self._maintainer()
        error = ModelUnavailableError("test/model", ["model.onnx"])

        with (
            patch.object(EmbeddingMaintainer, "_run_cycle", side_effect=error) as cycle,
            patch("frigate.embeddings.maintainer.time.sleep") as sleep,
            patch("frigate.embeddings.maintainer.raise_notice") as raise_notice,
        ):
            maintainer.run()

        # the loop kept going instead of crashing the process, with a pause
        self.assertEqual(cycle.call_count, 1)
        sleep.assert_called_once_with(5)
        raise_notice.assert_called_once_with(
            "models_missing",
            scope="test/model",
            params={"model": "test/model", "files": "model.onnx"},
        )

    def test_notice_is_raised_once_per_model(self):
        maintainer = self._maintainer()

        with patch("frigate.embeddings.maintainer.raise_notice") as raise_notice:
            maintainer._report_models_missing(
                ModelUnavailableError("a/model", ["a.onnx"])
            )
            maintainer._report_models_missing(
                ModelUnavailableError("a/model", ["a.onnx"])
            )

        self.assertEqual(raise_notice.call_count, 1)


if __name__ == "__main__":
    unittest.main()
