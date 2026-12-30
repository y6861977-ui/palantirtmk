"""Licence policy for the models that must not run in a sold product.

The original licence of these models is non-commercial or unclear, so the
features that need them stay off until allow_restricted_models is set to true.
The reasons per model are in docs/product/model-licenses.md.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import TypeAdapter, ValidationError

from frigate.util.builtin import split_config_key_path

RESTRICTED_FEATURES = {
    "semantic_search": "smart search model jinav2 (jina-clip-v2, CC-BY-NC-4.0, no commercial use)",
    "face_recognition": "face detection and recognition (YuNet, LBF, FaceNet and InsightFace weights, non-commercial or unclear licence)",
    "bird": "bird classification (iNaturalist-trained model, unclear licence)",
    "lpr": "license plate recognition (YOLOv9 weights, unclear licence)",
}

Path = tuple[Any, ...]

# a second setting that takes part in switching a feature on
_ALSO_DECIDES = {("semantic_search", "enabled"): ("semantic_search", "model")}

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


def _section(raw: Any, key: Any) -> Mapping[str, Any]:
    section = raw.get(key) if isinstance(raw, Mapping) else None
    return section if isinstance(section, Mapping) else {}


def restricted_models_allowed(raw: Any) -> bool:
    """Whether a raw config expressly allows the restricted models."""
    return isinstance(raw, Mapping) and _is_on(raw.get("allow_restricted_models"))


def _camera_switches(path: Path, camera: Any) -> dict[Path, str]:
    """Find the switches that are on in a camera and in each of its profiles."""
    found: dict[Path, str] = {
        (*path, feature, "enabled"): feature
        for feature in _CAMERA_FEATURES
        if _is_on(_section(camera, feature).get("enabled"))
    }
    for name, profile in _section(camera, "profiles").items():
        found.update(_camera_switches((*path, "profiles", name), profile))
    return found


def _active_switches(raw: Any) -> dict[Path, str]:
    """Map the path of every switch that is on to the feature it switches on.

    A camera or a profile counts on its own. A profile is applied while the
    program runs, long after the check that needs the global switch, so a
    switch that only stands there would otherwise go unnoticed.
    """
    search = _section(raw, "semantic_search")
    bird = _section(_section(raw, "classification"), "bird")
    found: dict[Path, str] = {}

    if _is_on(search.get("enabled")) and search.get("model") == "jinav2":
        found["semantic_search", "enabled"] = "semantic_search"
    if _is_on(bird.get("enabled")):
        found["classification", "bird", "enabled"] = "bird"
    for feature in _CAMERA_FEATURES:
        if _is_on(_section(raw, feature).get("enabled")):
            found[feature, "enabled"] = feature
    for name, camera in _section(raw, "cameras").items():
        found.update(_camera_switches(("cameras", name), camera))

    return found


def requested_restricted_features(raw: Any) -> list[str]:
    """Restricted features a raw config switches on, whether allowed or not."""
    requested = set(_active_switches(raw).values())
    return [feature for feature in RESTRICTED_FEATURES if feature in requested]


def _switched_off(settings: Mapping[Any, Any], path: Path) -> dict[Any, Any]:
    """Copy the settings along the path and set the switch at its end to off."""
    key, *rest = path
    value = _switched_off(settings[key], tuple(rest)) if rest else False
    return {**settings, key: value}


def without_restricted_features(raw: Any) -> tuple[Any, list[str]]:
    """Switch the restricted features off unless the config allows them.

    Args:
        raw: The parsed settings. They are not changed, and sections are copied
            before a change because a YAML alias can share one between features.

    Returns:
        The settings to validate and the features that were switched off
    """
    switches = _active_switches(raw)
    if not switches or restricted_models_allowed(raw):
        return raw, []

    result = raw
    for path in switches:
        result = _switched_off(result, path)
    return result, requested_restricted_features(raw)


def refusal_text(features: Iterable[str]) -> str:
    """Explain why these features cannot be switched on and what allows them."""
    return (
        "Models with a non-commercial or unclear licence are not allowed while "
        "the product is sold: "
        + "; ".join(RESTRICTED_FEATURES[feature] for feature in features)
        + ". To allow them expressly, set allow_restricted_models: true in "
        "config.yml. See docs/product/model-licenses.md."
    )


def _sent_switch(sent: Path, switch: Path) -> bool:
    """Whether a sent setting is this switch, a section around it, or decides it."""
    names = tuple(str(key) for key in switch)
    return sent == names[: len(sent)] or sent == _ALSO_DECIDES.get(names)


def refused_features(
    old: Any, new: Any, updates: Mapping[str, Any] | None = None
) -> list[str]:
    """Return the features a settings change may not switch on.

    Only a change that switches a restricted feature on is refused. A switch
    that was on in the saved settings already stays there, switched off by
    without_restricted_features(), so that the installation can still save its
    other settings and the customer's choice is not lost.

    Args:
        old: The saved settings before the change, None when they cannot be
            read. Nothing is refused then, so that a damaged file can be repaired
        new: The settings after the change
        updates: Values by dotted key path the request sent, to refuse switching
            on a feature that the saved settings name but the policy keeps off

    Returns:
        The refused features, empty if the change may be saved
    """
    if old is None or restricted_models_allowed(new):
        return []

    sent = [tuple(split_config_key_path(key)) for key in updates or {}]
    before = _active_switches(old)
    refused = {
        feature
        for switch, feature in _active_switches(new).items()
        if switch not in before or any(_sent_switch(path, switch) for path in sent)
    }
    return [feature for feature in RESTRICTED_FEATURES if feature in refused]


def features_switched_on(updates: Mapping[str, Any]) -> list[str]:
    """Return the restricted features that a change of running cameras switches on.

    Such a change is never saved, so there are no settings to compare it with.

    Args:
        updates: Values by dotted key path the request sent
    """
    requested = {
        path[-2]
        for path, value in (
            (split_config_key_path(key), value) for key, value in updates.items()
        )
        if path[0] == "cameras" and path[-1] == "enabled" and _is_on(value)
    }
    return [feature for feature in _CAMERA_FEATURES if feature in requested]
