"""Product-level permissions for installation roles.

The rules enforced here were confirmed by the product owner in
docs/product/roadmap.md: the admin can do everything the owner can; the
action log is read by the admin and the owner only, while no user, including
admin and owner, may edit or delete its entries. The owner may add and edit
cameras, manage users and change settings, but may not delete video, may not
remove cameras (retention cleanup deletes the recordings of removed
cameras), may not touch the built-in admin account, and may not shorten retention, turn recording off, turn motion or object detection off, or change storage paths. This module is the single place that decides which
roles hold which product permissions, so endpoints and tests check the same
thing.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.parse
from collections.abc import Iterable, Mapping
from functools import cache
from typing import TYPE_CHECKING

from frigate.util.builtin import split_config_key_path

if TYPE_CHECKING:
    from frigate.config import CameraConfig, FrigateConfig

__all__ = [
    "PERMISSION_ACTION_LOG_READ",
    "PERMISSION_CAMERAS_MANAGE",
    "PERMISSION_SETTINGS_MANAGE",
    "PERMISSION_USERS_MANAGE",
    "ROLE_ADMIN",
    "ROLE_OWNER",
    "ROLE_VIEWER",
    "has_permission",
    "may_read_action_log",
    "owner_camera_address_violation",
    "owner_camera_source_and_address_violation",
    "owner_camera_source_violation",
    "owner_camera_value_violation",
    "owner_config_change_violation",
    "owner_config_set_violation",
    "owner_update_topic_violation",
]

ROLE_ADMIN = "admin"
ROLE_OWNER = "site_owner"
ROLE_VIEWER = "viewer"

# Reading the action log. The log does not exist yet; endpoints that serve it
# will check this permission later.
PERMISSION_ACTION_LOG_READ = "action_log:read"

# Adding, editing and removing cameras. Camera removal through
# DELETE /cameras/{name} also deletes stored video, so that endpoint stays
# admin-only even though this permission is granted to the owner.
PERMISSION_CAMERAS_MANAGE = "cameras:manage"

# Managing non-admin user accounts. Admin accounts stay admin-only.
PERMISSION_USERS_MANAGE = "users:manage"

# Changing configuration. Retention, turning recording on or off, and storage
# paths are pinned to the current values for the owner (see the guards below).
PERMISSION_SETTINGS_MANAGE = "settings:manage"

_OWNER_PERMISSIONS = frozenset(
    {
        PERMISSION_ACTION_LOG_READ,
        PERMISSION_CAMERAS_MANAGE,
        PERMISSION_SETTINGS_MANAGE,
        PERMISSION_USERS_MANAGE,
    }
)

# Admin inherits every permission the owner has and keeps the existing
# admin-only rights (deleting video, retention and storage changes, the raw
# config editor, the built-in admin account).
_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_ADMIN: _OWNER_PERMISSIONS,
    ROLE_OWNER: _OWNER_PERMISSIONS,
}

# Allow-list of top-level config sections the owner may change. Everything
# else (auth, proxy, database, mqtt, ffmpeg, environment variables,
# enrichments, system internals, ...) is refused by default. Retention and
# recording changes are admin-only until the product owner decides otherwise.
# The owner may add and edit cameras; removing a camera is admin-only because
# the retention cleanup deletes the recordings of cameras that no longer
# exist. go2rtc streams are handled separately below.
_OWNER_ALLOWED_TOP_LEVEL = frozenset(
    {
        "ui",
        "birdseye",
        "detect",
        "motion",
        "objects",
        "audio",
        "live",
        "timestamp_style",
        "notifications",  # except the email credentials subsection
        "cameras",  # subject to the per-camera rules below
    }
)

# Camera fields the owner may change, by name. An unknown field is refused.
_OWNER_CAMERA_ALLOWED_FIELDS = frozenset(
    {
        "friendly_name",
        "enabled",  # true only on a new camera, see the walk below
        "audio",
        "birdseye",
        "detect",
        "ffmpeg",
        "live",
        "motion",
        "objects",
        "review",
        "snapshots",
        "timestamp_style",
        "best_image_timeout",
        "mqtt",
        "notifications",
        "onvif",
        "type",
        "ui",
        "webui_url",
        "zones",
        "profiles",  # same rules apply inside each profile
    }
)

# Camera fields the owner may never change, on a camera or inside a profile.
_OWNER_CAMERA_REFUSED_FIELDS = frozenset(
    {
        "record",
        "genai",
        "face_recognition",
        "lpr",
        "semantic_search",
        "audio_transcription",
    }
)

# Camera protocols an owner may use. go2rtc ffmpeg: sources are allowed only
# when the wrapped source is itself an allowed protocol.
_OWNER_CAMERA_SOURCE_SCHEMES = frozenset({"rtsp", "rtsps", "http", "https", "rtmp"})

# The camera wizard restreams through the local go2rtc RTSP endpoint.
_OWNER_LOCAL_RTSP_EXCEPTION = re.compile(r"rtsp://127\.0\.0\.1:8554/[A-Za-z0-9_-]+")


def has_permission(role: str, permission: str) -> bool:
    """Return True if `role` holds `permission`."""
    return permission in _ROLE_PERMISSIONS.get(role, frozenset())


def may_read_action_log(role: str) -> bool:
    """Return True if `role` may read the action log once it exists."""
    return has_permission(role, PERMISSION_ACTION_LOG_READ)


# go2rtc source options after "#" that owners may use; anything else,
# including transport=, can redirect the connection away from the checked
# address.
_OWNER_GO2RTC_SOURCE_OPTIONS = frozenset({"backchannel", "timeout"})


def owner_camera_source_violation(source: str) -> str | None:
    """Refuse camera or stream sources outside the owner protocol allow-list."""
    candidate = source.strip()
    if "#" in candidate:
        base, *options = candidate.split("#")
        for option in options:
            name = option.split("=", 1)[0].strip()
            if name not in _OWNER_GO2RTC_SOURCE_OPTIONS:
                return (
                    f"go2rtc source option '#{option[:32]}' is not allowed "
                    "for the owner role"
                )
        candidate = base.strip()
    if candidate.lower().startswith("ffmpeg:") and not candidate.startswith("ffmpeg:"):
        return "Source schemes must be lowercase for the owner role"
    if candidate.startswith("ffmpeg:"):
        # the camera wizard wraps sources as ffmpeg:<url>; the wrapped source
        # must be allowed on its own
        return owner_camera_source_violation(candidate[len("ffmpeg:") :])
    scheme = candidate.split(":", 1)[0].lower() if ":" in candidate else ""
    if scheme not in _OWNER_CAMERA_SOURCE_SCHEMES:
        return (
            "Camera and stream sources must use rtsp, rtsps, http, https or "
            f"rtmp; '{source[:64]}' is not allowed for the owner role"
        )
    return None


_PLAIN_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")


def owner_plain_host_violation(host: str) -> str | None:
    """Address check for an ONVIF/Reolink host.

    Accepts a plain host name or IP with an optional port, or the same with
    an http:// or https:// prefix as the ONVIF field documents. No user
    name, path, query or fragment; IPv6 literals are refused.
    """
    candidate = host.strip()
    rest = candidate
    lowered = candidate.lower()
    if lowered.startswith("http://"):
        rest = candidate[len("http://") :]
    elif lowered.startswith("https://"):
        rest = candidate[len("https://") :]
    elif "://" in candidate:
        return f"ONVIF and Reolink hosts may only use http or https, got '{host[:64]}'"

    if (
        "/" in rest
        or "?" in rest
        or "#" in rest
        or "@" in rest
        or any(c.isspace() for c in rest)
        or rest.startswith("[")
    ):
        return (
            "ONVIF and Reolink hosts must be a plain host name or address "
            f"with an optional port, got '{host[:64]}'"
        )

    host_part = rest
    if ":" in rest:
        name, _, port = rest.rpartition(":")
        if not port.isdigit():
            return f"ONVIF and Reolink host port is not numeric in '{host[:64]}'"
        host_part = name

    if not _PLAIN_HOST_RE.match(host_part):
        return (
            "ONVIF and Reolink hosts must be a plain host name or address, "
            f"got '{host[:64]}'"
        )
    return owner_camera_address_violation(f"http://{rest}")


@cache
def _server_own_addresses() -> frozenset[str]:
    """IP addresses belonging to this server, for the owner address check."""
    addresses: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addresses.add(str(info[4][0]).split("%")[0])
    except OSError:
        pass
    try:
        import netifaces

        for iface in netifaces.interfaces():
            for family in (netifaces.AF_INET, netifaces.AF_INET6):
                for addr in netifaces.ifaddresses(iface).get(family, []):
                    addresses.add(addr["addr"].split("%")[0])
    except Exception:
        pass
    return frozenset(addresses)


def owner_camera_address_violation(source: str) -> str | None:
    """Refuse owner camera addresses that point at the server itself.

    Resolves the host and refuses loopback, unspecified, link-local and
    multicast addresses, IPv6 included, and any address belonging to the
    server. Private camera LAN ranges stay allowed. The only loopback
    exception is the wizard restream address rtsp://127.0.0.1:8554/<name>.
    """
    candidate = source.split("#", 1)[0].strip()
    if _OWNER_LOCAL_RTSP_EXCEPTION.fullmatch(candidate):
        return None
    if candidate.lower().startswith("ffmpeg:"):
        candidate = candidate[len("ffmpeg:") :]

    host: str | None = None
    if "://" in candidate:
        try:
            host = urllib.parse.urlsplit(candidate).hostname
        except ValueError:
            host = None
    else:
        host = candidate.split(":", 1)[0].split("/", 1)[0] or None

    if not host:
        return f"Camera address '{source[:64]}' has no host"
    if "{FRIGATE_" in source:
        return (
            "New {FRIGATE_*} placeholders are not allowed in owner camera "
            f"addresses ({source[:64]})"
        )

    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        # a name that does not resolve is allowed only when it is a
        # well-formed host name; cameras may legitimately be offline at
        # save time, but malformed hosts are refused
        if _PLAIN_HOST_RE.match(host):
            return None
        return f"Camera address host '{host[:64]}' is not well-formed"

    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        # convert IPv4-mapped IPv6 before the property checks; the Python
        # shipped in the image classifies mapped forms differently
        mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
        if mapped is not None:
            ip = mapped
        if (
            ip.is_loopback
            or ip.is_unspecified
            or ip.is_link_local
            or ip.is_multicast
            or str(ip) in _server_own_addresses()
        ):
            return (
                f"Camera address '{host}' points at the server or a special "
                "address and is not allowed for the owner role"
            )
    return None


def owner_camera_source_and_address_violation(source: str) -> str | None:
    """Protocol and address checks combined for one camera source."""
    return owner_camera_source_violation(source) or owner_camera_address_violation(
        source
    )


@cache
def _known_ffmpeg_presets() -> frozenset[str]:
    """Exact names of every ffmpeg argument preset Frigate ships."""
    from frigate.ffmpeg_presets import (
        PRESETS_HW_ACCEL_DECODE,
        PRESETS_HW_ACCEL_ENCODE_BIRDSEYE,
        PRESETS_HW_ACCEL_ENCODE_PREVIEW,
        PRESETS_HW_ACCEL_ENCODE_TIMELAPSE,
        PRESETS_HW_ACCEL_SCALE,
        PRESETS_INPUT,
        PRESETS_RECORD_OUTPUT,
    )

    names: set[str] = set()
    for presets in (
        PRESETS_HW_ACCEL_DECODE,
        PRESETS_HW_ACCEL_SCALE,
        PRESETS_HW_ACCEL_ENCODE_BIRDSEYE,
        PRESETS_HW_ACCEL_ENCODE_TIMELAPSE,
        PRESETS_HW_ACCEL_ENCODE_PREVIEW,
        PRESETS_INPUT,
        PRESETS_RECORD_OUTPUT,
    ):
        names.update(presets.keys())
    return frozenset(names)


# FFmpeg's benign default global arguments; owners may keep these, an empty
# list, "auto" or an exact preset name, but no custom argument lists.
_FFMPEG_DEFAULT_GLOBAL_ARGS = ["-hide_banner", "-loglevel", "warning", "-threads", "2"]


def _owner_ffmpeg_args_violation(key_path: str, value: object) -> str | None:
    if isinstance(value, list):
        if not value or value == _FFMPEG_DEFAULT_GLOBAL_ARGS:
            return None
        return f"Custom ffmpeg argument lists require the admin role ({key_path})"
    if isinstance(value, str):
        if value == "auto" or value in _known_ffmpeg_presets():
            return None
        return (
            f"Only known ffmpeg argument presets are allowed for the owner ({key_path})"
        )
    return None


def _ffmpeg_parts_index(parts: list[str]) -> int | None:
    """Position of the ffmpeg section in a camera path, by structure only.

    Camera, profile and zone names never influence the result, so a camera
    named "ffmpeg" or a profile named "onvif" cannot move the checks.
    """
    if len(parts) >= 4 and parts[0] == "cameras" and parts[2] == "ffmpeg":
        return 2
    if (
        len(parts) >= 6
        and parts[0] == "cameras"
        and parts[2] == "profiles"
        and parts[4] == "ffmpeg"
    ):
        return 4
    return None


def _contains_retained_field(parts: list[str]) -> bool:
    """Whether a path crosses a retain field, ignoring names of cameras,
    profiles and zones."""
    skip_next = False
    for i, segment in enumerate(parts):
        if i <= 1:
            continue  # top-level key and camera name
        if skip_next:
            skip_next = False
            continue
        if segment in ("zones", "profiles"):
            skip_next = True  # the next segment is a zone/profile name
            continue
        if segment == "retain":
            return True
    return False


def _profile_final_enabled(
    camera: CameraConfig, profile_name: str, section: str
) -> bool:
    """Final enabled value for a camera under one of its profiles.

    Mirrors the runtime profile merge: a profile value that is explicitly
    set wins, everything else falls back to the camera's own final value
    (which already merges the global section and the model default).
    """
    camera_value = bool(getattr(camera, section).enabled)
    profile = camera.profiles.get(profile_name)
    if profile is None:
        return camera_value
    section_config = getattr(profile, section, None)
    if section_config is None:
        return camera_value
    if "enabled" in section_config.model_fields_set:
        return bool(section_config.enabled)
    return bool(camera_value)


def owner_detect_motion_transition_violation(
    old_config: FrigateConfig | None, new_config: FrigateConfig | None
) -> str | None:
    """Refuse when the final detect or motion value goes from on to off.

    The values come from parsed FrigateConfig objects, so the parser's own
    merging, defaults and boolean conversion decide what "off" means. A
    camera or profile that is new in this save has no earlier value and is
    allowed. When a final value cannot be worked out, the change is
    refused.
    """
    if old_config is None or new_config is None:
        return (
            "The resulting configuration could not be evaluated; "
            "only admins may save this change"
        )

    for section in ("detect", "motion"):
        old_global = getattr(old_config, section, None)
        new_global = getattr(new_config, section, None)
        old_value = old_global.enabled if old_global is not None else None
        new_value = new_global.enabled if new_global is not None else None
        if old_value and new_value is False:
            return f"Turning {section} off requires the admin role"

        for camera in set(old_config.cameras) & set(new_config.cameras):
            old_camera = old_config.cameras[camera]
            new_camera = new_config.cameras[camera]

            old_value = getattr(old_camera, section).enabled
            new_value = getattr(new_camera, section).enabled
            if old_value and not new_value:
                return (
                    f"Turning {section} off for camera '{camera}' "
                    "requires the admin role"
                )

            for profile in set(old_camera.profiles) | set(new_camera.profiles):
                old_value = _profile_final_enabled(old_camera, profile, section)
                new_value = _profile_final_enabled(new_camera, profile, section)
                if old_value and not new_value:
                    return (
                        f"Turning {section} off in profile '{profile}' of "
                        f"camera '{camera}' requires the admin role"
                    )

    return None


def _profile_defers_to_camera(
    camera: CameraConfig, profile_name: str, section: str
) -> bool:
    """Whether the profile leaves the section's enabled value to the camera."""
    profile = camera.profiles.get(profile_name)
    if profile is None:
        return True
    section_config = getattr(profile, section, None)
    if section_config is None:
        return True
    return "enabled" not in section_config.model_fields_set


