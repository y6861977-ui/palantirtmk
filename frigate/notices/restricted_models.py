"""Notices for features the model licence policy keeps switched off."""

from collections.abc import Iterable

from frigate.config.model_policy import RESTRICTED_FEATURES
from frigate.notices import raise_notice, resolve_notice


def notice_kind(feature: str) -> str:
    """Notice kind for a restricted feature; each has its own translated text."""
    return f"restricted_{feature}_disabled"


def report_restricted_models(disabled: Iterable[str]) -> None:
    """Raise a notice per switched off feature and resolve the others.

    Notices outlive a restart, so one from an earlier start has to go once the
    feature is allowed or no longer asked for.
    """
    switched_off = set(disabled)
    for feature in RESTRICTED_FEATURES:
        if feature in switched_off:
            raise_notice(notice_kind(feature))
        else:
            resolve_notice(notice_kind(feature))
