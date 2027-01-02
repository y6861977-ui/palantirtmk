from enum import Enum, IntEnum
from typing import TYPE_CHECKING, TypedDict

from frigate.camera import CameraMetrics
from frigate.data_processing.types import DataProcessorMetrics
from frigate.object_detection.base import ObjectDetectProcess

if TYPE_CHECKING:
    from frigate.storage import StorageMaintainer


class StatsTrackingTypes(TypedDict):
    camera_metrics: dict[str, CameraMetrics]
    embeddings_metrics: DataProcessorMetrics
    detectors: dict[str, ObjectDetectProcess]
    started: int
    latest_frigate_version: str
    last_updated: int
    processes: dict[str, int]
    storage_maintainer: "StorageMaintainer | None"


class RecordingErrorReason(IntEnum):
    """Why a camera's recordings are not reaching the archive disk.

    Stored as an int in shared camera metrics; the name is the i18n key
    suffix for the reason shown in the notice.
    """

    none = 0
    disk_full = 1
    disk_read_only = 2
    disk_missing = 3
    other = 4
    # the archive disk is gone and the system disk reserve is reached, so
    # segments are dropped to keep the database and settings working
    system_disk_reserve = 5
    # the disk does not answer: unplugged, failing or a lost network share
    disk_error = 6


class ModelStatusTypesEnum(str, Enum):
    not_downloaded = "not_downloaded"
    downloading = "downloading"
    downloaded = "downloaded"
    error = "error"
    training = "training"
    complete = "complete"
    failed = "failed"
    # training could not download the weights it starts from
    no_base_weights = "no_base_weights"


class JobStatusTypesEnum(str, Enum):
    pending = "pending"
    queued = "queued"
    running = "running"
    success = "success"
    failed = "failed"
    cancelled = "cancelled"


class TrackedObjectUpdateTypesEnum(str, Enum):
    description = "description"
    face = "face"
    lpr = "lpr"
    classification = "classification"
