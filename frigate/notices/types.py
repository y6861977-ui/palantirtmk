"""Notice kinds and the definitions that fix their severity and category."""

from dataclasses import dataclass
from enum import Enum
from typing import Any


class NoticeSeverity(str, Enum):
    error = "error"
    warning = "warning"
    info = "info"


SEVERITY_ORDER: dict[NoticeSeverity, int] = {
    NoticeSeverity.error: 0,
    NoticeSeverity.warning: 1,
    NoticeSeverity.info: 2,
}


@dataclass(frozen=True)
class NoticeKind:
    """One kind of notice. Producers pass the key; everything else comes from here.

    Attributes:
        key: Stable machine-readable name, also the translation key suffix
        severity: error, warning, or info
        category: camera, detector, model, or system; a camera scope is a
            camera name, and the UI shows it
        link: app route or absolute URL for the row, filled in from params
        counts_repeats: whether raising an existing notice counts another
            occurrence, which also shows an acknowledged notice again
        lasting: whether the notice stands for a condition that its producer
            resolves when it ends, so an acknowledged one returns with the next
            such condition although repeats do not count
        batch_repeats: whether repeats wait in memory for the next flush
        keep_latest: rows of this kind to keep; a new row drops the oldest
        reportable: whether a future analytics reporter may send this kind's counts
    """

    key: str
    severity: NoticeSeverity
    category: str
    link: str | None = None
    counts_repeats: bool = True
    lasting: bool = False
    batch_repeats: bool = False
    keep_latest: int | None = None
    reportable: bool = True

    @property
    def acknowledgeable(self) -> bool:
        """Whether a hidden notice can come back when it happens again."""
        return self.counts_repeats or self.lasting

    def link_for(self, params: dict[str, Any]) -> str | None:
        """The link with params filled in, or None if a param is missing."""
        if self.link is None:
            return None

        try:
            return self.link.format(**params)
        except (KeyError, IndexError, TypeError, ValueError):
            return None


