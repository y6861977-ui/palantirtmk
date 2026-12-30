import argparse
import faulthandler
import multiprocessing as mp
import os
import signal
import sys
import threading

import ruamel.yaml
from pydantic import ValidationError

from frigate.app import FrigateApp
from frigate.config import FrigateConfig
from frigate.log import setup_logging
from frigate.util.builtin import clean_log_secrets
from frigate.util.config import (
    explain_failed_config,
    find_config_file,
    keep_started_config,
    last_good_candidates,
)


def print_validation_errors(e: ValidationError) -> None:
    """Print each invalid setting with its line in the config file."""
    # the line numbers need the original file
    try:
        with open(find_config_file()) as f:
            yaml_config = ruamel.yaml.YAML()
            yaml_config.preserve_quotes = True
            full_config = yaml_config.load(f)
    except Exception:
        full_config = None

    for error in e.errors():
        error_path = error["loc"]

        current = full_config
        line_number = "Unknown"
        last_line_number = "Unknown"

        try:
            for i, part in enumerate(error_path):
                key: int | str = (
                    int(part) if isinstance(part, str) and part.isdigit() else part
                )

                if isinstance(current, ruamel.yaml.comments.CommentedMap):
                    current = current[key]
                elif isinstance(current, list):
                    if isinstance(key, int):
                        current = current[key]

                if hasattr(current, "lc"):
                    last_line_number = current.lc.line

                if i == len(error_path) - 1:
                    if hasattr(current, "lc"):
                        line_number = current.lc.line
                    else:
                        line_number = last_line_number

        except Exception as traverse_error:
            print(f"Could not determine exact line number: {traverse_error}")

        if current != full_config:
            print(f"Line #  : {line_number}")
            print(f"Key     : {' -> '.join(map(str, error_path))}")
            # the input can be a whole camera section, not just one value
            value = clean_log_secrets(str(error.get("input", "-")))
            if {"password", "api_key"} & set(map(str, error_path)):
                value = "*"
            print(f"Value   : {value}")
        message = error.get("msg", error.get("type", "Unknown"))
        print(f"Message : {clean_log_secrets(message)}\n")


def main() -> None:
    # Fork this manager so the forkserver does not start until the first
    # worker process, after the config has applied environment_vars.
    manager = mp.get_context("fork").Manager()
    faulthandler.enable()

    # Setup the logging thread
    setup_logging(manager)

    threading.current_thread().name = "frigate"
    stop_event = mp.Event()

    # send stop event on SIGINT
    signal.signal(signal.SIGINT, lambda sig, frame: stop_event.set())

    # Make sure we exit cleanly on SIGTERM.
    signal.signal(signal.SIGTERM, lambda sig, frame: sys.exit())

    # Parse the cli arguments.
    parser = argparse.ArgumentParser(
        prog="Frigate",
        description="An NVR with realtime local object detection for IP cameras.",
    )
    parser.add_argument("--validate-config", action="store_true")
    args = parser.parse_args()

    config_error: str | None = None

    # Load the configuration.
    try:
        config = FrigateConfig.load(install=True)
    except Exception as e:
        config_error = explain_failed_config(find_config_file(), e)
        stars = "*" * 61
        print(stars)
        print("***    Your config file is not valid!                     ***")
        print("***    Please check the docs at                           ***")
        print("***    https://docs.frigate.video/configuration/          ***")
        print(stars)
        print(f"{find_config_file()}: {config_error}\n")

        if isinstance(e, ValidationError):
            print_validation_errors(e)

        print(stars)

        # force a non-zero exit code for config failures
        if args.validate_config:
            sys.exit(1)

        # start without cameras, so that the page to repair the config is up
        config = FrigateConfig.load_safe(install=True)
        print("Starting Frigate in safe mode: no camera is recorded.")

        if any(map(os.path.isfile, last_good_candidates(find_config_file()))):
            print("A copy of the last config that worked is kept. An admin can")
            print("read it with GET /api/config/last_good and put it back with")
            print("POST /api/config/last_good/restore.")

        print(stars)
    if args.validate_config:
        print("*************************************************************")
        print("*** Your config file is valid.                            ***")
        print("*************************************************************")
        sys.exit(0)

    if config_error is None:
        keep_started_config(find_config_file())

    # Run the main application.
    FrigateApp(config, manager, stop_event, config_error=config_error).start()


if __name__ == "__main__":
    mp.set_forkserver_preload(
        [
            # Standard library and core dependencies
            "sqlite3",
            # Third-party libraries commonly used in Frigate
            "numpy",
            "cv2",
            "peewee",
            "zmq",
            "ruamel.yaml",
            # Frigate core modules
            "frigate.camera.maintainer",
        ]
    )
    mp.set_start_method("forkserver", force=True)
    main()
