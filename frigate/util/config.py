"""configuration utils."""

import asyncio
import contextlib
import glob
import ipaddress
import json
import logging
import os
import re
import shutil
import sys
from datetime import datetime
from functools import cache
from io import StringIO
from typing import Any

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import MarkedYAMLError, YAMLError

from frigate.action_log.guard import REFUSAL, find_action_log_setting
from frigate.const import (
    BASE_DIR,
    CACHE_DIR,
    CONFIG_DIR,
    DEFAULT_FFMPEG_VERSION,
    EXPORT_DIR,
    INCLUDED_FFMPEG_VERSIONS,
    REDACTED_CREDENTIAL_SENTINEL,
)
from frigate.util.builtin import (
    atomic_write_file,
    deep_merge,
    last_good_config_path,
    remove_stale_temp_files,
    save_last_good_config,
)
from frigate.util.services import get_video_properties

logger = logging.getLogger(__name__)

CURRENT_CONFIG_VERSION = "0.19-0"
DEFAULT_CONFIG_FILE = os.path.join(CONFIG_DIR, "config.yml")

# the detector field that used to hold the device, for detectors that named it
# something other than "device"
DETECTOR_DEVICE_FIELDS = {
    "cpu": "num_threads",
    "rknn": "num_cores",
    "degirum": "location",
    "zmq": "endpoint",
}

# detector options that have no equivalent in a device string. The remote
# detectors that use them are being reworked, so they are dropped rather than
# carried over.
DROPPED_DETECTOR_OPTIONS = {
    "degirum": ["zoo", "token"],
    "zmq": ["request_timeout_ms", "linger_ms"],
}


# Trees the unprivileged runtime user can write. A root service must not
# execute a binary from any of them; a compromised uid-1000 process could
# plant one and be root after the next restart.
RUNTIME_USER_WRITABLE_DIRS = (CONFIG_DIR, BASE_DIR, CACHE_DIR, "/dev/shm", "/tmp")


def service_is_granular_root(service: str) -> bool:
    """Report whether FRIGATE_ROOT_SERVICES runs the given service as root.

    The escape hatch is excluded: it never sweeps /config and leaves no
    unprivileged service running, so custom binaries stay as safe as they
    were before the privilege drop.
    """
    if os.geteuid() != 0:
        return False

    if os.environ.get("FRIGATE_RUN_AS_ROOT", "false") == "true":
        return False

    entries = os.environ.get("FRIGATE_ROOT_SERVICES", "").split(",")
    return any("".join(entry.split()) == service for entry in entries)


def is_runtime_user_writable(path: str) -> bool:
    """Report whether a path resolves inside a runtime-user-writable tree."""
    resolved = os.path.realpath(path)
    return any(
        resolved == root or resolved.startswith(f"{root}{os.sep}")
        for root in RUNTIME_USER_WRITABLE_DIRS
    )


FFMPEG_REFUSAL = "must be a version of FFmpeg that comes with the program"
_BUNDLED_FFMPEG_DIR = "/usr/lib/ffmpeg"
# came with earlier images, so a config file can still name them
_REMOVED_FFMPEG_VERSIONS = ("5.0", "7.0")


def bundled_ffmpeg_version(path: str) -> str | None:
    """Return which bundled FFmpeg an ffmpeg.path means, None if it is another one.

    FFmpeg runs as the same user as Frigate, so a program of somebody else
    could change the action log. A link is followed, and the caller gets the
    version instead of the link, which could lead elsewhere a moment later.
    """
    if path == "default":
        return DEFAULT_FFMPEG_VERSION
    versions = [version for version in INCLUDED_FFMPEG_VERSIONS if version]
    if path in versions:
        return path
    if path.startswith("/"):
        real = os.path.realpath(path)
        for version in versions:
            if real == os.path.realpath(f"{_BUNDLED_FFMPEG_DIR}/{version}"):
                return version
    return None


def ffmpeg_refusal(path: str) -> str:
    """Say why an ffmpeg.path is not followed, and what to enter instead."""
    version = path.removeprefix(f"{_BUNDLED_FFMPEG_DIR}/").rstrip("/")
    if version in _REMOVED_FFMPEG_VERSIONS:
        return (
            f"{FFMPEG_REFUSAL}: FFmpeg {version} was removed, the program uses "
            f'{DEFAULT_FFMPEG_VERSION} instead. Set ffmpeg.path to "default"'
        )
    return FFMPEG_REFUSAL


@cache
def _warn_ignored_ffmpeg_path(path: str) -> None:
    """Warn once per path; resolution runs per camera and per binary."""
    logger.warning(
        "Ignoring ffmpeg.path %s, it %s; using the default version",
        path,
        ffmpeg_refusal(path),
    )


def resolve_ffmpeg_path(path: str, binary: str = "ffmpeg") -> str:
    """Resolve an ffmpeg.path to a binary that comes with the program.

    Anything else, also a version that is no longer included, gives the default
    version, so existing configs keep recording.
    """
    version = bundled_ffmpeg_version(path)
    if version is None:
        _warn_ignored_ffmpeg_path(path)
        version = DEFAULT_FFMPEG_VERSION

    return f"{_BUNDLED_FFMPEG_DIR}/{version}/bin/{binary}"


def redact_credential(obj: dict[str, Any], key: str) -> None:
    """Replace obj[key] with the redaction sentinel if a value is saved, else drop.

    Used when shaping the /config response so saved credentials never leave
    the server. The frontend recognizes REDACTED_CREDENTIAL_SENTINEL, renders
    the field as empty with a "saved — leave blank to keep" placeholder, and
    /config/set strips it from any incoming payload so the YAML value is
    preserved when the user doesn't touch the field.
    """
    if obj.get(key):
        obj[key] = REDACTED_CREDENTIAL_SENTINEL
    else:
        obj.pop(key, None)


