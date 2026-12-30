"""Base class for onnx embedding implementations."""

import logging
import os
import shutil
from abc import ABC, abstractmethod
from io import BytesIO
from typing import Any

import numpy as np
import requests
from PIL import Image

from frigate.comms.inter_process import InterProcessRequestor
from frigate.const import MODEL_CACHE_DIR, UPDATE_MODEL_STATE
from frigate.types import ModelStatusTypesEnum
from frigate.util.downloader import (
    ModelDownloader,
    ModelUnavailableError,
    load_model,
)

logger = logging.getLogger(__name__)


class BaseEmbedding(ABC):
    """Base embedding class."""

    def __init__(self, model_name: str, model_file: str, download_urls: dict[str, str]):
        self.model_name = model_name
        self.model_file = model_file
        self.download_urls = download_urls
        self.downloader: ModelDownloader | None = None
        self.runner: Any = None
        self.download_path = os.path.join(MODEL_CACHE_DIR, model_name)
        self.requestor: InterProcessRequestor | None = None
        # folder with the tokenizer, for the models that have one
        self.tokenizer_file: str | None = None
        # what _load_model_and_utils is reading, to name the damaged file
        self._loading = model_file

    def _needed_files(self) -> list[str]:
        """Files and folders in the model folder that this model needs."""
        names = list(self.download_urls.keys())

        if self.tokenizer_file:
            names.append(self.tokenizer_file)

        return names

    def _remove_unfinished_tokenizer(self) -> None:
        """Remove the folder that an interrupted tokenizer download leaves.

        It holds only the cache folders of the hub, but it would count as
        downloaded. A folder with files of its own stays as it is.
        """
        if not self.tokenizer_file:
            return

        folder = os.path.join(self.download_path, self.tokenizer_file)

        if not os.path.isdir(folder):
            return

        with os.scandir(folder) as entries:
            # the hub writes only this one file next to its folders
            if any(e.is_file() and e.name != "CACHEDIR.TAG" for e in entries):
                return

        shutil.rmtree(folder)

    def _prepare_files(self) -> None:
        """Start the download when a file is missing. Does not load the model."""
        self._remove_unfinished_tokenizer()
        needed = self._needed_files()

        if not all(os.path.exists(os.path.join(self.download_path, n)) for n in needed):
            logger.debug(f"starting model download for {self.model_name}")
            self.downloader = ModelDownloader(
                model_name=self.model_name,
                download_path=self.download_path,
                file_names=needed,
                download_func=self._download_model,
            )
            self.downloader.ensure_model_files()
            return

        logger.debug(f"models are already downloaded for {self.model_name}")
        self._mark_files(needed, ModelStatusTypesEnum.downloaded)

    def _mark_files(self, files: list[str], state: ModelStatusTypesEnum) -> None:
        if self.requestor is not None:
            ModelDownloader.mark_files_state(
                self.requestor, self.model_name, files, state
            )

    def load(self) -> None:
        """Wait for a running download, then load the model once.

        Raises ModelUnavailableError when a file is missing or damaged.
        """
        if self.runner is not None:
            return

        if self.downloader:
            self.downloader.wait_for_download()

        # the tokenizer folder alone says nothing, its files can be missing
        needed = [
            f"{n}/tokenizer_config.json" if n == self.tokenizer_file else n
            for n in self._needed_files()
        ]

        try:
            load_model(
                self.model_name,
                self.download_path,
                needed,
                self._load_model_and_utils,
                lambda: [self._loading],
            )
        except ModelUnavailableError as e:
            # a half loaded model must not be used
            self.runner = None
            names = [f.removeprefix(f"{self.model_name}/") for f in e.files]
            self._mark_files(
                [name.split("/")[0] for name in names], ModelStatusTypesEnum.error
            )
            raise

    def _download_model(self, path: str):
        try:
            file_name = os.path.basename(path)

            if file_name in self.download_urls:
                ModelDownloader.download_from_url(self.download_urls[file_name], path)

            self.downloader.requestor.send_data(
                UPDATE_MODEL_STATE,
                {
                    "model": f"{self.model_name}-{file_name}",
                    "state": ModelStatusTypesEnum.downloaded,
                },
            )
        except Exception:
            self.downloader.requestor.send_data(
                UPDATE_MODEL_STATE,
                {
                    "model": f"{self.model_name}-{file_name}",
                    "state": ModelStatusTypesEnum.error,
                },
            )

    @abstractmethod
    def _load_model_and_utils(self):
        """Load everything the model needs. Only load() calls this."""
        pass

    @abstractmethod
    def _preprocess_inputs(self, raw_inputs: Any) -> Any:
        pass

    @staticmethod
    def _bgr_to_rgb(frame: Any) -> Any:
        if isinstance(frame, np.ndarray) and frame.ndim == 3:
            return np.ascontiguousarray(frame[:, :, ::-1])
        return frame

    def _process_image(self, image, output: str = "RGB") -> Image.Image:
        if isinstance(image, str):
            if image.startswith("http"):
                response = requests.get(image)
                image = Image.open(BytesIO(response.content)).convert(output)
        elif isinstance(image, bytes):
            image = Image.open(BytesIO(image)).convert(output)
        elif isinstance(image, np.ndarray):
            image = Image.fromarray(image)

        return image

    def _postprocess_outputs(self, outputs: Any) -> Any:
        return outputs

    def __call__(
        self, inputs: list[str] | list[Image.Image] | list[str]
    ) -> list[np.ndarray]:
        self.load()
        processed = self._preprocess_inputs(inputs)
        input_names = self.runner.get_input_names()
        onnx_inputs = {name: [] for name in input_names}
        input: dict[str, Any]
        for input in processed:
            for key, value in input.items():
                if key in input_names:
                    onnx_inputs[key].append(value[0])

        for key in input_names:
            if onnx_inputs.get(key):
                onnx_inputs[key] = np.stack(onnx_inputs[key])
            else:
                logger.warning(f"Expected input '{key}' not found in onnx_inputs")

        outputs = self.runner.run(onnx_inputs)[0]
        embeddings = self._postprocess_outputs(outputs)

        return [embedding for embedding in embeddings]
