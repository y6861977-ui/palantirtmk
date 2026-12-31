"""Tests for classification trainings that fail."""

import os
import socket
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from frigate.types import ModelStatusTypesEnum
from frigate.util import classification
from frigate.util.classification import (
    KERAS_WEIGHTS_URL,
    NO_BASE_WEIGHTS_EXIT_CODE,
    BaseWeightsError,
    ClassificationTrainingProcess,
    kickoff_model_training,
    replace_file,
)

MODEL_NAME = "gate"


class TestFailedTraining(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clips = os.path.join(folder.name, "clips")
        self.cache = os.path.join(folder.name, "model_cache")

        for name, value in (("CLIPS_DIR", self.clips), ("MODEL_CACHE_DIR", self.cache)):
            patcher = patch.object(classification, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        # a third class was added since the last training
        for class_name in ("closed", "none", "open"):
            class_dir = os.path.join(self.clips, MODEL_NAME, "dataset", class_name)
            os.makedirs(class_dir)
            cv2.imwrite(
                os.path.join(class_dir, "a.png"), np.zeros((50, 50, 3), np.uint8)
            )

        os.makedirs(os.path.join(self.cache, MODEL_NAME))
        for name, text in (("model.tflite", "old"), ("labelmap.txt", "closed\nopen\n")):
            with open(os.path.join(self.cache, MODEL_NAME, name), "w") as f:
                f.write(text)

        self.before = self.files()
        self.process = ClassificationTrainingProcess(MODEL_NAME)
        self.process.BASE_WEIGHT_URL = ""

    def files(self) -> dict[str, bytes]:
        found = {}
        for root in (self.clips, self.cache):
            for folder, _, names in os.walk(root):
                for name in names:
                    path = os.path.join(folder, name)
                    with open(path, "rb") as f:
                        found[path] = f.read()
        return found

    def run_process(self) -> int:
        with (
            patch.object(self.process, "pre_run_setup"),
            self.assertRaises(SystemExit) as stopped,
        ):
            self.process.run()
        return stopped.exception.code

    def test_without_internet_nothing_changes(self):
        error = Exception("URL fetch failure")

        with (
            patch("tensorflow.keras.utils.get_file", side_effect=error),
            self.assertLogs(classification.logger, "ERROR") as logs,
        ):
            self.assertEqual(self.run_process(), NO_BASE_WEIGHTS_EXIT_CODE)

        self.assertEqual(self.files(), self.before)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("needs an internet connection", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    def test_a_mirror_that_does_not_answer_is_the_same(self):
        self.process.BASE_WEIGHT_URL = "http://mirror/weights.h5"

        with (
            patch("frigate.util.downloader.requests.get", side_effect=OSError("down")),
            self.assertLogs(classification.logger, "ERROR"),
        ):
            self.assertEqual(self.run_process(), NO_BASE_WEIGHTS_EXIT_CODE)

        self.assertEqual(self.files(), self.before)

    def test_a_failure_during_training_keeps_the_model_and_its_labels(self):
        import tensorflow as tf

        with (
            patch.object(self.process, "_get_base_weights", return_value=None),
            patch.object(tf.keras.Model, "fit", side_effect=MemoryError("no memory")),
            self.assertLogs(classification.logger, "ERROR") as logs,
        ):
            self.assertEqual(self.run_process(), 1)

        self.assertIn("no memory", logs.output[0])
        self.assertEqual(self.files(), self.before)

    def test_the_weights_are_those_keras_would_load(self):
        from tensorflow.keras.applications import MobileNetV2

        # raised by this test, so nothing is downloaded or built
        with (
            patch(
                f"{MobileNetV2.__module__}.file_utils.get_file",
                side_effect=InterruptedError,
            ) as get_file,
            self.assertRaises(InterruptedError),
        ):
            MobileNetV2(input_shape=(224, 224, 3), include_top=False, alpha=0.35)

        self.assertIn(KERAS_WEIGHTS_URL, get_file.call_args.args)

    def test_the_cached_weights_are_verified_before_use(self):
        """A download stopped in the middle must not leave a truncated file
        that every later training then loads and fails on. Keras verifies the
        cache against this hash and re-downloads a file that does not match."""
        expected_sha256 = (
            "df1c3db1d0d9193719c4c70f707c56f7021f999f825bdc57454c275cf6def19f"
        )
        with patch(
            "tensorflow.keras.utils.get_file", return_value="/tmp/weights.h5"
        ) as get_file:
            self.assertEqual(self.process._get_base_weights(), "/tmp/weights.h5")

        self.assertEqual(get_file.call_args.kwargs.get("file_hash"), expected_sha256)

    def test_a_download_cannot_hang_and_the_timeout_is_restored(self):
        seen = []

        def get_file(*args, **kwargs):
            seen.append(socket.getdefaulttimeout())
            raise TimeoutError

        with patch("tensorflow.keras.utils.get_file", side_effect=get_file):
            with self.assertRaises(BaseWeightsError):
                self.process._get_base_weights()

        self.assertIsNotNone(seen[0])
        self.assertIsNone(socket.getdefaulttimeout())

    def test_a_full_disk_keeps_the_previous_file(self):
        path = os.path.join(self.cache, MODEL_NAME, "model.tflite")

        with patch.object(
            classification.os, "replace", side_effect=OSError(28, "full")
        ):
            with self.assertRaises(OSError):
                replace_file(path, b"new")

        self.assertEqual(self.files(), self.before)

    def test_a_failed_labelmap_write_restores_the_previous_model(self):
        """A crash or a full disk between the two replaces must not leave the
        new model beside the old names."""
        import tensorflow as tf

        model = MagicMock()
        converter = MagicMock()
        converter.convert.return_value = b"converted-model"
        real_replace = classification.replace_file

        def flaky_replace(path, data):
            if path.endswith("labelmap.txt"):
                raise OSError(28, "full")
            return real_replace(path, data)

        with (
            patch.object(tf.keras.applications, "MobileNetV2"),
            patch.object(self.process, "_get_base_weights", return_value=None),
            patch.object(tf.keras.models, "Sequential", return_value=model),
            patch.object(
                tf.lite.TFLiteConverter,
                "from_keras_model",
                return_value=converter,
            ),
            patch.object(classification, "replace_file", side_effect=flaky_replace),
            self.assertLogs(classification.logger, "ERROR"),
        ):
            self.assertEqual(self.run_process(), 1)

        self.assertEqual(self.files(), self.before)


class TestTrainingState(unittest.TestCase):
    def state_after(self, exit_code: int) -> tuple[str, MagicMock]:
        embeddings = MagicMock()

        with (
            patch.object(classification, "InterProcessRequestor") as requestor,
            patch.object(classification, "ClassificationTrainingProcess") as process,
        ):
            process.return_value.exitcode = exit_code
            kickoff_model_training(embeddings, MODEL_NAME)

        return requestor.return_value.send_data.call_args.args[1]["state"], embeddings

    def test_each_outcome_has_its_state(self):
        for exit_code, expected in (
            (0, ModelStatusTypesEnum.complete),
            (1, ModelStatusTypesEnum.failed),
            (-9, ModelStatusTypesEnum.failed),
            (NO_BASE_WEIGHTS_EXIT_CODE, ModelStatusTypesEnum.no_base_weights),
        ):
            with self.subTest(exit_code=exit_code):
                state, embeddings = self.state_after(exit_code)
                self.assertEqual(state, expected)
                # only a new model is loaded
                self.assertEqual(embeddings.send_data.called, exit_code == 0)

    def test_a_second_training_does_not_start_while_one_runs(self):
        first_started = threading.Event()
        hold = threading.Event()
        instances = []

        class FakeProcess:
            exitcode = 0

            def __init__(self, name):
                instances.append(name)

            def start(self):
                first_started.set()
                hold.wait(30)

            def join(self):
                pass

        with (
            patch.object(classification, "InterProcessRequestor"),
            patch.object(classification, "ClassificationTrainingProcess", FakeProcess),
        ):
            thread = threading.Thread(
                target=kickoff_model_training, args=(MagicMock(), MODEL_NAME)
            )
            thread.start()
            self.assertTrue(first_started.wait(10))
            kickoff_model_training(MagicMock(), MODEL_NAME)
            hold.set()
            thread.join(10)

        self.assertEqual(instances, [MODEL_NAME])


class TestModelLoading(unittest.TestCase):
    """model.tflite and labelmap.txt are replaced one after the other, so a
    crash in between can leave a pair that does not belong together."""

    def _processor(self, cls, labelmap: str, num_outputs: int):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        model_dir = os.path.join(folder.name, "model")
        os.makedirs(model_dir)
        with open(os.path.join(model_dir, "model.tflite"), "wb") as f:
            f.write(b"tflite")
        with open(os.path.join(model_dir, "labelmap.txt"), "w") as f:
            f.write(labelmap)

        processor = cls.__new__(cls)
        processor.model_config = SimpleNamespace(name=MODEL_NAME)
        processor.model_dir = model_dir
        # the state processor touches these when the pair is accepted
        processor.state_history = {}
        processor.classifications_per_second = MagicMock()

        interpreter = MagicMock()
        interpreter.get_output_details.return_value = [{"shape": [1, num_outputs]}]
        with patch(
            "frigate.data_processing.real_time.custom_classification.Interpreter",
            return_value=interpreter,
        ):
            getattr(processor, f"_{cls.__name__}__build_detector")()
        return processor

    def test_a_model_with_fewer_names_than_outputs_is_not_loaded(self):
        from frigate.data_processing.real_time.custom_classification import (
            CustomObjectClassificationProcessor,
            CustomStateClassificationProcessor,
        )

        for cls in (
            CustomObjectClassificationProcessor,
            CustomStateClassificationProcessor,
        ):
            with self.subTest(cls=cls.__name__):
                with self.assertLogs(
                    "frigate.data_processing.real_time.custom_classification",
                    "ERROR",
                ):
                    processor = self._processor(cls, "closed\nopen\n", 3)
                self.assertIsNone(processor.interpreter)
                self.assertEqual(processor.labelmap, {})

    def test_a_model_and_its_names_are_loaded_together(self):
        from frigate.data_processing.real_time.custom_classification import (
            CustomObjectClassificationProcessor,
            CustomStateClassificationProcessor,
        )

        for cls in (
            CustomObjectClassificationProcessor,
            CustomStateClassificationProcessor,
        ):
            with self.subTest(cls=cls.__name__):
                processor = self._processor(cls, "closed\nnone\nopen\n", 3)
                self.assertIsNotNone(processor.interpreter)


if __name__ == "__main__":
    unittest.main()