LISTEN_HOSTNAME = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)


def parse_listen_address(value: int | str) -> tuple[int | str, int]:
    """Validate a networking.listen value and rebuild it from its parsed parts.

    Accepts a port, "host:port", "*:port", or "[IPv6]:port", where host is an
    IPv4 address or an RFC 1123 hostname. nginx receives the rebuilt value
    verbatim, so anything else raises ValueError.

    Returns:
        The normalized value (an int for a bare port) and the port
    """
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError(f"invalid listen value: {value!r}")

    host, sep, port_text = str(value).strip().rpartition(":")

    if not re.fullmatch(r"[0-9]{1,5}", port_text) or not (1 <= int(port_text) <= 65535):
        raise ValueError(f"invalid listen port: {value!r}")

    port = int(port_text)

    if not sep:
        return port, port

    if host.startswith("[") and host.endswith("]"):
        address = ipaddress.IPv6Address(host[1:-1])

        if address.scope_id:
            raise ValueError(f"listen address must not have a scope ID: {value!r}")

        return f"[{address}]:{port}", port

    if host != "*" and not LISTEN_HOSTNAME.fullmatch(host):
        raise ValueError(f"invalid listen address: {value!r}")

    return f"{host}:{port}", port


def ipv6_listen_address(value: int | str, port: int) -> str | None:
    """Return the IPv6 wildcard address to add for a parsed listen value.

    Only an IPv4 wildcard gains the extra IPv6 listener. A specific address
    binds only that address, and nginx would let a [::] listener override it.
    """
    if isinstance(value, int) or value.startswith(("*:", "0.0.0.0:")):
        return f"[::]:{port}"

    return None


def find_config_file() -> str:
    """Return the path of the config file to use.

    Both .yml and .yaml are supported, so fall back to the other extension when
    the configured path does not exist. If neither exists the configured path is
    returned so a new config is created with the default .yml extension.
    """
    config_path = os.environ.get("CONFIG_FILE", DEFAULT_CONFIG_FILE)

    if not os.path.isfile(config_path):
        base, ext = os.path.splitext(config_path)
        alternate = f"{base}.yaml" if ext == ".yml" else f"{base}.yml"

        if os.path.isfile(alternate):
            return alternate

    return config_path


# sections every reader below expects to be a mapping
_MAPPING_SECTIONS = (
    "birdseye",
    "cameras",
    "environment_vars",
    "ffmpeg",
    "go2rtc",
    "live",
    "networking",
    "tls",
)


def describe_config_error(error: Exception) -> str:
    """Say why a config does not load, without quoting any of it.

    The text of a YAML error repeats the faulty line and that of a validation
    error the faulty value. Either can be a password, and this goes to the log.
    """
    if isinstance(error, ValidationError):
        errors = error.errors()
        where = " -> ".join(map(str, errors[0]["loc"])) or "whole file"
        return f"{len(errors)} invalid setting(s), the first one at {where}"

    if isinstance(error, MarkedYAMLError):
        mark = error.problem_mark or error.context_mark
        return "not valid YAML" + (f" near line {mark.line + 1}" if mark else "")

    if isinstance(error, (YAMLError, UnicodeDecodeError)):
        return "damaged, it contains bytes that are not text"

    if isinstance(error, json.JSONDecodeError):
        return f"not valid JSON near line {error.lineno}"

    if isinstance(error, ConfigUnreadableError):
        return str(error)

    if isinstance(error, OSError):
        return error.strerror or type(error).__name__

    return f"a section has an unexpected form ({type(error).__name__})"


class ConfigUnreadableError(Exception):
    """A config file holds no settings. The text is safe to log."""


def load_config_mapping(path: str) -> dict[str, Any]:
    """Load a config file as a mapping, without validating the settings.

    Raises:
        OSError: The file cannot be read
        ConfigUnreadableError: It is empty, damaged or no mapping
    """
    try:
        with open(path, encoding="utf-8") as f:
            config = json.load(f) if path.endswith(".json") else YAML().load(f)
    except (YAMLError, ValueError) as e:
        raise ConfigUnreadableError(describe_config_error(e)) from None

    if config is None:
        raise ConfigUnreadableError("the file is empty")

    if not isinstance(config, dict):
        raise ConfigUnreadableError("the file holds no settings")

    return config


def explain_failed_config(path: str, error: Exception) -> str:
    """Why Frigate could not start with this file, safe to log."""
    try:
        load_config_mapping(path)
    except (OSError, ConfigUnreadableError) as e:
        # what is wrong with the file says more than what failed because of it
        return describe_config_error(e)

    return describe_config_error(error)


def last_good_candidates(config_file: str) -> list[str]:
    """Paths of the kept copies, newest first."""
    last_good = last_good_config_path(config_file)
    return [last_good, f"{last_good}.previous"]


def load_startup_config() -> dict[str, Any]:
    """The settings for the services that start before Frigate validates them.

    nginx and go2rtc have to come up with any config, or there is no page to
    repair it on. A file that cannot be read is replaced by the last good copy,
    so the listen addresses and certificates stay what they were. Never raises.
    """
    config_file = find_config_file()

    if not os.path.isfile(config_file):
        return {}

    for path in (config_file, *last_good_candidates(config_file)):
        try:
            config = load_config_mapping(path)
        except FileNotFoundError:
            continue
        except (OSError, ConfigUnreadableError) as e:
            print(f"[WARN] {path}: {describe_config_error(e)}", file=sys.stderr)
            continue

        return {
            key: value
            for key, value in config.items()
            if key not in _MAPPING_SECTIONS or isinstance(value, dict)
        }

    return {}


