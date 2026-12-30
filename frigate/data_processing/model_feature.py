"""Run a function that needs model files, also when the files are not there.

Smart search, faces, birds, plates and transcription load their models here.
A model that is missing or does not load turns only its own function off. One
notice says what is wrong, and the function comes back by itself.
"""

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from itertools import chain
from typing import Generic, TypeVar

from frigate.const import MODEL_CACHE_DIR
from frigate.notices import raise_notice, resolve_notice
from frigate.util.downloader import ModelUnavailableError

logger = logging.getLogger(__name__)

T = TypeVar("T")

# seconds between tries, doubled after every failed one
FIRST_RETRY = 60
LONGEST_RETRY = 60 * 60

# how often the model folders are looked at for files that were put there
FILE_CHECK_INTERVAL = 10

MODELS_MISSING = "models_missing"
MODELS_DAMAGED = "models_damaged"

# every function that can be off, also the scope of its notice
SEMANTIC_SEARCH = "semantic_search"
FACE_RECOGNITION = "face_recognition"
BIRD_CLASSIFICATION = "bird_classification"
LICENSE_PLATES = "license_plates"
AUDIO_TRANSCRIPTION = "audio_transcription"
LIVE_TRANSCRIPTION = "live_transcription"

ALL_FEATURES = frozenset(
    {
        SEMANTIC_SEARCH,
        FACE_RECOGNITION,
        BIRD_CLASSIFICATION,
        LICENSE_PLATES,
        AUDIO_TRANSCRIPTION,
        LIVE_TRANSCRIPTION,
    }
)

# names of files that only exist while a download is running
_TEMPORARY_SUFFIXES = (".part", ".lock", ".incomplete")

Signature = frozenset[tuple[str, int, int]]


def resolve_feature_notices(name: str) -> None:
    """Remove the notices of a function that works or is not in use."""
    resolve_notice(MODELS_MISSING, name)
    resolve_notice(MODELS_DAMAGED, name)


def _signature(folders: Sequence[str]) -> Signature:
    """Names, sizes and times of the files in the model folders."""
    found = set()

    for root, _, names in chain.from_iterable(
        os.walk(os.path.join(MODEL_CACHE_DIR, folder)) for folder in folders
    ):
        for name in names:
            if name.endswith(_TEMPORARY_SUFFIXES):
                continue

            path = os.path.join(root, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue

            found.add((path, stat.st_size, stat.st_mtime_ns))

    return frozenset(found)


class ModelFeature(Generic[T]):
    """Builds one function in a thread and tries again until it works.

    The owner calls poll() from its loop. It never waits, and it returns the
    result of the build function exactly once.
    """

    def __init__(
        self, name: str, folders: Sequence[str], build: Callable[[], T]
    ) -> None:
        """
        Args:
            name: One of ALL_FEATURES
            folders: Where the files are, inside the folder with all models. A
                change in them starts a new try
            build: Loads the models and returns what the owner needs. Runs
                again from the start for every try, in its own thread
        """
        self.name = name
        self.folders = folders
        self._build = build
        self._thread: threading.Thread | None = None
        self._result: T | None = None
        self._error: Exception | None = None
        self._done = False
        self._delay = FIRST_RETRY
        self._retry_at = 0.0
        self._next_file_check = 0.0
        # the files as they were at the last failed try and at the last check
        self._failed_with: Signature = frozenset()
        self._last_seen: Signature = frozenset()

    def start(self) -> None:
        """Start the first try."""
        self._start_try()

    def wait(self, timeout: float) -> None:
        """Wait for the end of the running try, but not longer than timeout."""
        if self._thread is not None:
            self._thread.join(max(0, timeout))

    def poll(self) -> T | None:
        """The built function when it has just become ready, otherwise None."""
        if self._done:
            return None

        if self._thread is not None:
            if self._thread.is_alive():
                return None

            self._thread = None

            if self._error is None:
                self._done = True
                result, self._result = self._result, None
                resolve_feature_notices(self.name)
                return result

            self._handle_failure(self._error)
            return None

        if time.monotonic() >= self._retry_at or self._files_changed():
            self._start_try()

        return None

    def _start_try(self) -> None:
        self._error = None
        self._thread = threading.Thread(
            target=self._try, name=f"load_{self.name}", daemon=True
        )
        self._thread.start()

    def _try(self) -> None:
        try:
            self._result = self._build()
        except Exception as e:
            self._error = e

    def _handle_failure(self, error: Exception) -> None:
        now = time.monotonic()
        self._retry_at = now + self._delay
        self._next_file_check = now + FILE_CHECK_INTERVAL
        self._failed_with = self._last_seen = _signature(self.folders)

        if isinstance(error, ModelUnavailableError):
            logger.error(
                "%s is off, next try in %d seconds: %s", self.name, self._delay, error
            )
        else:
            logger.error(
                "%s is off, next try in %d seconds",
                self.name,
                self._delay,
                exc_info=error,
            )

        self._delay = min(self._delay * 2, LONGEST_RETRY)
        self._report(error)

    def _report(self, error: Exception) -> None:
        damaged = isinstance(error, ModelUnavailableError) and not error.missing
        files = error.files if isinstance(error, ModelUnavailableError) else []

        if damaged or not files:
            kind, other = MODELS_DAMAGED, MODELS_MISSING
        else:
            kind, other = MODELS_MISSING, MODELS_DAMAGED

        # a file that was missing can be damaged now, one notice is enough
        resolve_notice(other, self.name)
        raise_notice(
            kind,
            scope=self.name,
            params={
                "feature": self.name,
                "files": ", ".join(files or self.folders),
                "folder": MODEL_CACHE_DIR,
            },
        )

    def _files_changed(self) -> bool:
        """Whether somebody changed the model files and has finished with it."""
        now = time.monotonic()

        if now < self._next_file_check:
            return False

        self._next_file_check = now + FILE_CHECK_INTERVAL
        seen = _signature(self.folders)
        copied = seen == self._last_seen
        self._last_seen = seen

        if not copied or seen == self._failed_with:
            return False

        logger.info("The model files of %s changed, trying again", self.name)
        self._delay = FIRST_RETRY
        return True