def owner_runtime_detect_motion_violation(
    running_config: FrigateConfig | None,
    new_config: FrigateConfig | None,
    rewritten_yaml_keys: Iterable[str],
    stored_runtime_state: Mapping[str, Mapping[str, bool]],
    swap_applies_now: bool,
) -> str | None:
    """Refuse when a save takes detect or motion from on to off in effect.

    The file comparison alone is not enough: an admin can have turned
    detection on with the live switch, which lives in the running config and,
    for detect, in the persisted runtime state that is replayed after a
    restart. The "before" side is therefore the running value, and the
    "after" side is what will really be in effect:

    - an explicit rewrite of the enabled key is judged by the new file value
      alone (turning it off is refused here, turning it on applies);
    - otherwise a stored detect switch survives the save and still applies,
      and when the running config is swapped now a live-on value is kept, so
      both count as still on.

    Global sections and profiles are judged with the same adjustment; a
    profile that does not set enabled itself follows the camera's effective
    value. When a final value cannot be worked out, the change is refused.
    """
    if running_config is None or new_config is None:
        return (
            "The resulting configuration could not be evaluated; "
            "only admins may save this change"
        )

    rewritten = set(rewritten_yaml_keys)

    for section in ("detect", "motion"):
        old_global = getattr(running_config, section, None)
        new_global = getattr(new_config, section, None)
        old_value = old_global.enabled if old_global is not None else None
        new_value = new_global.enabled if new_global is not None else None
        if old_value and new_value is False:
            return f"Turning {section} off requires the admin role"

        for camera in set(running_config.cameras) & set(new_config.cameras):
            old_camera = running_config.cameras[camera]
            new_camera = new_config.cameras[camera]

            old_value = bool(getattr(old_camera, section).enabled)
            new_value = bool(getattr(new_camera, section).enabled)
            enabled_key = f"cameras.{camera}.{section}.enabled"
            if enabled_key not in rewritten:
                if section == "detect":
                    stored = stored_runtime_state.get(camera, {}).get("detect")
                    if stored is not None:
                        new_value = bool(stored)
                if swap_applies_now:
                    # the swap keeps a live-on value, so judge that result
                    new_value = new_value or old_value
            if old_value and not new_value:
                return (
                    f"Turning {section} off for camera '{camera}' "
                    "requires the admin role"
                )

            for profile in set(old_camera.profiles) | set(new_camera.profiles):
                old_profile_value = _profile_final_enabled(old_camera, profile, section)
                new_profile_value = _profile_final_enabled(new_camera, profile, section)
                if _profile_defers_to_camera(new_camera, profile, section):
                    new_profile_value = new_value
                if old_profile_value and not new_profile_value:
                    return (
                        f"Turning {section} off in profile '{profile}' of "
                        f"camera '{camera}' requires the admin role"
                    )

    return None


