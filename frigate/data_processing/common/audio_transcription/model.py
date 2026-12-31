"""Set up audio transcription models based on model size."""

import hashlib
import logging
import os
import re
from typing import Any

from frigate.const import MODEL_CACHE_DIR
from frigate.data_processing.common.audio_transcription.whisper import (
    load_faster_whisper,
)
from frigate.util.downloader import (
    ModelDownloader,
    ModelUnavailableError,
    load_model,
)

logger = logging.getLogger(__name__)

SHERPA_MODEL_DIR = os.path.join(MODEL_CACHE_DIR, "sherpa-onnx")
WHISPER_MODEL_DIR = os.path.join(MODEL_CACHE_DIR, "whisper")


def _check_whisper_files(folder: str) -> None:
    """Raise ValueError when a settings or word list file is cut or changed.

    The library also loads a cut word list. The cache names these files after
    their Git checksum, so that tells. The model itself fails to load.
    """
    for name in os.listdir(folder):
        path = os.path.realpath(os.path.join(folder, name))
        expected = os.path.basename(path)

        if not re.fullmatch(r"[0-9a-f]{40}", expected):
            continue

        with open(path, "rb") as f:
            content = f.read()

        header = b"blob %d\0" % len(content)

        if hashlib.sha1(header + content, usedforsecurity=False).hexdigest() != (
            expected
        ):
            raise ValueError(f"{name} is damaged")


def load_whisper_model(size: str, device: str, compute_type: str) -> Any:
    """Load a Whisper model, and download it first when it is not there.

    Raises ModelUnavailableError when its files are missing or damaged.
    """
    # Import dynamically to avoid crashes on systems without AVX support
    faster_whisper = load_faster_whisper()

    os.makedirs(WHISPER_MODEL_DIR, exist_ok=True)

    def find(local_files_only: bool) -> str | None:
        try:
            path = faster_whisper.download_model(
                size, local_files_only=local_files_only, cache_dir=WHISPER_MODEL_DIR
            )
        except Exception as e:
            logger.debug("Whisper model %s was not found: %s", size, e)
            return None

        # a download that was cut off leaves the folder without the model
        return path if os.path.exists(os.path.join(path, "model.bin")) else None

    path = find(local_files_only=True) or find(local_files_only=False)
    # the whole folder of the model: its files are links into another part of it,
    # so replacing or deleting less would leave a damaged file in use
    model_folder = f"models--Systran--faster-whisper-{size}"
    models: list[Any] = []

    if path is None:
        raise ModelUnavailableError("whisper", [f"whisper/{model_folder}"])

    def load() -> None:
        _check_whisper_files(path)
        models.append(
            faster_whisper.WhisperModel(path, device=device, compute_type=compute_type)
        )

    load_model("whisper", WHISPER_MODEL_DIR, [model_folder], load)
    return models[0]


class AudioTranscriptionModelRunner:
    """The model for live transcription, shared by all cameras.

    Raises ModelUnavailableError when its files are missing or damaged.
    """

    def __init__(
        self,
        device: str = "CPU",
        model_size: str = "small",
    ):
        # a sherpa_onnx.OnlineRecognizer, which is not imported while off
        self.model: Any = None

        if model_size == "large":
            # every camera loads its own copy when it starts to transcribe, so
            # this one only proves that the files are there and can be loaded
            load_whisper_model("tiny", device="cpu", compute_type="int8")
            return

        # small model as default
        HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co")
        base = f"{HF_ENDPOINT}/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/resolve/main"
        self.model_files = {
            "encoder.onnx": f"{base}/encoder-epoch-99-avg-1-chunk-16-left-128.onnx",
            "decoder.onnx": f"{base}/decoder-epoch-99-avg-1-chunk-16-left-128.onnx",
            "joiner.onnx": f"{base}/joiner-epoch-99-avg-1-chunk-16-left-128.onnx",
            "tokens.txt": f"{base}/tokens.txt",
        }

        if not all(
            os.path.exists(os.path.join(SHERPA_MODEL_DIR, n)) for n in self.model_files
        ):
            downloader = ModelDownloader(
                model_name="sherpa-onnx",
                download_path=SHERPA_MODEL_DIR,
                file_names=list(self.model_files.keys()),
                download_func=self.__download_models,
            )
            downloader.ensure_model_files()
            downloader.wait_for_download()

        load_model(
            "sherpa-onnx",
            SHERPA_MODEL_DIR,
            list(self.model_files.keys()),
            self.__load,
        )

    def __load(self) -> None:
        # sherpa ends the whole process when it cannot read this file
        try:
            with open(
                os.path.join(SHERPA_MODEL_DIR, "tokens.txt"), encoding="utf-8"
            ) as f:
                ids = [int(line.split()[-1]) for line in f if line.strip()]
        except ValueError as e:
            raise ValueError(f"tokens.txt: {e}") from e

        if not ids:
            raise ValueError("tokens.txt is empty")

        # imported here because only live transcription with it needs it
        import sherpa_onnx

        self.model = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=os.path.join(SHERPA_MODEL_DIR, "tokens.txt"),
            encoder=os.path.join(SHERPA_MODEL_DIR, "encoder.onnx"),
            decoder=os.path.join(SHERPA_MODEL_DIR, "decoder.onnx"),
            joiner=os.path.join(SHERPA_MODEL_DIR, "joiner.onnx"),
            num_threads=2,
            sample_rate=16000,
            feature_dim=80,
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=2.4,
            rule2_min_trailing_silence=1.2,
            rule3_min_utterance_length=300,
            decoding_method="greedy_search",
            provider="cpu",
        )

    def __download_models(self, path: str) -> None:
        try:
            file_name = os.path.basename(path)
            ModelDownloader.download_from_url(self.model_files[file_name], path)
        except Exception as e:
            logger.error(f"Failed to download {path}: {e}")
