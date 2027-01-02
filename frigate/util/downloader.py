import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

import requests

from frigate.comms.inter_process import InterProcessRequestor
from frigate.const import MODEL_CACHE_DIR, UPDATE_MODEL_STATE
from frigate.notices import resolve_notice
from frigate.types import ModelStatusTypesEnum
from frigate.util.file import FileLock

logger = logging.getLogger(__name__)

# (connect, read) seconds. The read timeout bounds each socket read rather than
# the whole download, so large models still finish.
DOWNLOAD_TIMEOUT = (15, 60)


# loading a model redirects stderr of the whole process for a moment, so only one
# thread at a time may do it
MODEL_LOAD_LOCK = threading.RLock()


class ModelUnavailableError(Exception):
    """A model cannot be used: its files are missing or do not load.

    Raised instead of the raw load error, so a function without its model can
    be turned off while the process and everything else in it go on.
    """

    def __init__(
        self,
        model_name: str,
        files: list[str],
        *,
        missing: bool = True,
        reason: str = "",
    ) -> None:
        self.model_name = model_name
        # relative to the folder with all models
        self.files = files
        self.missing = missing
        state = "missing" if missing else "damaged"
        text = f"{model_name}: model files {state}: {', '.join(files)}"
        super().__init__(f"{text} ({reason})" if reason else text)


def load_model(
    model_name: str,
    folder: str,
    needed: list[str],
    load: Callable[[], None],
    loading: Callable[[], list[str]] | None = None,
) -> None:
    """Load a model, and say which files are the cause when that fails.

    Args:
        model_name: Name of the model for the log
        folder: Folder with the files
        needed: Files and folders without which there is no use in trying
        load: Loads the model
        loading: The files that were being read when the load failed. Without
            it the files in the error text are named, or else all needed ones
    """

    def names(files: list[str]) -> list[str]:
        # with their folder, because one function can need several folders
        return [
            os.path.relpath(os.path.join(folder, name), MODEL_CACHE_DIR)
            for name in files
        ]

    missing = [n for n in needed if not os.path.exists(os.path.join(folder, n))]

    if missing:
        raise ModelUnavailableError(
            model_name,
            names(missing),
            reason=next(
                (
                    last_download_error[path]
                    for path in (os.path.join(folder, n) for n in missing)
                    if path in last_download_error
                ),
                "",
            ),
        )

    try:
        with MODEL_LOAD_LOCK:
            load()
    except Exception as e:
        named = [n for n in needed if os.path.basename(n) in str(e)]
        raise ModelUnavailableError(
            model_name,
            names(loading() if loading else named or needed),
            missing=False,
            reason=_first_line(e),
        ) from e


def load_all(*loads: Callable[[], None]) -> None:
    """Run every load, then raise one error with all files that are at fault."""
    errors: list[ModelUnavailableError] = []

    for load in loads:
        try:
            load()
        except ModelUnavailableError as e:
            errors.append(e)

    if not errors:
        return

    # missing files come first: they are reported until they are there
    missing = [e for e in errors if e.missing]
    raise ModelUnavailableError(
        ", ".join(dict.fromkeys(e.model_name for e in missing or errors)),
        [f for e in missing or errors for f in e.files],
        missing=bool(missing),
        reason=str(errors[0]),
    ) from errors[0]


# target path -> first line of the last download error for it; every existing
# download function swallows its exceptions, so this is how load_model learns
# why a file is still missing
last_download_error: dict[str, str] = {}


def _first_line(error: BaseException) -> str:
    text = str(error).strip().splitlines()
    return (text[0] if text else type(error).__name__)[:200]


class ModelDownloader:
    def __init__(
        self,
        model_name: str,
        download_path: str,
        file_names: list[str],
        download_func: Callable[[str], None],
        complete_func: Callable[[], None] | None = None,
        silent: bool = False,
    ):
        self.model_name = model_name
        self.download_path = download_path
        self.file_names = file_names
        self.download_func = download_func
        self.complete_func = complete_func
        self.silent = silent
        self.requestor = InterProcessRequestor()
        self.download_thread = None
        self.download_complete = threading.Event()

    def ensure_model_files(self):
        self.mark_files_state(
            self.requestor,
            self.model_name,
            self.file_names,
            ModelStatusTypesEnum.downloading,
        )
        self.download_thread = threading.Thread(
            target=self._download_models,
            name=f"_download_model_{self.model_name}",
            daemon=True,
        )
        self.download_thread.start()

    def _resolve_failure(self, file_name: str) -> None:
        # the function that needs the file has the notice now, this removes the
        # ones that earlier versions left behind
        resolve_notice("model_download_failed", f"{self.model_name}/{file_name}")

    def _send_state(self, file_name: str, state: ModelStatusTypesEnum) -> None:
        self.requestor.send_data(
            UPDATE_MODEL_STATE,
            {"model": f"{self.model_name}-{file_name}", "state": state},
        )

    def _download_models(self):
        try:
            self._download_files()
        finally:
            self.download_complete.set()
            self.requestor.stop()

    def _download_files(self):
        for file_name in self.file_names:
            path = os.path.join(self.download_path, file_name)
            lock_path = f"{path}.lock"
            lock = FileLock(lock_path, cleanup_stale_on_init=True)

            if not os.path.exists(path):
                try:
                    with lock:
                        if not os.path.exists(path):
                            self.download_func(path)
                except Exception as e:
                    last_download_error[path] = _first_line(e)
                    self._send_state(file_name, ModelStatusTypesEnum.error)
                    raise

                if not os.path.exists(path):
                    self._send_state(file_name, ModelStatusTypesEnum.error)
                    continue

            last_download_error.pop(path, None)
            self._resolve_failure(file_name)
            self._send_state(file_name, ModelStatusTypesEnum.downloaded)

        if self.complete_func:
            self.complete_func()

    @staticmethod
    def download_from_url(url: str, save_path: str, silent: bool = False) -> Path:
        temporary_filename = Path(save_path).with_name(
            os.path.basename(save_path) + ".part"
        )
        temporary_filename.parent.mkdir(parents=True, exist_ok=True)

        if not silent:
            logger.info(f"Downloading model file from: {url}")

        try:
            with requests.get(
                url, stream=True, allow_redirects=True, timeout=DOWNLOAD_TIMEOUT
            ) as r:
                r.raise_for_status()
                with open(temporary_filename, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192):
                        f.write(chunk)

            temporary_filename.rename(save_path)
        except Exception as e:
            logger.error(f"Error downloading model: {str(e)}")
            last_download_error[save_path] = _first_line(e)
            if os.path.exists(temporary_filename):
                os.remove(temporary_filename)
            raise

        if not silent:
            logger.info(f"Downloading complete: {url}")

        return Path(save_path)

    @staticmethod
    def mark_files_state(
        requestor: InterProcessRequestor,
        model_name: str,
        files: list[str],
        state: ModelStatusTypesEnum,
    ) -> None:
        for file_name in files:
            requestor.send_data(
                UPDATE_MODEL_STATE,
                {
                    "model": f"{model_name}-{file_name}",
                    "state": state,
                },
            )

    def wait_for_download(self):
        self.download_complete.wait()
