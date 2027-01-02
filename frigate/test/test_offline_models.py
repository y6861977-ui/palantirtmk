"""Functions without their model files, with the real model classes.

Nothing here can reach a server: every download address points to a closed port
on this machine. The files on the disk are missing, damaged, or small models
that really load.
"""

import base64
import hashlib
import os
import shutil
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.config import FrigateConfig
from frigate.data_processing import model_feature
from frigate.data_processing.common.audio_transcription import model as audio_model
from frigate.data_processing.common.audio_transcription.model import (
    AudioTranscriptionModelRunner,
    load_whisper_model,
)
from frigate.data_processing.common.audio_transcription.whisper import (
    load_faster_whisper,
)
from frigate.data_processing.common.face import detector as face_detector
from frigate.data_processing.common.license_plate.model import LicensePlateModelRunner
from frigate.data_processing.model_feature import (
    FIRST_RETRY,
    LONGEST_RETRY,
    ModelFeature,
)
from frigate.data_processing.real_time import bird, face
from frigate.embeddings import maintainer as maintainer_module
from frigate.embeddings.embeddings import Embeddings
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.embeddings.onnx import base_embedding, face_embedding
from frigate.util import downloader
from frigate.util.downloader import ModelUnavailableError

# a whole TFLite model that adds 1 to three numbers
SMALL_MODEL = zlib.decompress(
    base64.b64decode(
        "eNptUrFKw1AUPUljLTTUgkE6dOjgHG1VcBC01BaKaQu1OAm1kAwZmkKN0m5uOjoUEfED"
        "/AhH8QMcxcEP8BuM977chlK8cHgvJ++ed85NigB6DWfHQglFFGAhD5O4DAzag7gYIeFA"
        "AxzCTAdSiIu22CUYhK8oilZkv06oddpn9e5ps9Put+q96nG1VyVdU2ln5Nz87NAP+uOr"
        "IPSHXv/aG1/6owBp4t8Ir4QXwqP44J6A7uL1gpAXLxnkEm3mNhWbVlxa+rjMJKehst6+"
        "6ycPP/uNlOQxVBdQsStlexv4lLtYs2zvMZUUKxv/3BNzN4f3v1E0I6zRU8tpdku1UUD5"
        "Qs+1QaNUMwb5njtijZzwPPdzyeiK5nDgB9yx2Gspbyay0ivzyJqyt8i/Jtl08a0JdFm5"
        "OP8d4UjueqI+fp0XHX5fYC/E84ybrkcfLJxiQYfPfCz16eL1Wf6PgetuTZMJbqjskPRx"
        "rRIb25xraLJ+S5bJ0p2a+v7s21Cz/wPb9VX9"
    )
)

NOWHERE = "http://127.0.0.1:9"


class OfflineTest(unittest.TestCase):
    """An empty model folder, no network, and a record of the notices."""

    def setUp(self):
        self.cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cache, ignore_errors=True)
        self.requestor = MagicMock()
        self.notices: dict[str, dict] = {}
        self.raised: list[str] = []
        downloader.last_download_error.clear()

        def raise_notice(kind, *, scope=None, params=None):
            self.notices[f"{kind}:{scope}"] = params
            self.raised.append(f"{kind}:{scope}")

        def resolve_notice(kind, scope=None):
            self.notices.pop(f"{kind}:{scope}", None)

        folder = Path(self.cache)
        env = {
            name: NOWHERE
            for name in ("GITHUB_ENDPOINT", "GITHUB_RAW_ENDPOINT", "HF_ENDPOINT")
        }
        patches = [
            patch.dict(os.environ, env),
            # otherwise the library tries for most of a minute
            patch("huggingface_hub.constants.HF_HUB_OFFLINE", True),
            patch.object(downloader, "InterProcessRequestor", MagicMock()),
            patch.object(downloader, "resolve_notice", resolve_notice),
            patch.object(downloader, "MODEL_CACHE_DIR", self.cache),
            patch.object(model_feature, "raise_notice", raise_notice),
            patch.object(model_feature, "resolve_notice", resolve_notice),
            patch.object(model_feature, "MODEL_CACHE_DIR", self.cache),
            patch.object(base_embedding, "MODEL_CACHE_DIR", self.cache),
            patch.object(face_embedding, "MODEL_CACHE_DIR", self.cache),
            patch.object(face_detector, "FACE_DET_DIR", str(folder / "facedet")),
            patch.object(bird, "BIRD_MODEL_DIR", str(folder / "bird")),
            patch.object(audio_model, "SHERPA_MODEL_DIR", str(folder / "sherpa-onnx")),
            patch.object(audio_model, "WHISPER_MODEL_DIR", str(folder / "whisper")),
        ]
        for module in ("jina_v1_embedding", "jina_v2_embedding"):
            patches.append(
                patch(f"frigate.embeddings.onnx.{module}.MODEL_CACHE_DIR", self.cache)
            )

        for each in patches:
            each.start()
            self.addCleanup(each.stop)

    def config(self, **extra) -> FrigateConfig:
        return FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                # the licence policy has tests of its own
                "allow_restricted_models": True,
                "cameras": {
                    "gate": {
                        "ffmpeg": {
                            "inputs": [{"path": "rtsp://x/1", "roles": ["detect"]}]
                        },
                        "detect": {"height": 720, "width": 1280, "fps": 5},
                    }
                },
            }
            | extra
        )

    def put(self, name: str, content: bytes | None = None) -> Path:
        path = Path(self.cache, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(5000) if content is None else content)
        return path

    def embeddings(self, **semantic_search) -> Embeddings:
        config = self.config(semantic_search={"enabled": True, **semantic_search})
        with patch("frigate.embeddings.embeddings.InterProcessRequestor"):
            return Embeddings(config, MagicMock(), MagicMock())

    def faces(self):
        return face.FaceRealTimeProcessor(
            self.config(face_recognition={"enabled": True}),
            self.requestor,
            MagicMock(),
            MagicMock(),
        )

    def birds(self):
        return bird.BirdRealTimeProcessor(self.config(), MagicMock(), MagicMock())

    def plates(self):
        return LicensePlateModelRunner(self.requestor)