def owner_camera_value_violation(
    parts: list[str], value: object, current_value: object = None
) -> str | None:
    """Value-level guard for owner changes under cameras.<name>.

    `current_value` is the value already in the saved config; unchanged
    values are skipped so editing other fields of a camera that an admin
    configured with custom values keeps working. Pass None (the default)
    when no current value is available, which refuses non-preset values.
    """
    if len(parts) < 3 or parts[0] != "cameras":
        return None

    changed = current_value is None or value != current_value
    if not changed:
        return None

    # camera ffmpeg settings, also inside profiles, by position only
    ffmpeg_idx = _ffmpeg_parts_index(parts)
    if ffmpeg_idx is not None:
        field = parts[ffmpeg_idx + 1] if len(parts) > ffmpeg_idx + 1 else ""

        if field == "path":
            return f"Changing the ffmpeg binary path requires the admin role ({'.'.join(parts)})"

        if field == "inputs" and isinstance(value, list):
            for item in value:
                if not isinstance(item, dict):
                    continue
                if "path" in item:
                    violation = owner_camera_source_and_address_violation(
                        str(item["path"])
                    )
                    if violation is not None:
                        return violation
                for args_key in ("global_args", "hwaccel_args", "input_args"):
                    if args_key in item:
                        violation = _owner_ffmpeg_args_violation(
                            ".".join(parts) + f".{args_key}", item[args_key]
                        )
                        if violation is not None:
                            return violation
            return None

        if field in ("global_args", "hwaccel_args", "input_args"):
            return _owner_ffmpeg_args_violation(".".join(parts), value)

        if field == "output_args":
            if isinstance(value, dict):
                for output_value in value.values():
                    violation = _owner_ffmpeg_args_violation(
                        ".".join(parts), output_value
                    )
                    if violation is not None:
                        return violation
                return None
            return _owner_ffmpeg_args_violation(".".join(parts), value)

        return None

    # ONVIF camera hosts are fetched by the server as well, by position only
    onvif_field = (
        parts[3]
        if len(parts) == 4 and parts[2] == "onvif"
        else parts[5]
        if len(parts) == 6 and parts[2] == "profiles"
        else None
    )
    if onvif_field == "host" and isinstance(value, str):
        return owner_plain_host_violation(value)

    return None


