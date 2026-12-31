"""Load faster-whisper without PyAV."""

import importlib
import sys
import threading
from types import ModuleType
from typing import Any

_import_lock = threading.Lock()


class _MissingPyAV(ModuleType):
    """Stand-in for the av module while faster-whisper is imported."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        raise RuntimeError(
            "PyAV is not part of this product. Decode audio with the ffmpeg "
            "program and pass faster-whisper a 16 kHz float32 array instead of a file"
        )


def load_faster_whisper() -> ModuleType:
    """Import faster-whisper on demand and never load PyAV with it.

    PyAV bundles FFmpeg libraries built with GPL encoders and would load them
    into our own process. faster-whisper imports it unconditionally but uses it
    only to decode files, and we always hand over decoded samples.

    Returns:
        The faster_whisper module
    """
    with _import_lock:
        if "faster_whisper" in sys.modules or "av" in sys.modules:
            return importlib.import_module("faster_whisper")

        sys.modules["av"] = _MissingPyAV("av")

        try:
            return importlib.import_module("faster_whisper")
        finally:
            # other libraries probe for av, so do not leave the stand-in behind
            del sys.modules["av"]