class TestEveryFunctionNamesItsFiles(OfflineTest):
    """Missing and damaged files give one clear error in every function."""

    FILES = {
        "faces": [
            "facedet/facedet.onnx",
            "facedet/landmarkdet.yaml",
            "facedet/facenet.tflite",
        ],
        "birds": ["bird/bird.tflite", "bird/birdmap.txt"],
        "plates": [
            "paddleocr-onnx/detection_v5-small.onnx",
            "paddleocr-onnx/classification.onnx",
            "paddleocr-onnx/recognition_v4.onnx",
            "paddleocr-onnx/ppocr_keys_v1.txt",
            "yolov9_license_plate/yolov9-256-license-plates.onnx",
        ],
        "live transcription": [
            "sherpa-onnx/encoder.onnx",
            "sherpa-onnx/decoder.onnx",
            "sherpa-onnx/joiner.onnx",
            "sherpa-onnx/tokens.txt",
        ],
        "search v1": [
            "jinaai/jina-clip-v1/text_model_fp16.onnx",
            "jinaai/jina-clip-v1/tokenizer/tokenizer_config.json",
            "jinaai/jina-clip-v1/vision_model_quantized.onnx",
            "jinaai/jina-clip-v1/preprocessor_config.json",
        ],
        "search v2": [
            "jinaai/jina-clip-v2/model_quantized.onnx",
            "jinaai/jina-clip-v2/preprocessor_config.json",
            "jinaai/jina-clip-v2/tokenizer/tokenizer_config.json",
        ],
    }

    def builds(self):
        return {
            "faces": self.faces,
            "birds": self.birds,
            "plates": self.plates,
            "live transcription": AudioTranscriptionModelRunner,
            "search v1": lambda: self.embeddings().load_models(),
            "search v2": lambda: self.embeddings(model="jinav2").load_models(),
        }

    def test_missing_files(self):
        for name, build in self.builds().items():
            with self.subTest(name):
                with self.assertRaises(ModelUnavailableError) as caught:
                    build()

                self.assertTrue(caught.exception.missing)
                self.assertEqual(
                    sorted(caught.exception.files), sorted(self.FILES[name])
                )

    def test_damaged_files_are_named_and_stay(self):
        for name, build in self.builds().items():
            with self.subTest(name):
                before = {f: self.put(f).read_bytes() for f in self.FILES[name]}

                with self.assertRaises(ModelUnavailableError) as caught:
                    build()

                self.assertFalse(caught.exception.missing)
                self.assertTrue(caught.exception.files)
                for file, content in before.items():
                    self.assertEqual(Path(self.cache, file).read_bytes(), content)

    def test_whisper(self):
        with self.assertRaises(ModelUnavailableError) as caught:
            load_whisper_model("tiny", "cpu", "int8")

        self.assertTrue(caught.exception.missing)

        repo = "whisper/models--Systran--faster-whisper-tiny"
        self.put(f"{repo}/refs/main", b"abc")
        self.put(f"{repo}/snapshots/abc/model.bin")
        self.put(f"{repo}/snapshots/abc/config.json", b"{}")

        with self.assertRaises(ModelUnavailableError) as caught:
            load_whisper_model("tiny", "cpu", "int8")

        self.assertFalse(caught.exception.missing)

    def test_a_cut_whisper_word_list_is_noticed(self):
        # as the download leaves it: a link to a file named by its Git checksum
        words = b"one\ntwo\nthree\n"
        name = hashlib.sha1(b"blob %d\0" % len(words) + words).hexdigest()
        repo = "whisper/models--Systran--faster-whisper-tiny"
        self.put(f"{repo}/refs/main", b"abc")
        self.put(f"{repo}/snapshots/abc/model.bin")
        blob = self.put(f"{repo}/blobs/{name}", words)
        link = Path(self.cache, repo, "snapshots/abc/vocabulary.txt")
        link.symlink_to(blob)

        # the library itself is happy with both
        with patch.object(load_faster_whisper(), "WhisperModel"):
            load_whisper_model("tiny", "cpu", "int8")
            blob.write_bytes(words[:-3])

            with self.assertRaises(ModelUnavailableError) as caught:
                load_whisper_model("tiny", "cpu", "int8")

        self.assertFalse(caught.exception.missing)
        self.assertEqual(caught.exception.files, [repo])

    def test_a_cut_bird_list_is_noticed(self):
        self.put("bird/bird.tflite", SMALL_MODEL)
        self.put("bird/birdmap.txt", b"0 a (b)\n")

        with self.assertRaises(ModelUnavailableError) as caught:
            self.birds()

        self.assertEqual(caught.exception.files, ["bird/birdmap.txt"])

    def test_a_cut_model_cannot_end_the_process(self):
        # loading such a file in this process can be a segmentation fault
        self.put("bird/birdmap.txt", b"0 a (b)\n" * 3)

        for length in range(50, len(SMALL_MODEL) - 50, 150):
            with self.subTest(length):
                self.put("bird/bird.tflite", SMALL_MODEL[:length])

                with self.assertRaises(ModelUnavailableError) as caught:
                    self.birds()

                self.assertFalse(caught.exception.missing)

    def test_an_unfinished_tokenizer_download_starts_again(self):
        self.put("jinaai/jina-clip-v1/tokenizer/models--x/blobs/y")

        with self.assertRaises(ModelUnavailableError):
            self.embeddings().load_models()

        self.assertFalse(
            Path(self.cache, "jinaai/jina-clip-v1/tokenizer/models--x").exists()
        )