def _camera_field_for_parts(parts: list[str]) -> tuple[str, bool]:
    """Return (field, inside_profile) for a camera config path."""
    if len(parts) >= 5 and parts[2] == "profiles":
        return parts[4], True
    if len(parts) >= 3:
        return parts[2], False
    return "", False


def _owner_path_violation(
    parts: list[str], key_path: str, *, new_camera: bool = False
) -> str | None:
    """Allow-list check for one flattened config path.

    Returns a refusal reason when the owner may not change this path, else
    None. `new_camera` marks paths under a camera the current config does
    not have yet.
    """
    for i, segment in enumerate(parts):
        if segment == "genai" and i > 0 and parts[i - 1] in ("objects", "review"):
            return (
                f"Changing AI enrichment settings requires the admin role ({key_path})"
            )

    email_field = (
        parts[1]
        if parts[0] == "notifications" and len(parts) >= 2
        else parts[3]
        if parts[0] == "cameras" and len(parts) >= 4 and parts[2] == "notifications"
        else parts[5]
        if parts[0] == "cameras"
        and len(parts) >= 6
        and parts[2] == "profiles"
        and parts[4] == "notifications"
        else None
    )
    if email_field == "email":
        return (
            f"Changing notification email settings requires the admin role ({key_path})"
        )

    if _contains_retained_field(parts):
        return f"Changing retention settings requires the admin role ({key_path})"

    if parts and parts[0] == "cameras" and len(parts) >= 2:
        field, _ = _camera_field_for_parts(parts)
        if field in _OWNER_CAMERA_REFUSED_FIELDS:
            return f"Changing '{key_path}' requires the admin role"
        if field and field not in _OWNER_CAMERA_ALLOWED_FIELDS:
            return (
                f"Unknown camera field '{field}' requires the admin role ({key_path})"
            )
        return None

    if parts[0] in _OWNER_ALLOWED_TOP_LEVEL:
        return None

    return f"Changing '{parts[0]}' settings requires the admin role"


