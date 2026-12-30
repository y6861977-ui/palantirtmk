"""Speech transcription stays unloaded until it is on and never uses PyAV."""

import io
import subprocess
import sys
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from frigate.config import FrigateConfig
from frigate.data_processing.post.audio_transcription import (
    AudioTranscriptionPostProcessor,
)
from frigate.util.audio import pcm16_to_wav, wav_to_float32

SPEECH_MODULES = ("av", "faster_whisper", "ctranslate2", "sherpa_onnx", "librosa")

CONFIG = {
    "mqtt": {"enabled": False},
    "cameras": {
        "back": {
            "ffmpeg": {
                "inputs": [
                    {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect", "audio"]}
                ]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
    },
}


def _run_python(code: str) -> str:
    """Run code in a fresh interpreter, where nothing is imported yet."""
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=300
    )

    if result.returncode != 0:
        raise AssertionError(result.stderr)

    return result.stdout.strip().splitlines()[-1]


class TestTranscriptionOffByDefault(unittest.TestCase):
    def test_config_default_is_off(self):
        config = FrigateConfig(**CONFIG)

        self.assertFalse(config.audio_transcription.enabled)
        self.assertFalse(config.audio_transcription.live_enabled)
        self.assertFalse(config.cameras["back"].audio_transcription.enabled)
        self.assertFalse(config.cameras["back"].audio_transcription.live_enabled)

    def test_no_process_imports_a_speech_library(self):
        for module in (
            "frigate.app",
            "frigate.api.fastapi_app",
            "frigate.events.audio",
            "frigate.embeddings.maintainer",
        ):
            with self.subTest(module=module):
                loaded = _run_python(
                    f"import sys, {module}\n"
                    f"print([m for m in {SPEECH_MODULES!r} if m in sys.modules])"
                )
                self.assertEqual(loaded, "[]")


class TestFasterWhisperWithoutPyAV(unittest.TestCase):
    def test_import_does_not_load_pyav(self):
        output = _run_python(
            "import sys\n"
            "from frigate.data_processing.common.audio_transcription.whisper "
            "import load_faster_whisper\n"
            "fw = load_faster_whisper()\n"
            "maps = open('/proc/self/maps').read()\n"
            "print(callable(fw.WhisperModel), callable(fw.download_model), "
            "'av' in sys.modules, 'libx264' in maps, 'libavcodec' in maps)"
        )

        self.assertEqual(output, "True True False False False")

    def test_decoding_a_file_names_the_reason(self):
        output = _run_python(
            "from frigate.data_processing.common.audio_transcription.whisper "
            "import load_faster_whisper\n"
            "fw = load_faster_whisper()\n"
            "try:\n"
            "    fw.decode_audio('/tmp/none.wav')\n"
            "except RuntimeError as e:\n"
            "    print(e)"
        )

        self.assertIn("PyAV is not part of this product", output)


class TestWavToFloat32(unittest.TestCase):
    def test_scales_samples(self):
        samples = np.array([0, 16384, -32768, 32767], dtype=np.int16)
        result = wav_to_float32(pcm16_to_wav(samples))

        self.assertEqual(result.dtype, np.float32)
        np.testing.assert_allclose(result, [0, 0.5, -1.0, 32767 / 32768])

    def test_empty_audio(self):
        empty = pcm16_to_wav(np.array([], dtype=np.int16))

        self.assertEqual(wav_to_float32(empty).size, 0)

    def test_rejects_other_layouts(self):
        for channels, width, rate in ((2, 2, 16000), (1, 1, 16000), (1, 2, 8000)):
            with self.subTest(channels=channels, width=width, rate=rate):
                buffer = io.BytesIO()

                with wave.open(buffer, "wb") as wav:
                    wav.setnchannels(channels)
                    wav.setsampwidth(width)
                    wav.setframerate(rate)
                    wav.writeframes(b"\x00" * 8)

                with self.assertRaises(ValueError):
                    wav_to_float32(buffer.getvalue())

    def test_rejects_garbage(self):
        for data in (b"", b"RIFF", b"not a wav file at all"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                wav_to_float32(data)


class TestRecordingPath(unittest.TestCase):
    def _transcribe(self, wav: bytes) -> tuple[str | None, MagicMock]:
        config = FrigateConfig(
            **{
                **CONFIG,
                "audio": {"enabled": True},
                "audio_transcription": {"enabled": True},
            }
        )
        model = MagicMock()
        model.transcribe.return_value = (
            [MagicMock(text=" hello"), MagicMock(text=" there ")],
            MagicMock(language="en", language_probability=1.0),
        )

        with (
            patch(
                "frigate.data_processing.post.audio_transcription.load_faster_whisper"
            ) as load,
            patch("frigate.data_processing.post.audio_transcription.os.makedirs"),
        ):
            load.return_value.WhisperModel.return_value = model
            processor = AudioTranscriptionPostProcessor(
                config, MagicMock(), MagicMock(), MagicMock()
            )

        text = processor._AudioTranscriptionPostProcessor__transcribe_audio(wav)
        return text, model

    def test_whisper_receives_samples_not_a_file(self):
        samples = np.arange(-800, 800, dtype=np.int16)
        text, model = self._transcribe(pcm16_to_wav(samples))

        self.assertEqual(text, "hello there")
        passed = model.transcribe.call_args.args[0]
        self.assertIsInstance(passed, np.ndarray)
        np.testing.assert_array_equal(passed, samples.astype(np.float32) / 32768.0)

    def test_empty_recording_is_skipped(self):
        text, model = self._transcribe(pcm16_to_wav(np.array([], dtype=np.int16)))

        self.assertIsNone(text)
        model.transcribe.assert_not_called()


class TestRequirements(unittest.TestCase):
    def test_faster_whisper_is_only_installed_without_dependencies(self):
        docker = Path(__file__).parents[2] / "docker"

        if not docker.is_dir():
            self.skipTest("docker files are not part of this image")

        for path in docker.rglob("requirements*.txt"):
            names = [
                line.split("=")[0].split(">")[0].strip().lower()
                for line in path.read_text().splitlines()
                if line.strip() and not line.startswith("#")
            ]
            self.assertNotIn("av", names, path)

            if path.name != "requirements-wheels-nodeps.txt":
                self.assertNotIn("faster-whisper", names, path)

        dockerfile = (docker / "main" / "Dockerfile").read_text()
        self.assertIn("--no-deps -r /requirements-wheels-nodeps.txt", dockerfile)
        self.assertIn("pip3 install --no-deps -U /deps/wheels/*.whl", dockerfile)


if __name__ == "__main__":
    unittest.main()