class TestModelFeature(OfflineTest):
    """The tries, the notice and the way back."""

    def setUp(self):
        super().setUp()
        self.now = 1000.0
        clock = patch.object(
            model_feature, "time", SimpleNamespace(monotonic=lambda: self.now)
        )
        clock.start()
        self.addCleanup(clock.stop)
        self.tries = 0

    def feature(self) -> ModelFeature:
        def build():
            self.tries += 1
            return self.birds()

        return ModelFeature("bird_classification", ["bird"], build)

    def step(self, feature: ModelFeature, seconds: float = 0):
        """Let time pass, then poll until a started try is over."""
        self.now += seconds
        result = feature.poll()
        if feature._thread is not None:
            feature.wait(30)
            result = feature.poll()
        return result

    def test_pauses_grow_to_an_hour(self):
        feature = self.feature()
        feature.start()
        feature.wait(30)
        self.assertIsNone(feature.poll())
        self.assertEqual(self.tries, 1)

        pause = FIRST_RETRY
        for tries in range(2, 12):
            self.step(feature, pause - 1)
            self.assertEqual(self.tries, tries - 1)
            self.step(feature, 1)
            self.assertEqual(self.tries, tries)
            pause = min(pause * 2, LONGEST_RETRY)

        self.assertEqual(pause, LONGEST_RETRY)
        self.assertEqual(list(self.notices), ["models_missing:bird_classification"])

    def test_new_files_start_a_try_and_remove_the_notice(self):
        feature = self.feature()
        feature.start()
        feature.wait(30)
        feature.poll()
        self.assertIn("models_missing:bird_classification", self.notices)

        self.put("bird/bird.tflite")
        self.put("bird/birdmap.txt", b"0 a (b)\n" * 3)
        # first the files must stop changing
        self.assertIsNone(self.step(feature, 10))
        self.assertEqual(self.tries, 1)
        self.assertIsNone(self.step(feature, 10))
        self.assertEqual(self.tries, 2)
        # one notice, and it says what is wrong now
        self.assertEqual(list(self.notices), ["models_damaged:bird_classification"])
        self.assertEqual(
            self.notices["models_damaged:bird_classification"],
            {
                "feature": "bird_classification",
                "files": "bird/bird.tflite",
                "folder": self.cache,
            },
        )

        self.put("bird/bird.tflite", SMALL_MODEL)
        self.step(feature, 10)
        built = self.step(feature, 10)
        self.assertIsInstance(built, bird.BirdRealTimeProcessor)
        self.assertEqual(self.notices, {})

        # the result comes once, and there are no more tries
        self.assertIsNone(self.step(feature, LONGEST_RETRY * 2))
        self.assertEqual(self.tries, 3)

    def test_an_unexpected_error_does_not_leave_the_thread(self):
        def build():
            raise TypeError("something else")

        feature = ModelFeature("face_recognition", ["facedet"], build)
        feature.start()
        feature.wait(30)
        self.assertIsNone(feature.poll())
        self.assertIn("models_damaged:face_recognition", self.notices)