def _owner_go2rtc_violation(
    parts: list[str], new: object, current_raw: dict
) -> str | None:
    """Owners may add new go2rtc streams with allowed sources only.

    Changing or removing an existing stream entry stays admin-only.
    """
    current_streams = (current_raw.get("go2rtc") or {}).get("streams") or {}
    name = parts[2]
    if name in current_streams:
        return (
            f"Changing the existing go2rtc stream '{name}' requires the "
            f"admin role ({'.'.join(parts)})"
        )
    sources = new if isinstance(new, list) else [new]
    for source in sources:
        if isinstance(source, str):
            violation = owner_camera_source_and_address_violation(source)
            if violation is not None:
                return violation
    return None


def owner_config_change_violation(
    current_raw: dict | None, new_raw: dict | None
) -> str | None:
    """Return a refusal reason when an owner config save is not allowed.

    Compares the incoming raw config against the current one and checks
    every changed path against the owner allow-list: anything not named as
    safe is refused. Removing a camera is refused because the retention
    cleanup later deletes the stored recordings of cameras that no longer
    exist. Used by /config/save and by /config/set on the config built in
    memory from the updates and replace_paths.
    """
    current_raw = current_raw or {}
    new_raw = new_raw or {}
    current_cameras = current_raw.get("cameras") or {}
    new_cameras = new_raw.get("cameras") or {}

    def walk(old: object, new: object, parts: list[str]) -> str | None:
        if old == new:
            return None

        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(set(old) | set(new), key=str):
                result = walk(old.get(key), new.get(key), parts + [str(key)])
                if result:
                    return result
            return None

        if isinstance(new, dict):
            if old is not None and not isinstance(old, dict):
                # a mapping replaces a non-mapping value (for example an
                # empty dict blanking a setting); judge it as one change
                return _owner_path_violation(parts, ".".join(parts))
            for key in sorted(new, key=str):
                result = walk(
                    old.get(key) if isinstance(old, dict) else None,
                    new[key],
                    parts + [str(key)],
                )
                if result:
                    return result
            return None

        if isinstance(old, dict):
            for key in sorted(old, key=str):
                result = walk(old[key], None, parts + [str(key)])
                if result:
                    return result
            return None

        # leaf difference; classify the camera context
        if len(parts) >= 2 and parts[0] == "cameras":
            if parts[1] not in new_cameras and parts[1] in current_cameras:
                return (
                    "Removing a camera requires the admin role because its "
                    f"recordings are deleted by retention cleanup ({parts[1]})"
                )
            new_camera = parts[1] not in current_cameras

            path_violation = _owner_path_violation(
                parts, ".".join(parts), new_camera=new_camera
            )
            if path_violation is not None:
                return path_violation

            field, _ = _camera_field_for_parts(parts)
            if field == "enabled":
                if new_camera:
                    if new is False:
                        return (
                            f"Adding a disabled camera requires the admin role "
                            f"({parts[1]})"
                        )
                    return None
                return (
                    f"Enabling or disabling a camera requires the admin role "
                    f"({parts[1]})"
                )

            if isinstance(new, str) and "{FRIGATE_" in new and new != old:
                return (
                    "New {FRIGATE_*} placeholders require the admin role "
                    f"({'.'.join(parts)})"
                )

            return owner_camera_value_violation(parts, new)

        if len(parts) >= 3 and parts[0] == "go2rtc" and parts[1] == "streams":
            return _owner_go2rtc_violation(parts, new, current_raw)

        if isinstance(new, str) and "{FRIGATE_" in new and new != old:
            return (
                "New {FRIGATE_*} placeholders require the admin role "
                f"({'.'.join(parts)})"
            )

        return _owner_path_violation(parts, ".".join(parts))

    return walk(current_raw, new_raw, [])