def keep_started_config(config_file: str) -> None:
    """Keep the config Frigate just started with as the last good copy.

    A cut file can still be valid and only have lost its last cameras. So when
    the file changed outside Frigate, the copy it replaces is kept as well.
    Never raises.
    """
    remove_stale_temp_files(config_file)
    last_good, previous = last_good_candidates(config_file)

    try:
        with open(config_file, "rb") as f:
            started = f.read()

        if os.path.isfile(last_good):
            with open(last_good, "rb") as f:
                kept = f.read()

            if kept != started:
                atomic_write_file(previous, kept.decode("utf-8"), mode=0o600)
    except (OSError, UnicodeDecodeError) as e:
        logger.error("Unable to keep the previous last good config: %s", e)

    save_last_good_config(config_file)


def save_last_good_if_valid(config_file: str) -> None:
    """Update the last good copy after a change that nothing validated."""
    from frigate.config import FrigateConfig

    try:
        with open(config_file, encoding="utf-8") as f:
            content = f.read()
        FrigateConfig.parse(content, saved=content)
    except Exception as e:
        logger.warning("Last good config not updated: %s", describe_config_error(e))
        return

    save_last_good_config(config_file)


def keep_replaced_config(config_file: str) -> str | None:
    """Copy a config that is about to be replaced as a whole.

    Returns the path of the copy, or None when there is nothing in the file to
    keep. Raises OSError when it cannot be copied, so that the caller does not
    replace it.
    """
    try:
        with open(config_file, "rb") as f:
            content = f.read()
    except FileNotFoundError:
        return None

    if not content.strip():
        return None

    prefix = f"{os.path.realpath(config_file)}.replaced-"

    # a start that fails again and again must not fill the folder
    for kept in glob.glob(f"{glob.escape(prefix)}*"):
        with contextlib.suppress(OSError), open(kept, "rb") as f:
            if f.read() == content:
                return kept

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = f"{prefix}{stamp}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(path)
        raise

    logger.warning("The replaced config is kept as %s", path)
    return path


def _write_config(config_file: str, yaml: YAML, config: dict[str, Any]) -> None:
    buffer = StringIO()
    yaml.dump(config, buffer)
    atomic_write_file(config_file, buffer.getvalue())


def migrate_frigate_config(config_file: str):
    """handle migrating the frigate config."""
    logger.info("Checking if frigate config needs migration...")

    if not os.access(config_file, mode=os.W_OK):
        logger.error("Config file is read-only, unable to migrate config file.")
        return

    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    with open(config_file) as f:
        config: dict[str, dict[str, Any]] = yaml.load(f)

    if config is None:
        logger.error(f"Failed to load config at {config_file}")
        return

    previous_version = str(config.get("version", "0.13"))

    # 0.19 is unreleased, so a config may already be stamped with the current
    # version and still use the pre-models detectors and model keys
    needs_models = "detectors" in config or "model" in config

    # likewise, it may already be on the models list and still name the hailo
    # detector by its old key
    needs_detector_rename = any(
        isinstance(device, str) and device.partition(":")[0] == "hailo8l"
        for model in (config.get("models") or [])
        if isinstance(model, dict)
        for device in (model.get("devices") or [])
    )

    if (
        previous_version == CURRENT_CONFIG_VERSION
        and not needs_models
        and not needs_detector_rename
    ):
        logger.info("frigate config does not need migration...")
        return

    logger.info("copying config as backup...")
    shutil.copy(config_file, os.path.join(CONFIG_DIR, "backup_config.yaml"))
    new_config = config

    if previous_version < "0.14":
        logger.info(f"Migrating frigate config from {previous_version} to 0.14...")
        new_config = migrate_014(new_config)
        previous_version = "0.14"

        logger.info("Migrating export file names...")
        if os.path.isdir(EXPORT_DIR):
            for file in os.listdir(EXPORT_DIR):
                if "@" not in file:
                    continue

                new_name = file.replace("@", "_")
                os.rename(
                    os.path.join(EXPORT_DIR, file), os.path.join(EXPORT_DIR, new_name)
                )

    if previous_version < "0.15-0":
        logger.info(f"Migrating frigate config from {previous_version} to 0.15-0...")
        new_config = migrate_015_0(new_config)
        previous_version = "0.15-0"

    if previous_version < "0.15-1":
        logger.info(f"Migrating frigate config from {previous_version} to 0.15-1...")
        new_config = migrate_015_1(new_config)
        previous_version = "0.15-1"

    if previous_version < "0.16-0":
        logger.info(f"Migrating frigate config from {previous_version} to 0.16-0...")
        new_config = migrate_016_0(new_config)
        previous_version = "0.16-0"

    if previous_version < "0.17-0":
        logger.info(f"Migrating frigate config from {previous_version} to 0.17-0...")
        new_config = migrate_017_0(new_config)
        previous_version = "0.17-0"

    if previous_version < "0.18-0":
        logger.info(f"Migrating frigate config from {previous_version} to 0.18-0...")
        new_config = migrate_018_0(new_config)
        previous_version = "0.18-0"

    if previous_version < "0.19-0":
        logger.info(f"Migrating frigate config from {previous_version} to 0.19-0...")
        new_config = migrate_019_0(new_config)
        previous_version = "0.19-0"

    if needs_models:
        logger.info("Migrating frigate detectors and model to models...")
        new_config = migrate_models(new_config)

    if needs_detector_rename:
        logger.info("Migrating renamed frigate detectors...")
        new_config = rename_hailo_detector(new_config)

    # written once: a step that fails must leave the file as it was, or the next
    # start would replace the backup with a half migrated config
    _write_config(config_file, yaml, new_config)
    logger.info("Finished frigate config migration...")