class TestMaintainerWithoutModels(OfflineTest):
    """The whole maintainer with every function on and an empty model folder."""

    def maintainer(self) -> EmbeddingMaintainer:
        camera = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://x/1", "roles": ["detect", "audio"]}]
            },
            "detect": {"height": 720, "width": 1280, "fps": 5},
            "audio": {"enabled": True},
        }
        config = self.config(
            cameras={"gate": camera},
            semantic_search={"enabled": True},
            face_recognition={"enabled": True},
            lpr={"enabled": True},
            classification={"bird": {"enabled": True}},
            audio_transcription={"enabled": True},
        )
        connections = (
            "CameraConfigUpdateSubscriber",
            "ConfigSubscriber",
            "InterProcessRequestor",
            "EventUpdateSubscriber",
            "EventEndSubscriber",
            "EventMetadataPublisher",
            "EventMetadataSubscriber",
            "RecordingsDataSubscriber",
            "ReviewDataSubscriber",
            "DetectionSubscriber",
            "DetectionPublisher",
            "EmbeddingsResponder",
            "SqliteVecQueueDatabase",
            "GenAIClientManager",
        )
        for name in connections:
            each = patch.object(maintainer_module, name, MagicMock())
            each.start()
            self.addCleanup(each.stop)

        requestor = patch("frigate.embeddings.embeddings.InterProcessRequestor")
        requestor.start()
        self.addCleanup(requestor.stop)

        maintainer = EmbeddingMaintainer(config, MagicMock(), threading.Event())
        maintainer.config_updater.check_for_updates.return_value = {}
        maintainer.enrichment_config_subscriber.check_for_update.return_value = (
            None,
            None,
        )
        for name in ("event", "event_end", "recordings", "review"):
            getattr(
                maintainer, f"{name}_subscriber"
            ).check_for_update.return_value = None
        maintainer.detection_subscriber.check_for_update.return_value = (None, None)
        maintainer.event_metadata_subscriber.check_for_update.return_value = (
            None,
            None,
        )
        return maintainer

    def ask(self, maintainer: EmbeddingMaintainer, topic: str, data):
        answers = []
        maintainer.embeddings_responder.check_for_request.side_effect = (
            lambda handle, _: answers.append(handle(topic, data))
        )
        maintainer._process_requests()
        return answers[0]

    def test_it_runs_with_one_notice_for_each_function(self):
        maintainer = self.maintainer()
        maintainer.start()
        self.addCleanup(maintainer.join, 10)
        self.addCleanup(maintainer.stop_event.set)

        deadline = time.monotonic() + 60
        while len(self.notices) < 5 and time.monotonic() < deadline:
            time.sleep(0.05)

        self.assertTrue(maintainer.is_alive())
        self.assertEqual(
            sorted(self.raised),
            [
                "models_missing:audio_transcription",
                "models_missing:bird_classification",
                "models_missing:face_recognition",
                "models_missing:license_plates",
                "models_missing:semantic_search",
            ],
        )

        # a search gets its answer at once
        before = time.monotonic()
        self.assertIsNone(self.ask(maintainer, "generate_search", "a red car"))
        self.assertLess(time.monotonic() - before, 1)

    def test_a_function_starts_later_and_gets_missed_changes(self):
        self.put("bird/birdmap.txt", b"0 a (b)\n" * 3)
        maintainer = self.maintainer()
        maintainer._poll_model_features()
        self.assertEqual(maintainer.realtime_processors, [])

        changed = maintainer.config.classification.model_copy(deep=True)
        changed.bird.threshold = 0.42
        maintainer.enrichment_config_subscriber.check_for_update.return_value = (
            "config/classification",
            changed,
        )
        maintainer._check_enrichment_config_updates()

        self.put("bird/bird.tflite", SMALL_MODEL)
        for each, _ in maintainer._model_features:
            each._retry_at = 0
        maintainer._poll_model_features()
        for each, _ in maintainer._model_features:
            each.wait(60)
        maintainer._poll_model_features()

        self.assertEqual(
            [type(p) for p in maintainer.realtime_processors],
            [bird.BirdRealTimeProcessor],
        )
        self.assertEqual(maintainer.config.classification.bird.threshold, 0.42)
        self.assertNotIn("models_missing:bird_classification", self.notices)


if __name__ == "__main__":
    unittest.main()
