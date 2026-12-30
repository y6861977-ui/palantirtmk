"""Licence policy for the models that must not run in a sold product.

The original licence of these models is non-commercial or unclear, so the
features that need them stay off until allow_restricted_models is set to true.
The reasons per model are in docs/product/model-licenses.md.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import TypeAdapter, ValidationError

RESTRICTED_FEATURES = {
    "semantic_search": "smart search model jinav2 (jina-clip-v2, CC-BY-NC-4.0, no commercial use)",
    "face_recognition": "face detection and recognition (YuNet, LBF, FaceNet and InsightFace weights, non-commercial or unclear licence)",
    "bird": "bird classification (iNaturalist-trained model, unclear licence)",
    "lpr": "license plate recognition (YOLOv9 weights, unclear licence)",
}

# the settings that switch a feature on, as config key paths
_SWITCHES = {
    "semantic_search": (("semantic_search", "enabled"), ("semantic_search", "model")),
    "face_recognition": (("face_recognition", "enabled"),),
    "bird": (("classification", "bird", "enabled"),),
    "lpr": (("lpr", "enabled"),),
}

# features that a camera and its profiles can switch on as well
_CAMERA_FEATURES = ("face_recognition", "lpr")

_BOOL = TypeAdapter(bool)


def _is_on(value: Any) -> bool:
    """Read a switch the way the config does, so that "no" and "false" are off."""
    try:
        return _BOOL.validate_python(value)
    except ValidationError:
        # the config validation reports the wrong value itself
        return False


def _section(raw: Any, key: str) -> Mapping[str, Any]:
    section = raw.get(key) if isinstance(raw, Mapping) else None
    return section if isinstance(section, Mapping) else {}


def restricted_models_allowed(raw: Any) -> bool:
    """Whether a raw config expressly allows the restricted models."""
    return isinstance(raw, Mapping) and _is_on(raw.get("allow_restricted_models"))


def requested_restricted_features(raw: Any) -> list[str]:
    """Restricted features a raw config switches on, whether allowed or not."""
    search = _section(raw, "semantic_search")
    requested = {
        "semantic_search": _is_on(search.get("enabled"))
        and search.get("model") == "jinav2",
        "face_recognition": _is_on(_section(raw, "face_recognition").get("enabled")),
        "bird": _is_on(
            _section(_section(raw, "classification"), "bird").get("enabled")
        ),
        "lpr": _is_on(_section(raw, "lpr").get("enabled")),
    }
    return [feature for feature in RESTRICTED_FEATURES if requested[feature]]


def _switched_off(parent: Mapping[str, Any], key: str) -> dict[str, Any]:
    return {**parent, key: {**_section(parent, key), "enabled": False}}


def _camera_switched_off(camera: Any, features: Iterable[str]) -> Any:
    if not isinstance(camera, Mapping):
        return camera

    result = dict(camera)
    for feature in features:
        if "enabled" in _section(result, feature):
            result = _switched_off(result, feature)

    profiles = result.get("profiles")
    if isinstance(profiles, Mapping):
        result["profiles"] = {
            name: _camera_switched_off(profile, features)
            for name, profile in profiles.items()
        }
    return result


def without_restricted_features(raw: Any) -> tuple[Any, list[str]]:
    """Switch the restricted features off unless the config allows them.

    Args:
        raw: The parsed settings. They are not changed, and sections are copied
            before a change because a YAML alias can share one between features.

    Returns:
        The settings to validate and the features that were switched off
    """
    features = requested_restricted_features(raw)
    if not features or restricted_models_allowed(raw):
        return raw, []

    result = dict(raw)
    for feature in features:
        if feature == "bird":
            result["classification"] = _switched_off(result["classification"], "bird")
        else:
            result = _switched_off(result, feature)

    # a camera that keeps the feature on would fail the check that the global
    # switch is on, and the installation would start in safe mode
    camera_features = [f for f in features if f in _CAMERA_FEATURES]
    cameras = result.get("cameras")
    if camera_features and isinstance(cameras, Mapping):
        result["cameras"] = {
            name: _camera_switched_off(camera, camera_features)
            for name, camera in cameras.items()
        }
    return result, features


def refusal_text(features: Iterable[str]) -> str:
    """Explain why these features cannot be switched on and what allows them."""
    return (
        "Models with a non-commercial or unclear licence are not allowed while "
        "the product is sold: "
        + "; ".join(RESTRICTED_FEATURES[feature] for feature in features)
        + ". To allow them expressly, set allow_restricted_models: true in "
        "config.yml. See docs/product/model-licenses.md."
    )


def _switches_on(path: tuple[str, ...], value: Any, feature: str) -> bool:
    """Whether a sent setting is a switch of a feature that ends up on."""
    if path[0] == "cameras":
        return path[-2:] == (feature, "enabled") and _is_on(value)
    return any(path == switch[: len(path)] for switch in _SWITCHES[feature])


def restricted_change_refusal(
    old: Any, new: Any, updates: Mapping[str, Any] | None = None
) -> str | None:
    """Return why a settings change is refused, None if it may be saved.

    Only a change that switches a restricted feature on is refused. A feature
    that was on in the saved settings already stays there, switched off by
    without_restricted_features(), so that the installation can still save its
    other settings and the customer's choice is not lost.

    Args:
        old: The saved settings before the change, None when they cannot be
            read. Nothing is refused then, so that a damaged file can be repaired
        new: The settings after the change
        updates: Values by dotted key path the request sent, to refuse switching
            on a feature that the saved settings name but the policy keeps off
    """
    if old is None or restricted_models_allowed(new):
        return None

    sent = [(tuple(key.split(".")), value) for key, value in (updates or {}).items()]
    before = requested_restricted_features(old)
    refused = [
        feature
        for feature in requested_restricted_features(new)
        if feature not in before
        or any(_switches_on(path, value, feature) for path, value in sent)
    ]
    return refusal_text(refused) if refused else None