def migrate_014(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating frigate config to 0.14"""
    # migrate record.events.required_zones to review.alerts.required_zones
    new_config = config.copy()
    global_required_zones = (
        config.get("record", {}).get("events", {}).get("required_zones", [])
    )

    if global_required_zones:
        # migrate to new review config
        if not new_config.get("review"):
            new_config["review"] = {}

        if not new_config["review"].get("alerts"):
            new_config["review"]["alerts"] = {}

        if not new_config["review"]["alerts"].get("required_zones"):
            new_config["review"]["alerts"]["required_zones"] = global_required_zones

        # remove record required zones config
        del new_config["record"]["events"]["required_zones"]

        # remove record altogether if there is not other config
        if not new_config["record"]["events"]:
            del new_config["record"]["events"]

        if not new_config["record"]:
            del new_config["record"]

    # Remove UI fields
    if new_config.get("ui"):
        if new_config["ui"].get("use_experimental"):
            del new_config["ui"]["use_experimental"]

        if new_config["ui"].get("live_mode"):
            del new_config["ui"]["live_mode"]

        if not new_config["ui"]:
            del new_config["ui"]

    # remove rtmp
    if new_config.get("ffmpeg", {}).get("output_args", {}).get("rtmp"):
        del new_config["ffmpeg"]["output_args"]["rtmp"]

    if new_config.get("rtmp"):
        del new_config["rtmp"]

    for name, camera in config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()
        required_zones = (
            camera_config.get("record", {}).get("events", {}).get("required_zones", [])
        )

        if required_zones:
            # migrate to new review config
            if not camera_config.get("review"):
                camera_config["review"] = {}

            if not camera_config["review"].get("alerts"):
                camera_config["review"]["alerts"] = {}

            if not camera_config["review"]["alerts"].get("required_zones"):
                camera_config["review"]["alerts"]["required_zones"] = required_zones

            # remove record required zones config
            del camera_config["record"]["events"]["required_zones"]

            # remove record altogether if there is not other config
            if not camera_config["record"]["events"]:
                del camera_config["record"]["events"]

            if not camera_config["record"]:
                del camera_config["record"]

        # remove rtmp
        if camera_config.get("ffmpeg", {}).get("output_args", {}).get("rtmp"):
            del camera_config["ffmpeg"]["output_args"]["rtmp"]

        if camera_config.get("rtmp"):
            del camera_config["rtmp"]

        new_config["cameras"][name] = camera_config

    new_config["version"] = "0.14"
    return new_config


def migrate_015_0(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating frigate config to 0.15-0"""
    new_config = config.copy()

    # migrate record.events to record.alerts and record.detections
    global_record_events = config.get("record", {}).get("events")
    if global_record_events:
        alerts_retention = {"retain": {}}
        detections_retention = {"retain": {}}

        if global_record_events.get("pre_capture"):
            alerts_retention["pre_capture"] = global_record_events["pre_capture"]

        if global_record_events.get("post_capture"):
            alerts_retention["post_capture"] = global_record_events["post_capture"]

        if global_record_events.get("retain", {}).get("default"):
            alerts_retention["retain"]["days"] = global_record_events["retain"][
                "default"
            ]

        # decide logical detections retention based on current detections config
        if not config.get("review", {}).get("alerts", {}).get(
            "required_zones"
        ) or config.get("review", {}).get("detections"):
            if global_record_events.get("pre_capture"):
                detections_retention["pre_capture"] = global_record_events[
                    "pre_capture"
                ]

            if global_record_events.get("post_capture"):
                detections_retention["post_capture"] = global_record_events[
                    "post_capture"
                ]

            if global_record_events.get("retain", {}).get("default"):
                detections_retention["retain"]["days"] = global_record_events["retain"][
                    "default"
                ]
        else:
            continuous_days = config.get("record", {}).get("retain", {}).get("days")
            detections_retention["retain"]["days"] = (
                continuous_days if continuous_days else 1
            )

        new_config["record"]["alerts"] = alerts_retention
        new_config["record"]["detections"] = detections_retention

        del new_config["record"]["events"]

    for name, camera in config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()

        record_events: dict[str, Any] = camera_config.get("record", {}).get("events")

        if record_events:
            alerts_retention = {"retain": {}}
            detections_retention = {"retain": {}}

            if record_events.get("pre_capture"):
                alerts_retention["pre_capture"] = record_events["pre_capture"]

            if record_events.get("post_capture"):
                alerts_retention["post_capture"] = record_events["post_capture"]

            if record_events.get("retain", {}).get("default"):
                alerts_retention["retain"]["days"] = record_events["retain"]["default"]

            # decide logical detections retention based on current detections config
            if not camera_config.get("review", {}).get("alerts", {}).get(
                "required_zones"
            ) or camera_config.get("review", {}).get("detections"):
                if record_events.get("pre_capture"):
                    detections_retention["pre_capture"] = record_events["pre_capture"]

                if record_events.get("post_capture"):
                    detections_retention["post_capture"] = record_events["post_capture"]

                if record_events.get("retain", {}).get("default"):
                    detections_retention["retain"]["days"] = record_events["retain"][
                        "default"
                    ]
            else:
                continuous_days = (
                    camera_config.get("record", {}).get("retain", {}).get("days")
                )
                detections_retention["retain"]["days"] = (
                    continuous_days if continuous_days else 1
                )

            camera_config["record"]["alerts"] = alerts_retention
            camera_config["record"]["detections"] = detections_retention
            del camera_config["record"]["events"]

        new_config["cameras"][name] = camera_config

    new_config["version"] = "0.15-0"
    return new_config


def migrate_015_1(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating frigate config to 0.15-1"""
    new_config = config.copy()

    for detector, detector_config in config.get("detectors", {}).items():
        path = detector_config.get("model", {}).get("path")

        if path:
            new_config["detectors"][detector]["model_path"] = path
            del new_config["detectors"][detector]["model"]

    new_config["version"] = "0.15-1"
    return new_config


def migrate_016_0(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating frigate config to 0.16-0"""
    new_config = config.copy()

    # migrate config that does not have detect -> enabled explicitly set to have it enabled
    if new_config.get("detect", {}).get("enabled") is None:
        detect_config = new_config.get("detect", {})
        detect_config["enabled"] = True
        new_config["detect"] = detect_config

    for name, camera in config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()

        live_config = camera_config.get("live", {})
        if "stream_name" in live_config:
            # Migrate from live -> stream_name to live -> streams -> dict
            stream_name = live_config["stream_name"]
            live_config["streams"] = {stream_name: stream_name}

            del live_config["stream_name"]

            camera_config["live"] = live_config

        # add another value to movement_weights for autotracking cams
        onvif_config = camera_config.get("onvif", {})
        if "autotracking" in onvif_config:
            movement_weights = (
                camera_config.get("onvif", {})
                .get("autotracking")
                .get("movement_weights", {})
            )

            if movement_weights and len(movement_weights.split(",")) == 5:
                onvif_config["autotracking"]["movement_weights"] = (
                    movement_weights + ", 0"
                )
            camera_config["onvif"] = onvif_config

        new_config["cameras"][name] = camera_config

    new_config["version"] = "0.16-0"
    return new_config


def migrate_017_0(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating frigate config to 0.17-0"""
    new_config = config.copy()

    # migrate global to new recording configuration
    global_record_retain = config.get("record", {}).get("retain")

    if global_record_retain:
        continuous = {"days": 0}
        motion = {"days": 0}
        days = global_record_retain.get("days")
        mode = global_record_retain.get("mode", "all")

        if days:
            if mode == "all":
                continuous["days"] = days

                # if a user was keeping all for number of days
                # we need to keep motion and all for that number of days
                motion["days"] = days
            else:
                motion["days"] = days

            new_config["record"]["continuous"] = continuous
            new_config["record"]["motion"] = motion

        del new_config["record"]["retain"]

    # migrate global genai to new objects config
    global_genai = config.get("genai", {})

    if global_genai:
        new_genai_config = {}
        new_object_config = new_config.get("objects", {})
        new_object_config["genai"] = {}

        for key in global_genai.keys():
            if key in ["model", "provider", "base_url", "api_key"]:
                new_genai_config[key] = global_genai[key]
            else:
                new_object_config["genai"][key] = global_genai[key]

        new_config["genai"] = new_genai_config
        new_config["objects"] = new_object_config

    for name, camera in config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()
        camera_record_retain = camera_config.get("record", {}).get("retain")

        if camera_record_retain:
            continuous = {"days": 0}
            motion = {"days": 0}
            days = camera_record_retain.get("days")
            mode = camera_record_retain.get("mode", "all")

            if days:
                if mode == "all":
                    continuous["days"] = days
                else:
                    motion["days"] = days

                camera_config["record"]["continuous"] = continuous
                camera_config["record"]["motion"] = motion

            del camera_config["record"]["retain"]

        camera_genai = camera_config.get("genai", {})

        if camera_genai:
            camera_object_config = camera_config.get("objects", {})
            camera_object_config["genai"] = camera_genai
            camera_config["objects"] = camera_object_config
            del camera_config["genai"]

        new_config["cameras"][name] = camera_config

    new_config["version"] = "0.17-0"
    return new_config


def _convert_legacy_mask_to_dict(
    mask: str | list | None, mask_type: str = "motion_mask", label: str = ""
) -> dict[str, dict[str, Any]]:
    """Convert legacy mask format (str or list[str]) to new dict format.

    Args:
        mask: Legacy mask format (string or list of strings)
        mask_type: Type of mask for naming ("motion_mask" or "object_mask")
        label: Optional label for object masks (e.g., "person")

    Returns:
        Dictionary with mask_id as key and mask config as value
    """
    if not mask:
        return {}

    result = {}

    if isinstance(mask, str):
        if mask:
            mask_id = f"{mask_type}_1"
            friendly_name = (
                f"Object Mask 1 ({label})"
                if label
                else f"{mask_type.replace('_', ' ').title()} 1"
            )
            result[mask_id] = {
                "friendly_name": friendly_name,
                "enabled": True,
                "coordinates": mask,
            }
    elif isinstance(mask, list):
        for i, coords in enumerate(mask):
            if coords:
                mask_id = f"{mask_type}_{i + 1}"
                friendly_name = (
                    f"Object Mask {i + 1} ({label})"
                    if label
                    else f"{mask_type.replace('_', ' ').title()} {i + 1}"
                )
                result[mask_id] = {
                    "friendly_name": friendly_name,
                    "enabled": True,
                    "coordinates": coords,
                }

    return result


# the 0.18 scalar Birdseye modes, mapped to their activity mode names
_LEGACY_BIRDSEYE_MODES = {
    "continuous": "continuous",
    "motion": "motion",
    "objects": "all_objects",
}


def _migrate_birdseye_mode(birdseye: dict[str, Any] | None) -> None:
    """Convert a scalar Birdseye mode to an activity mode list."""
    if not birdseye or not isinstance(birdseye.get("mode"), str):
        return

    legacy_mode = birdseye["mode"]

    if legacy_mode not in _LEGACY_BIRDSEYE_MODES:
        return

    del birdseye["mode"]
    birdseye["modes"] = [_LEGACY_BIRDSEYE_MODES[legacy_mode]]


def migrate_018_0(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating frigate config to 0.18-0"""
    new_config = config.copy()

    # Migrate GenAI to new format
    genai = new_config.get("genai")

    if genai and genai.get("provider"):
        genai["roles"] = ["descriptions", "chat"]
        new_config["genai"] = {"default": genai}

    # Remove deprecated sync_recordings from global record config
    if new_config.get("record", {}).get("sync_recordings") is not None:
        del new_config["record"]["sync_recordings"]

    # Remove deprecated timelapse_args from global record export config
    if new_config.get("record", {}).get("export", {}).get("timelapse_args") is not None:
        del new_config["record"]["export"]["timelapse_args"]
        # Remove export section if empty
        if not new_config.get("record", {}).get("export"):
            del new_config["record"]["export"]
        # Remove record section if empty
        if not new_config.get("record"):
            del new_config["record"]

    # Migrate global motion masks
    global_motion = new_config.get("motion", {})
    if global_motion and "mask" in global_motion:
        mask = global_motion.get("mask")
        if mask is not None and not isinstance(mask, dict):
            new_config["motion"]["mask"] = _convert_legacy_mask_to_dict(
                mask, "motion_mask"
            )

    # Migrate global object masks
    global_objects = new_config.get("objects", {})
    if global_objects and "mask" in global_objects:
        mask = global_objects.get("mask")
        if mask is not None and not isinstance(mask, dict):
            new_config["objects"]["mask"] = _convert_legacy_mask_to_dict(
                mask, "object_mask"
            )

    # Migrate global object filters masks
    if global_objects and "filters" in global_objects:
        for obj_name, filter_config in global_objects.get("filters", {}).items():
            if isinstance(filter_config, dict) and "mask" in filter_config:
                mask = filter_config.get("mask")
                if mask is not None and not isinstance(mask, dict):
                    new_config["objects"]["filters"][obj_name]["mask"] = (
                        _convert_legacy_mask_to_dict(mask, "object_mask", obj_name)
                    )

    # Remove deprecated sync_recordings and migrate masks for camera-specific configs
    for name, camera in config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()

        if camera_config.get("record", {}).get("sync_recordings") is not None:
            del camera_config["record"]["sync_recordings"]

        if (
            camera_config.get("record", {}).get("export", {}).get("timelapse_args")
            is not None
        ):
            del camera_config["record"]["export"]["timelapse_args"]
            # Remove export section if empty
            if not camera_config.get("record", {}).get("export"):
                del camera_config["record"]["export"]
            # Remove record section if empty
            if not camera_config.get("record"):
                del camera_config["record"]

        # Migrate camera motion masks
        camera_motion = camera_config.get("motion", {})
        if camera_motion and "mask" in camera_motion:
            mask = camera_motion.get("mask")
            if mask is not None and not isinstance(mask, dict):
                camera_config["motion"]["mask"] = _convert_legacy_mask_to_dict(
                    mask, "motion_mask"
                )

        # Migrate camera global object masks
        camera_objects = camera_config.get("objects", {})
        if camera_objects and "mask" in camera_objects:
            mask = camera_objects.get("mask")
            if mask is not None and not isinstance(mask, dict):
                camera_config["objects"]["mask"] = _convert_legacy_mask_to_dict(
                    mask, "object_mask"
                )

        # Migrate camera object filter masks
        if camera_objects and "filters" in camera_objects:
            for obj_name, filter_config in camera_objects.get("filters", {}).items():
                if isinstance(filter_config, dict) and "mask" in filter_config:
                    mask = filter_config.get("mask")
                    if mask is not None and not isinstance(mask, dict):
                        camera_config["objects"]["filters"][obj_name]["mask"] = (
                            _convert_legacy_mask_to_dict(mask, "object_mask", obj_name)
                        )

        new_config["cameras"][name] = camera_config

    # Remove deprecated clean_copy from global snapshots config
    if new_config.get("snapshots", {}).get("clean_copy") is not None:
        del new_config["snapshots"]["clean_copy"]
        if not new_config["snapshots"]:
            del new_config["snapshots"]

    # Remove deprecated clean_copy from camera snapshots configs
    for name, camera in new_config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()

        if camera_config.get("snapshots", {}).get("clean_copy") is not None:
            del camera_config["snapshots"]["clean_copy"]
            if not camera_config["snapshots"]:
                del camera_config["snapshots"]

        new_config["cameras"][name] = camera_config

    # Remove deprecated date_style and time_style from global ui config
    global_ui = new_config.get("ui", {})
    if global_ui.get("date_style") is not None:
        del new_config["ui"]["date_style"]
    if global_ui.get("time_style") is not None:
        del new_config["ui"]["time_style"]
    # Remove ui section if empty
    if "ui" in new_config and not new_config["ui"]:
        del new_config["ui"]

    new_config["version"] = "0.18-0"
    return new_config


def rename_hailo_detector(
    config: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Rename the hailo8l detector, which drives every Hailo device.

    Args:
        config: The loaded config

    Returns:
        The config with every models entry naming the detector 'hailo'
    """
    new_config = config.copy()

    for model in new_config.get("models") or []:
        if not isinstance(model, dict):
            continue

        devices = model.get("devices")

        if not isinstance(devices, list):
            continue

        # assigned per index so ruamel keeps the comments on the list
        for index, device in enumerate(devices):
            if not isinstance(device, str):
                continue

            detector, separator, rest = device.partition(":")

            if detector == "hailo8l":
                devices[index] = f"hailo{separator}{rest}"

    return new_config


def _camera_enables_transcription(camera: dict[str, Any]) -> bool:
    """Whether a camera or one of its profiles turns audio transcription on."""
    sections = [camera.get("audio_transcription")]
    profiles = camera.get("profiles")

    if isinstance(profiles, dict):
        for profile in profiles.values():
            if isinstance(profile, dict):
                sections.append(profile.get("audio_transcription"))

    return any(
        isinstance(section, dict) and section.get("enabled") for section in sections
    )


def _migrate_transcription_language(config: dict[str, Any]) -> None:
    """Pin English for configs written before the language default became auto.

    audio_transcription.language used to default to "en", so a config that
    turned transcription on without naming a language was transcribing English.
    The default is now "auto" (let the model detect), which is better for new
    users but would silently change behavior for existing ones, so write the old
    value explicitly for anyone actually using the feature.
    """
    transcription = config.get("audio_transcription")

    if isinstance(transcription, dict) and "language" in transcription:
        # named a language already, so nothing was relying on the default
        return

    enabled = isinstance(transcription, dict) and bool(transcription.get("enabled"))

    if not enabled:
        enabled = any(
            _camera_enables_transcription(camera)
            for camera in config.get("cameras", {}).values()
            if isinstance(camera, dict)
        )

    if not enabled:
        return

    if not isinstance(transcription, dict):
        # a camera enabled it without a global section, which still picked up
        # the global default
        transcription = {}
        config["audio_transcription"] = transcription

    transcription["language"] = "en"


def migrate_019_0(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Handle migrating Frigate config to 0.19-0."""
    new_config = rename_hailo_detector(config)

    _migrate_birdseye_mode(new_config.get("birdseye"))

    for name, camera in new_config.get("cameras", {}).items():
        camera_config: dict[str, dict[str, Any]] = camera.copy()
        _migrate_birdseye_mode(camera_config.get("birdseye"))

        for profile in camera_config.get("profiles", {}).values():
            if isinstance(profile, dict):
                _migrate_birdseye_mode(profile.get("birdseye"))

        new_config["cameras"][name] = camera_config

    _migrate_transcription_language(new_config)

    new_config["version"] = "0.19-0"
    return new_config


def migrate_models(config: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Merge the detectors and model keys into a single models list.

    Every config before this change ran one model across all of its detectors,
    so this always produces exactly one model.

    Args:
        config: The loaded config

    Returns:
        The config with a models list in place of detectors and model
    """
    # imported lazily so loading the detector plugins is not a cost of importing
    # this module
    from frigate.detectors.detector_types import config_types

    new_config = config.copy()
    detectors: dict[str, Any] = new_config.pop("detectors", None) or {}
    model: dict[str, Any] = new_config.pop("model", None) or {}

    devices: list[str] = []
    model_path: str | None = None

    for name, detector in detectors.items():
        detector = detector or {}
        detector_type = detector.get("type", "cpu")
        device = detector.get(DETECTOR_DEVICE_FIELDS.get(detector_type, "device"))

        # hailo8l named one device, but the detector drives every Hailo device
        if detector_type == "hailo8l":
            detector_type = "hailo"

        device_string = detector_type if device is None else f"{detector_type}:{device}"

        # repeating a device now means running an extra inference process on it,
        # which is what several detectors on one device used to mean. Only
        # collapse repeats of hardware that can serve a single process.
        config_class = config_types.get(detector_type)
        shareable = config_class.shareable if config_class else True

        if shareable or device_string not in devices:
            devices.append(device_string)

        dropped = [
            option
            for option in DROPPED_DETECTOR_OPTIONS.get(detector_type, [])
            if option in detector
        ]

        if dropped:
            logger.error(
                "Detector '%s' had the %s options set, which are no longer supported and have been removed",
                name,
                ", ".join(dropped),
            )

        detector_model_path = detector.get("model_path")

        if detector_model_path:
            if model_path is None:
                model_path = detector_model_path
            elif model_path != detector_model_path:
                logger.warning(
                    "Detector '%s' set a different model_path than an earlier detector, using '%s' for the migrated model",
                    name,
                    model_path,
                )

    detector_types = {device.partition(":")[0] for device in devices}

    if len(detector_types) > 1:
        logger.error(
            "Detectors of more than one type (%s) were configured. A model now runs on one detector type, so the migrated config will need to be corrected by hand",
            ", ".join(sorted(detector_types)),
        )

    entry: dict[str, Any] = {"scene": "default", **model}

    if model_path:
        entry["path"] = model_path

    # a config with no detectors ran a single cpu detector
    entry["devices"] = devices or ["cpu"]

    new_config["models"] = [entry]
    return new_config


def get_relative_coordinates(
    mask: str | list | None,
    frame_shape: tuple[int, int],
    camera_name: str = "",
) -> str | list:
    # masks and zones are saved as relative coordinates
    # we know if any points are > 1 then it is using the
    # old native resolution coordinates
    where = f" for camera {camera_name}" if camera_name else ""
    if mask:
        if isinstance(mask, list) and any(float(x) > 1.0 for x in mask[0].split(",")):
            relative_masks = []
            for m in mask:
                points = m.split(",")

                if any(float(x) > 1.0 for x in points):
                    rel_points = []
                    for i in range(0, len(points), 2):
                        x = int(points[i])
                        y = int(points[i + 1])

                        if x > frame_shape[1] or y > frame_shape[0]:
                            logger.error(
                                f"Not applying mask due to invalid coordinates{where}. {x},{y} is outside of the detection resolution {frame_shape[1]}x{frame_shape[0]}. Use the editor in the UI to correct the mask."
                            )
                            continue

                        rel_points.append(
                            f"{round(x / frame_shape[1], 3)},{round(y / frame_shape[0], 3)}"
                        )

                    relative_masks.append(",".join(rel_points))
                else:
                    relative_masks.append(m)

            mask = relative_masks
        elif isinstance(mask, str) and any(float(x) > 1.0 for x in mask.split(",")):
            points = mask.split(",")
            rel_points = []

            for i in range(0, len(points), 2):
                x = int(points[i])
                y = int(points[i + 1])

                if x > frame_shape[1] or y > frame_shape[0]:
                    logger.error(
                        f"Not applying mask due to invalid coordinates{where}. {x},{y} is outside of the detection resolution {frame_shape[1]}x{frame_shape[0]}. Use the editor in the UI to correct the mask."
                    )
                    return []

                rel_points.append(
                    f"{round(x / frame_shape[1], 3)},{round(y / frame_shape[0], 3)}"
                )

            mask = ",".join(rel_points)

        return mask

    return mask


def convert_area_to_pixels(
    area_value: int | float, frame_shape: tuple[int, int]
) -> int:
    """
    Convert area specification to pixels.

    Args:
        area_value: Area value (pixels or percentage)
        frame_shape: Tuple of (height, width) for the frame

    Returns:
        Area in pixels
    """
    # If already an integer, assume it's in pixels
    if isinstance(area_value, int):
        return area_value

    # Check if it's a percentage
    if isinstance(area_value, float):
        if 0.000001 <= area_value <= 0.99:
            frame_area = frame_shape[0] * frame_shape[1]
            return max(1, int(frame_area * area_value))
        else:
            raise ValueError(
                f"Percentage must be between 0.000001 and 0.99, got {area_value}"
            )

    raise TypeError(f"Unexpected type for area: {type(area_value)}")


class StreamInfoRetriever:
    def __init__(self) -> None:
        self.stream_cache: dict[str, tuple[int, int]] = {}

    def get_stream_info(self, ffmpeg, path: str) -> str:
        if path in self.stream_cache:
            return self.stream_cache[path]

        info = asyncio.run(get_video_properties(ffmpeg, path))
        self.stream_cache[path] = info
        return info


def apply_section_update(camera_config, section: str, update: dict) -> str | None:
    """Merge an update dict into a camera config section and rebuild runtime variants.

    For motion and object filter sections, the plain Pydantic models are rebuilt
    as RuntimeMotionConfig / RuntimeFilterConfig so that rasterized numpy masks
    are recomputed.  This mirrors the logic in FrigateConfig.post_validation.

    Args:
        camera_config: The CameraConfig instance to update.
        section: Config section name (e.g. "motion", "objects").
        update: Nested dict of field updates to merge.

    Returns:
        None on success, or an error message string on failure.
    """
    from frigate.config.config import (
        FilterConfig,
        RuntimeFilterConfig,
        RuntimeMotionConfig,
    )

    found = find_action_log_setting(update, section)
    if found is not None:
        return f"{found} {REFUSAL}"
    if section == "ffmpeg" and "path" in update:
        if bundled_ffmpeg_version(str(update["path"])) is None:
            return f"ffmpeg.path {ffmpeg_refusal(str(update['path']))}"

    current = getattr(camera_config, section, None)
    if current is None:
        return f"Section '{section}' not found on camera '{camera_config.name}'"

    try:
        frame_shape = camera_config.frame_shape

        if section == "motion":
            merged = deep_merge(
                current.model_dump(exclude_unset=True),
                update,
                override=True,
            )
            camera_config.motion = RuntimeMotionConfig(
                frame_shape=frame_shape, **merged
            )

        elif section == "objects":
            merged = deep_merge(
                current.model_dump(),
                update,
                override=True,
            )
            new_objects = current.__class__.model_validate(merged)

            # Preserve private _all_objects from original config
            try:
                new_objects._all_objects = current._all_objects
            except AttributeError:
                pass

            for label in new_objects.track:
                new_objects.filters.setdefault(label, FilterConfig())

            # Rebuild RuntimeFilterConfig with merged global + per-object masks
            for obj_name, filt in new_objects.filters.items():
                merged_mask = dict(filt.mask)
                if new_objects.mask:
                    for gid, gmask in new_objects.mask.items():
                        merged_mask[f"global_{gid}"] = gmask

                new_objects.filters[obj_name] = RuntimeFilterConfig(
                    frame_shape=frame_shape,
                    mask=merged_mask,
                    **filt.model_dump(exclude_unset=True, exclude={"mask", "raw_mask"}),
                )
            camera_config.objects = new_objects

        elif section == "detect":
            # apply detect first so frame_shape reflects the new resolution
            # before we rebuild mask-dependent runtime configs below
            merged = deep_merge(current.model_dump(), update, override=True)
            camera_config.detect = current.__class__.model_validate(merged)

            new_frame_shape = camera_config.frame_shape

            # rebuild motion's rasterized_mask at the new frame_shape
            if camera_config.motion is not None:
                camera_config.motion = RuntimeMotionConfig(
                    frame_shape=new_frame_shape,
                    **camera_config.motion.model_dump(exclude_unset=True),
                )

            # rebuild per-object filter masks at the new frame_shape
            for obj_name, filt in camera_config.objects.filters.items():
                merged_mask = dict(filt.mask)
                if camera_config.objects.mask:
                    for gid, gmask in camera_config.objects.mask.items():
                        merged_mask[f"global_{gid}"] = gmask

                camera_config.objects.filters[obj_name] = RuntimeFilterConfig(
                    frame_shape=new_frame_shape,
                    mask=merged_mask,
                    **filt.model_dump(exclude_unset=True, exclude={"mask", "raw_mask"}),
                )

            # Regenerate zone contours and per-zone filter masks at the new
            # frame_shape so zone outlines and membership stay relative
            for zone in camera_config.zones.values():
                if zone.filters:
                    for zone_obj_name, zone_filter in zone.filters.items():
                        zone.filters[zone_obj_name] = RuntimeFilterConfig(
                            frame_shape=new_frame_shape,
                            **zone_filter.model_dump(exclude_unset=True),
                        )
                zone.generate_contour(new_frame_shape)

        else:
            merged = deep_merge(current.model_dump(), update, override=True)
            setattr(camera_config, section, current.__class__.model_validate(merged))

    except Exception:
        logger.exception("Config validation error")
        return "Validation error. Check logs for details."

    return None
