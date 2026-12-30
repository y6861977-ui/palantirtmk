"""Handle processing images to classify birds."""

import logging
import os
from typing import Any

import cv2
import numpy as np

from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataTypeEnum,
)
from frigate.config import FrigateConfig
from frigate.const import MODEL_CACHE_DIR
from frigate.log import suppress_stderr_during
from frigate.util.downloader import ModelDownloader, load_all, load_model
from frigate.util.image import calculate_region
from frigate.util.tflite import check_tflite_model

from ..types import DataProcessorMetrics
from .api import RealTimeProcessorApi

try:
    from tflite_runtime.interpreter import Interpreter
except ModuleNotFoundError:
    from ai_edge_litert.interpreter import Interpreter

logger = logging.getLogger(__name__)

BIRD_MODEL_DIR = os.path.join(MODEL_CACHE_DIR, "bird")


class BirdRealTimeProcessor(RealTimeProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        sub_label_publisher: EventMetadataPublisher,
        metrics: DataProcessorMetrics,
    ):
        super().__init__(config, metrics)
        self.interpreter: Interpreter | None = None
        self.sub_label_publisher = sub_label_publisher
        self.tensor_input_details: list[dict[str, Any]] | None = None
        self.tensor_output_details: list[dict[str, Any]] | None = None
        self.detected_birds: dict[str, float] = {}
        self.labelmap: dict[int, str] = {}

        GITHUB_RAW_ENDPOINT = os.environ.get(
            "GITHUB_RAW_ENDPOINT", "https://raw.githubusercontent.com"
        )
        self.model_files = {
            "bird.tflite": f"{GITHUB_RAW_ENDPOINT}/google-coral/test_data/master/mobilenet_v2_1.0_224_inat_bird_quant.tflite",
            "birdmap.txt": f"{GITHUB_RAW_ENDPOINT}/google-coral/test_data/master/inat_bird_labels.txt",
        }

        if not all(
            os.path.exists(os.path.join(BIRD_MODEL_DIR, n)) for n in self.model_files
        ):
            downloader = ModelDownloader(
                model_name="bird",
                download_path=BIRD_MODEL_DIR,
                file_names=list(self.model_files.keys()),
                download_func=self.__download_models,
            )
            downloader.ensure_model_files()
            downloader.wait_for_download()

        load_all(
            lambda: load_model(
                "bird", BIRD_MODEL_DIR, ["bird.tflite"], self.__build_detector
            ),
            lambda: load_model(
                "bird", BIRD_MODEL_DIR, ["birdmap.txt"], self.__load_labels
            ),
        )

    def __download_models(self, path: str) -> None:
        try:
            file_name = os.path.basename(path)
            ModelDownloader.download_from_url(self.model_files[file_name], path)
        except Exception as e:
            logger.error(f"Failed to download {path}: {e}")

    def __build_detector(self) -> None:
        model_path = os.path.join(BIRD_MODEL_DIR, "bird.tflite")
        check_tflite_model(model_path)

        # Suppress TFLite delegate creation messages that bypass Python logging
        with suppress_stderr_during("tflite_interpreter_init"):
            self.interpreter = Interpreter(
                model_path=model_path,
                num_threads=2,
            )
            self.interpreter.allocate_tensors()
        self.tensor_input_details = self.interpreter.get_input_details()
        self.tensor_output_details = self.interpreter.get_output_details()

    def __load_labels(self) -> None:
        with open(os.path.join(BIRD_MODEL_DIR, "birdmap.txt"), encoding="utf-8") as f:
            for i, line in enumerate(f):
                self.labelmap[i] = line[line.find("(") + 1 : line.find(")")]

        # one name for every result of the model, a cut file has fewer
        if (
            self.tensor_output_details
            and len(self.labelmap) < self.tensor_output_details[0]["shape"][-1]
        ):
            raise ValueError(f"only {len(self.labelmap)} names in the file")

    def process_frame(self, obj_data: dict[str, Any], frame: np.ndarray) -> None:
        if (
            not self.interpreter
            or not self.tensor_input_details
            or not self.tensor_output_details
        ):
            return

        if obj_data["label"] != "bird":
            return

        x, y, x2, y2 = calculate_region(
            frame.shape,
            obj_data["box"][0],
            obj_data["box"][1],
            obj_data["box"][2],
            obj_data["box"][3],
            int(
                max(
                    obj_data["box"][1] - obj_data["box"][0],
                    obj_data["box"][3] - obj_data["box"][2],
                )
                * 1.1
            ),
            1.0,
        )

        rgb = cv2.cvtColor(frame, cv2.COLOR_YUV2RGB_I420)
        input = rgb[
            y:y2,
            x:x2,
        ]

        if input.shape != (224, 224):
            try:
                input = cv2.resize(input, (224, 224))
            except Exception:
                logger.warning("Failed to resize image for bird classification")
                return

        input = np.expand_dims(input, axis=0)
        self.interpreter.set_tensor(self.tensor_input_details[0]["index"], input)
        self.interpreter.invoke()
        res: np.ndarray = self.interpreter.get_tensor(
            self.tensor_output_details[0]["index"]
        )[0]
        probs = res / res.sum(axis=0)
        best_id = int(np.argmax(probs))

        if best_id == 964:
            logger.debug("No bird classification was detected.")
            return

        score = round(probs[best_id], 2)

        if score < self.config.classification.bird.threshold:
            logger.debug(f"Score {score} is not above required threshold")
            return

        previous_score = self.detected_birds.get(obj_data["id"], 0.0)

        if score <= previous_score:
            logger.debug(f"Score {score} is worse than previous score {previous_score}")
            return

        self.sub_label_publisher.publish(
            (obj_data["id"], self.labelmap[best_id], score),
            EventMetadataTypeEnum.sub_label.value,
        )
        self.detected_birds[obj_data["id"]] = score

    CONFIG_UPDATE_TOPIC = "config/classification"

    def update_config(self, topic: str, payload: Any) -> None:
        """Update bird classification config at runtime."""
        if topic != self.CONFIG_UPDATE_TOPIC:
            return

        self.config.classification = payload
        logger.debug("Bird classification config updated dynamically")

    def handle_request(
        self, topic: str, request_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        return None

    def expire_object(self, object_id: str, camera: str) -> None:
        if object_id in self.detected_birds:
            self.detected_birds.pop(object_id)