# camera section names as used in the config/set update_topic values
_CAMERA_UPDATE_TOPICS = {
    "detect": "detect",
    "record": "record",
    "snapshots": "snapshots",
    "motion": "motion",
    "objects": "objects",
    "review": "review",
    "audio": "audio",
    "notifications": "notifications",
    "live": "live",
    "timestamp_style": "timestamp_style",
    "audio_transcription": "audio_transcription",
    "birdseye": "birdseye",
    "face_recognition": "face_recognition",
    "ffmpeg": "ffmpeg",
    "lpr": "lpr",
    "semantic_search": "semantic_search",
    "mqtt": "mqtt",
    "onvif": "onvif",
    "ui": "ui",
    "zones": "zones",
}


def owner_update_topic_violation(
    topic: str,
    update_keys: list[str],
    added_cameras: frozenset[str] = frozenset(),
) -> str | None:
    """Refuse owner update_topic values that do not match the changed section.

    Removal and record/enabled topics can stop a camera, so they are always
    refused for the owner. The camera wizard announces a new camera with
    config/cameras/<name>/add, which is allowed only for a camera that is
    new in the same save.
    """
    if not topic:
        return None

    segments = topic.split("/")
    if "remove" in segments or segments[-1] in ("record", "enabled"):
        return f"update_topic '{topic}' is not allowed for the owner role"

    if len(segments) == 4 and segments[:2] == ["config", "cameras"]:
        if segments[3] == "add":
            if segments[2] in added_cameras:
                return None
            return (
                f"update_topic '{topic}' is only allowed when the camera is "
                "added in the same save"
            )

    allowed: set[str] = set()
    for key in update_keys:
        parts = split_config_key_path(key)
        if parts[0] == "cameras" and len(parts) >= 3:
            mapped = _CAMERA_UPDATE_TOPICS.get(parts[2])
            if mapped:
                allowed.add(f"config/cameras/{parts[1]}/{mapped}")
        elif parts[0] in _CAMERA_UPDATE_TOPICS:
            mapped = _CAMERA_UPDATE_TOPICS[parts[0]]
            allowed.add(f"config/{parts[0]}")
            allowed.add(f"config/cameras/*/{mapped}")
        else:
            allowed.add(f"config/{parts[0]}")

    if topic not in allowed:
        return (
            f"update_topic '{topic}' does not match the changed section, "
            "which is not allowed for the owner role"
        )
    return None


def owner_config_set_violation(key_path: str, value: object) -> str | None:
    """Return a refusal reason when an owner config/set update is not allowed.

    `key_path` is a flattened dotted config path such as
    "cameras.front_door.detect.fps". Only allow-listed paths pass; see
    _owner_path_violation. The /config/set handler itself judges the final
    in-memory config with owner_config_change_violation instead.
    """
    return _owner_path_violation(split_config_key_path(key_path), key_path)