_KINDS = (
    NoticeKind(
        "detector_stuck", NoticeSeverity.warning, "detector", link="/system#general"
    ),
    # not raised any more, models_missing says it for the whole function
    NoticeKind("model_download_failed", NoticeSeverity.error, "model"),
    NoticeKind(
        "skipped_detections",
        NoticeSeverity.warning,
        "camera",
        link="/system#cameras",
    ),
    # frames of the camera keep failing, so nothing is detected and the
    # recorder, which waits on frame data, stores nothing for it
    NoticeKind(
        "detection_failed",
        NoticeSeverity.error,
        "camera",
        link="/system#cameras",
        counts_repeats=False,
        lasting=True,
    ),
    NoticeKind(
        "ffmpeg_high_cpu", NoticeSeverity.warning, "camera", link="/system#cameras"
    ),
    NoticeKind(
        "detect_high_cpu", NoticeSeverity.warning, "camera", link="/system#cameras"
    ),
    # once per run of recordings with almost no audio, which stall in browsers
    NoticeKind(
        "recording_audio_dropout",
        NoticeSeverity.warning,
        "camera",
        link="/settings?page=cameraFfmpeg&camera={camera}",
    ),
    NoticeKind("shm_too_low", NoticeSeverity.warning, "system", link="/system#storage"),
    # the config did not load and Frigate runs in safe mode, without cameras
    NoticeKind("config_broken", NoticeSeverity.error, "system", counts_repeats=False),
    # a function is off because its model files are absent and cannot be
    # fetched, or because they do not load; the scope is the function
    NoticeKind("models_missing", NoticeSeverity.error, "system", counts_repeats=False),
    NoticeKind("models_damaged", NoticeSeverity.error, "system", counts_repeats=False),
    # semantic search is on in the config, but its tables cannot be opened,
    # mostly because the sqlite-vec extension is missing
    NoticeKind(
        "smart_search_unavailable",
        NoticeSeverity.error,
        "system",
        counts_repeats=False,
        reportable=False,
    ),
    # the storage kinds are checked every few minutes, so a repeat is the same
    # lasting condition and must not count or show a hidden notice again
    # less than an hour of recording space left, and the cleanup can't free more
    NoticeKind(
        "storage_space_low",
        NoticeSeverity.error,
        "system",
        link="/system#storage",
        counts_repeats=False,
        lasting=True,
    ),
    # the disk is too small for the configured retention
    NoticeKind(
        "storage_retention_short",
        NoticeSeverity.warning,
        "system",
        link="/system#storage",
        counts_repeats=False,
        lasting=True,
    ),
    # other files keep filling the recordings disk
    NoticeKind(
        "storage_filled_by_others",
        NoticeSeverity.error,
        "system",
        link="/system#storage",
        counts_repeats=False,
        lasting=True,
    ),
    # the disk with the database and the settings has no space left
    NoticeKind(
        "settings_disk_full",
        NoticeSeverity.error,
        "system",
        link="/system#storage",
        counts_repeats=False,
        lasting=True,
    ),
    # recordings of one camera are not reaching the archive disk
    NoticeKind(
        "recording_failed",
        NoticeSeverity.error,
        "camera",
        link="/system#cameras",
        counts_repeats=False,
        lasting=True,
    ),
    # features switched off at startup because their models have a
    # non-commercial or unclear licence and are not expressly allowed
    NoticeKind(
        "restricted_semantic_search_disabled",
        NoticeSeverity.warning,
        "system",
        link="/settings",
        counts_repeats=False,
    ),
    NoticeKind(
        "restricted_face_recognition_disabled",
        NoticeSeverity.warning,
        "system",
        link="/settings",
        counts_repeats=False,
    ),
    NoticeKind(
        "restricted_bird_disabled",
        NoticeSeverity.warning,
        "system",
        link="/settings",
        counts_repeats=False,
    ),
    NoticeKind(
        "restricted_lpr_disabled",
        NoticeSeverity.warning,
        "system",
        link="/settings",
        counts_repeats=False,
    ),
    NoticeKind(
        "object_processing_behind",
        NoticeSeverity.warning,
        "system",
        link="/system#cameras",
    ),
    # one row per user per burst; the login log lines carry the address
    NoticeKind(
        "failed_login",
        NoticeSeverity.warning,
        "system",
        link="/logs",
        batch_repeats=True,
        keep_latest=100,
    ),
    # the action log; what went wrong is on its own screen and in its entries
    NoticeKind(
        "action_log_not_writing",
        NoticeSeverity.error,
        "system",
        counts_repeats=False,
        lasting=True,
        reportable=False,
    ),
    NoticeKind(
        "action_log_low_space",
        NoticeSeverity.warning,
        "system",
        link="/system#storage",
        counts_repeats=False,
        lasting=True,
        reportable=False,
    ),
    NoticeKind("action_log_changed", NoticeSeverity.error, "system", reportable=False),
    NoticeKind(
        "action_log_entries_lost", NoticeSeverity.warning, "system", reportable=False
    ),
    NoticeKind(
        "action_log_checkpoint_missing",
        NoticeSeverity.warning,
        "system",
        reportable=False,
    ),
    # the recordings disk may belong to another installation, so its unlisted
    # recordings are neither taken back nor deleted
    NoticeKind(
        "recordings_unknown_cameras",
        NoticeSeverity.warning,
        "system",
        link="/system#storage",
        counts_repeats=False,
        lasting=True,
        reportable=False,
    ),
    # the nightly copies of the installation kit, see settings_copies.py
    NoticeKind(
        "settings_copy_old",
        NoticeSeverity.warning,
        "system",
        counts_repeats=False,
        lasting=True,
        reportable=False,
    ),
    NoticeKind(
        "settings_second_copy_old",
        NoticeSeverity.warning,
        "system",
        counts_repeats=False,
        lasting=True,
        reportable=False,
    ),
    # settings in the file that the program does not follow
    NoticeKind(
        "settings_ignored",
        NoticeSeverity.error,
        "system",
        counts_repeats=False,
        reportable=False,
    ),
    # one row per release, so muting it lasts until the next release
    NoticeKind(
        "update_available",
        NoticeSeverity.info,
        "system",
        link="https://github.com/blakeblackshear/frigate/releases/tag/v{version}",
        counts_repeats=False,
        keep_latest=1,
        reportable=False,
    ),
    # raised while analytics is off; the row keeps a dismissal across restarts
    NoticeKind(
        "analytics_prompt",
        NoticeSeverity.info,
        "system",
        link="/settings?page=systemTelemetry",
        counts_repeats=False,
        reportable=False,
    ),
)

NOTICE_KINDS: dict[str, NoticeKind] = {kind.key: kind for kind in _KINDS}

# the Health tab builds config and stream check rows in the browser, so a notice
# row of these kinds only records a mute; its other fields are placeholders
CHECK_KINDS = frozenset({"config", "stream"})


def notice_id(kind: str, scope: str | None) -> str:
    """The row id for a kind and optional scope."""
    return f"{kind}:{scope}" if scope else kind
