"""Maintain embeddings in SQLite-vec."""

import base64
import datetime
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from peewee import DatabaseError, DoesNotExist

from frigate.comms.config_updater import ConfigSubscriber
from frigate.comms.detections_updater import (
    DetectionPublisher,
    DetectionSubscriber,
    DetectionTypeEnum,
)
from frigate.comms.embeddings_updater import (
    EmbeddingsRequestEnum,
    EmbeddingsResponder,
)
from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataSubscriber,
    EventMetadataTypeEnum,
)
from frigate.comms.events_updater import EventEndSubscriber, EventUpdateSubscriber
from frigate.comms.inter_process import InterProcessRequestor
from frigate.comms.recordings_updater import (
    RecordingsDataSubscriber,
    RecordingsDataTypeEnum,
)
from frigate.comms.review_updater import ReviewDataSubscriber
from frigate.config import FrigateConfig
from frigate.config.camera.camera import CameraTypeEnum
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.config.classification import (
    AudioTranscriptionModelEnum,
    ObjectClassificationType,
)
from frigate.data_processing.common.license_plate.model import (
    LicensePlateModelRunner,
)
from frigate.data_processing.model_feature import (
    ALL_FEATURES,
    AUDIO_TRANSCRIPTION,
    BIRD_CLASSIFICATION,
    FACE_RECOGNITION,
    LICENSE_PLATES,
    LIVE_TRANSCRIPTION,
    SEMANTIC_SEARCH,
    ModelFeature,
    resolve_feature_notices,
)
from frigate.data_processing.post.api import PostProcessorApi
from frigate.data_processing.post.audio_transcription import (
    AudioTranscriptionPostProcessor,
)
from frigate.data_processing.post.license_plate import (
    LicensePlatePostProcessor,
)
from frigate.data_processing.post.object_descriptions import ObjectDescriptionProcessor
from frigate.data_processing.post.review_descriptions import ReviewDescriptionProcessor
from frigate.data_processing.post.semantic_trigger import SemanticTriggerProcessor
from frigate.data_processing.real_time.api import RealTimeProcessorApi
from frigate.data_processing.real_time.bird import BirdRealTimeProcessor
from frigate.data_processing.real_time.custom_classification import (
    CustomObjectClassificationProcessor,
    CustomStateClassificationProcessor,
)
from frigate.data_processing.real_time.face import FaceRealTimeProcessor
from frigate.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)
from frigate.data_processing.types import DataProcessorMetrics, PostProcessDataEnum
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.detectors.detection_runners import snapshot_loaded_devices
from frigate.embeddings.types import fold_runtime_devices
from frigate.events.types import (
    EventStateEnum,
    EventTypeEnum,
    RegenerateDescriptionEnum,
)
from frigate.genai import GenAIClientManager
from frigate.models import Event, Recordings, ReviewSegment, Timeline, Trigger
from frigate.notices import raise_notice, resolve_kind
from frigate.types import TrackedObjectUpdateTypesEnum
from frigate.util.builtin import serialize
from frigate.util.file import get_event_thumbnail_bytes
from frigate.util.image import SharedMemoryFrameManager
from frigate.util.loops import LoopGuard

from .embeddings import Embeddings

logger = logging.getLogger(__name__)

MAX_THUMBNAILS = 10

# longest time to wait at the start for models that are on the disk
MODEL_START_WAIT = 10

SEMANTIC_SEARCH_TOPICS = frozenset(
    {
        EmbeddingsRequestEnum.embed_description.value,
        EmbeddingsRequestEnum.embed_thumbnail.value,
        EmbeddingsRequestEnum.generate_search.value,
        EmbeddingsRequestEnum.reindex.value,
    }
)

GENAI_UPDATE_TOPICS = frozenset(
    {
        CameraConfigUpdateEnum.add.name,
        CameraConfigUpdateEnum.objects.name,
        CameraConfigUpdateEnum.object_genai.name,
        CameraConfigUpdateEnum.review.name,
        CameraConfigUpdateEnum.review_genai.name,
    }
)


class EmbeddingMaintainer(threading.Thread):
    """Handle embedding queue and post event updates."""

    def __init__(
        self,
        config: FrigateConfig,
        metrics: DataProcessorMetrics,
        stop_event: MpEvent,
    ) -> None:
        super().__init__(name="embeddings_maintainer")
        self.config = config
        self.metrics = metrics
        self._published_devices: dict[str, str] = {}
        # None until the models of semantic search are loaded
        self.embeddings: Embeddings | None = None
        # functions whose models are still loading or cannot be loaded
        self._model_features: list[tuple[ModelFeature[Any], Callable[[Any], None]]] = []
        # config changes by topic, for functions that become ready after them
        self._enrichment_updates: dict[str, Any] = {}
        self.config_updater = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [
                CameraConfigUpdateEnum.add,
                CameraConfigUpdateEnum.remove,
                CameraConfigUpdateEnum.detect,
                CameraConfigUpdateEnum.face_recognition,
                CameraConfigUpdateEnum.ffmpeg,
                CameraConfigUpdateEnum.lpr,
                CameraConfigUpdateEnum.motion,
                CameraConfigUpdateEnum.objects,
                CameraConfigUpdateEnum.object_genai,
                CameraConfigUpdateEnum.review,
                CameraConfigUpdateEnum.review_genai,
                CameraConfigUpdateEnum.semantic_search,
                CameraConfigUpdateEnum.zones,
            ],
        )
        self.enrichment_config_subscriber = ConfigSubscriber("config/")

        # Configure Frigate DB
        db = SqliteVecQueueDatabase(
            config.database.path,
            pragmas={
                "auto_vacuum": "FULL",  # Does not defragment database
                "cache_size": -512 * 1000,  # 512MB of cache
                "synchronous": "NORMAL",  # Safe when using WAL https://www.sqlite.org/pragma.html#pragma_synchronous
            },
            timeout=max(
                60, 10 * len([c for c in config.cameras.values() if c.enabled])
            ),
            load_vec_extension=True,
        )
        models = [Event, Recordings, ReviewSegment, Timeline, Trigger]
        db.bind(models)

        self.genai_manager = GenAIClientManager(config)

        # create communication for updating event descriptions
        self.requestor = InterProcessRequestor()

        self.event_subscriber = EventUpdateSubscriber()
        self.event_end_subscriber = EventEndSubscriber()
        self.event_metadata_publisher = EventMetadataPublisher()
        self.event_metadata_subscriber = EventMetadataSubscriber(
            EventMetadataTypeEnum.regenerate_description
        )
        self.recordings_subscriber = RecordingsDataSubscriber(
            RecordingsDataTypeEnum.saved
        )
        self.review_subscriber = ReviewDataSubscriber("")
        self.detection_subscriber = DetectionSubscriber(DetectionTypeEnum.video.value)
        self.detection_publisher = DetectionPublisher(DetectionTypeEnum.all.value)
        self.embeddings_responder = EmbeddingsResponder()
        self.frame_manager = SharedMemoryFrameManager()

        self.detected_license_plates: dict[str, dict[str, Any]] = {}

        # realtime processors
        self.realtime_processors: list[RealTimeProcessorApi] = []

        for model_config in self.config.classification.custom.values():
            if not model_config.enabled:
                continue

            self.realtime_processors.append(
                CustomStateClassificationProcessor(
                    self.config, model_config, self.requestor, self.metrics
                )
                if model_config.state_config != None
                else CustomObjectClassificationProcessor(
                    self.config,
                    model_config,
                    self.event_metadata_publisher,
                    self.requestor,
                    self.metrics,
                )
            )

        # post processors
        self.post_processors: list[PostProcessorApi] = []

        # the GenAI provider needs no model on this machine
        self._transcription_enabled = any(
            c.enabled_in_config and c.audio_transcription.enabled
            for c in self.config.cameras.values()
        )
        self._local_transcription = self._transcription_enabled and isinstance(
            self.config.audio_transcription.model, AudioTranscriptionModelEnum
        )

        if self._transcription_enabled and not self._local_transcription:
            self.post_processors.append(self._build_transcription())

        self.semantic_trigger_processor: SemanticTriggerProcessor | None = None

        self._sync_genai_processors()

        self.stop_event = stop_event

        # recordings data
        self.recordings_available_through: dict[str, float] = {}

        self._start_model_features(db)

    def _open_embeddings(self, db: SqliteVecQueueDatabase) -> Embeddings | None:
        """Open the tables of semantic search, or switch it off for this run.

        Without the sqlite-vec extension an error here would end the process,
        and the watchdog would start it again and again. Faces, license plates
        and the rest do not need these tables.
        """
        if not self.config.semantic_search.enabled:
            # an unavailable smart search that was switched off since the
            # notice must not keep it for ever
            resolve_kind("smart_search_unavailable")
            return None

        try:
            db.check_vec_extension()
            embeddings = Embeddings(self.config, db, self.metrics, self.genai_manager)
        except (sqlite3.Error, DatabaseError):
            logger.exception(
                "Unable to open the tables of semantic search, it is switched off "
                "until the next start"
            )
            self.config.semantic_search.enabled = False
            raise_notice("smart_search_unavailable")
            return None

        resolve_kind("smart_search_unavailable")
        return embeddings

    def _start_model_features(self, db: SqliteVecQueueDatabase) -> None:
        """Load the models of every enabled function in the background.

        Each function is on its own: without its model it stays off, and the
        others and the requests from the web page go on.
        """
        embeddings = self._open_embeddings(db)
        if embeddings is not None:
            self._add_model_feature(
                SEMANTIC_SEARCH,
                ["jinaai"],
                lambda: self._build_semantic_search(db, embeddings),
                self._install_semantic_search,
            )

        if self.config.face_recognition.enabled:
            self._add_model_feature(
                FACE_RECOGNITION,
                ["facedet"],
                lambda: FaceRealTimeProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                ),
                lambda processor: self._install_processors([processor], []),
            )

        if self.config.classification.bird.enabled:
            self._add_model_feature(
                BIRD_CLASSIFICATION,
                ["bird"],
                lambda: BirdRealTimeProcessor(
                    self.config, self.event_metadata_publisher, self.metrics
                ),
                lambda processor: self._install_processors([processor], []),
            )

        if self.config.lpr.enabled:
            self._add_model_feature(
                LICENSE_PLATES,
                ["paddleocr-onnx", "yolov9_license_plate"],
                self._build_license_plates,
                lambda built: self._install_processors([built[0]], [built[1]]),
            )

        if self._local_transcription:
            self._add_model_feature(
                AUDIO_TRANSCRIPTION,
                ["whisper"],
                self._build_transcription,
                lambda processor: self._install_processors([], [processor]),
            )

        # the audio process takes care of its own function
        in_use = {feature.name for feature, _ in self._model_features}
        for name in ALL_FEATURES - in_use - {LIVE_TRANSCRIPTION}:
            resolve_feature_notices(name)

        for feature, _ in self._model_features:
            feature.start()

        # models that are on the disk load in seconds; the first objects are
        # worth that wait, a download is not
        deadline = time.monotonic() + MODEL_START_WAIT
        for feature, _ in self._model_features:
            feature.wait(deadline - time.monotonic())

    def _add_model_feature(
        self,
        name: str,
        folders: list[str],
        build: Callable[[], Any],
        install: Callable[[Any], None],
    ) -> None:
        self._model_features.append((ModelFeature(name, folders, build), install))

    def _poll_model_features(self) -> None:
        """Turn on the functions whose models have just been loaded."""
        for feature, install in self._model_features:
            built = feature.poll()

            if built is not None:
                install(built)
                logger.debug("%s is ready", feature.name)

    def _install_processors(
        self,
        realtime: list[RealTimeProcessorApi],
        post: list[PostProcessorApi],
    ) -> None:
        for processor in [*realtime, *post]:
            for topic, payload in self._enrichment_updates.items():
                processor.update_config(topic, payload)

        self.realtime_processors.extend(realtime)
        self.post_processors.extend(post)

    def _build_semantic_search(
        self, db: SqliteVecQueueDatabase, embeddings: Embeddings
    ) -> tuple[Embeddings, SemanticTriggerProcessor]:
        embeddings.load_models()

        try:
            # Sync semantic search triggers in db with config
            embeddings.sync_triggers()
        except Exception:
            # the search itself works without them
            logger.exception("Unable to sync the semantic search triggers")

        return embeddings, SemanticTriggerProcessor(
            db,
            self.config,
            self.requestor,
            self.event_metadata_publisher,
            self.metrics,
            embeddings,
        )

    def _install_semantic_search(
        self, built: tuple[Embeddings, SemanticTriggerProcessor]
    ) -> None:
        self.embeddings, self.semantic_trigger_processor = built
        self._install_processors([], [self.semantic_trigger_processor])

        # these exist without semantic search and use it when it is there
        for processor in self.post_processors:
            if isinstance(processor, ObjectDescriptionProcessor):
                processor.embeddings = self.embeddings
                processor.semantic_trigger_processor = self.semantic_trigger_processor
            elif isinstance(processor, AudioTranscriptionPostProcessor):
                processor.embeddings = self.embeddings

        # Check if we need to re-index events
        if self.config.semantic_search.reindex:
            self.embeddings.start_reindex()

    def _build_license_plates(
        self,
    ) -> tuple[LicensePlateRealTimeProcessor, LicensePlatePostProcessor]:
        # share the models between realtime and post processors
        model_runner = LicensePlateModelRunner(
            self.requestor,
            device=self.config.lpr.device or "CPU",
            model_size=self.config.lpr.model_size,
        )
        return LicensePlateRealTimeProcessor(
            self.config,
            self.requestor,
            self.event_metadata_publisher,
            self.metrics,
            model_runner,
            self.detected_license_plates,
        ), LicensePlatePostProcessor(
            self.config,
            self.requestor,
            self.event_metadata_publisher,
            self.metrics,
            model_runner,
            self.detected_license_plates,
        )

    def _build_transcription(self) -> AudioTranscriptionPostProcessor:
        return AudioTranscriptionPostProcessor(
            self.config,
            self.requestor,
            self.embeddings,
            self.metrics,
            self.genai_manager,
        )

    def _run_cycle(self, guard: LoopGuard) -> None:
        # one bad update must not take the process and all other updates with it
        with guard.step("poll model features"):
            self._poll_model_features()
        with guard.step("check camera config updates"):
            self._check_camera_config_updates()
        with guard.step("check enrichment config updates"):
            self._check_enrichment_config_updates()
        with guard.step("process requests"):
            self._process_requests()
        with guard.step("process updates"):
            self._process_updates()
        with guard.step("process recordings updates"):
            self._process_recordings_updates()
        with guard.step("process review updates"):
            self._process_review_updates()
        with guard.step("process frame updates"):
            self._process_frame_updates()
        with guard.step("process deferred results"):
            self._process_deferred_results()
        with guard.step("expire dedicated lpr"):
            self._expire_dedicated_lpr()
        with guard.step("process finalized"):
            self._process_finalized()
        with guard.step("process event metadata"):
            self._process_event_metadata()
        with guard.step("publish runtime devices"):
            self._publish_runtime_devices()

    def _sync_genai_processors(self) -> None:
        """Create GenAI post processors for cameras that have GenAI enabled.

        Called at startup and again after camera config updates so enabling
        GenAI on the first camera does not require a restart. Processors are
        never removed once created.

        A profile can turn GenAI on without setting enabled_in_config, so both
        flags are checked.
        """
        cameras = self.config.cameras.values()

        if any(
            c.review.genai.enabled or c.review.genai.enabled_in_config for c in cameras
        ) and not any(
            isinstance(p, ReviewDescriptionProcessor) for p in self.post_processors
        ):
            logger.debug("Initializing review description processor")
            self.post_processors.append(
                ReviewDescriptionProcessor(
                    self.config,
                    self.requestor,
                    self.metrics,
                    self.genai_manager,
                )
            )

        if any(
            c.objects.genai.enabled or c.objects.genai.enabled_in_config
            for c in cameras
        ) and not any(
            isinstance(p, ObjectDescriptionProcessor) for p in self.post_processors
        ):
            logger.debug("Initializing object description processor")
            self.post_processors.append(
                ObjectDescriptionProcessor(
                    self.config,
                    self.embeddings,
                    self.requestor,
                    self.metrics,
                    self.genai_manager,
                    self.semantic_trigger_processor,
                )
            )

    def _check_camera_config_updates(self) -> None:
        """Apply camera config updates and register newly enabled processors."""
        updated_topics = self.config_updater.check_for_updates()

        for camera in updated_topics.get("remove", []):
            self.frame_manager.close_camera(camera)

        if updated_topics.keys() & GENAI_UPDATE_TOPICS:
            self._sync_genai_processors()

    def run(self) -> None:
        """Maintain a SQLite-vec database for semantic search."""
        guard = LoopGuard(logger, self.stop_event)
        while not self.stop_event.is_set():
            self._run_cycle(guard)

        # Shutdown deferred processors
        for processor in self.realtime_processors:
            processor.shutdown()

        self.config_updater.stop()
        self.enrichment_config_subscriber.stop()
        self.event_subscriber.stop()
        self.event_end_subscriber.stop()
        self.recordings_subscriber.stop()
        self.detection_subscriber.stop()
        self.detection_publisher.stop()
        self.event_metadata_publisher.stop()
        self.event_metadata_subscriber.stop()
        self.embeddings_responder.stop()
        self.requestor.stop()
        logger.info("Exiting embeddings maintenance...")

    def _check_enrichment_config_updates(self) -> None:
        """Check for enrichment config updates and delegate to processors."""
        topic, payload = self.enrichment_config_subscriber.check_for_update()

        if topic is None:
            return

        # Custom classification add/remove requires managing the processor list
        if topic.startswith("config/classification/custom/"):
            self._handle_custom_classification_update(topic, payload)
            return

        if topic == "config/genai":
            self.config.genai = payload
            self.genai_manager.update_config(self.config)

        self._enrichment_updates[topic] = payload

        # Broadcast to all processors — each decides if the topic is relevant
        for processor in self.realtime_processors:
            processor.update_config(topic, payload)

        for processor in self.post_processors:
            processor.update_config(topic, payload)

    def _remove_custom_classification_processor(self, model_name: str) -> None:
        """Shut down and drop any running processor for a custom model."""
        remaining = []
        for processor in self.realtime_processors:
            if (
                isinstance(
                    processor,
                    (
                        CustomStateClassificationProcessor,
                        CustomObjectClassificationProcessor,
                    ),
                )
                and processor.model_config.name == model_name
            ):
                processor.shutdown()
            else:
                remaining.append(processor)
        self.realtime_processors = remaining
        self.metrics.classification_speeds.pop(model_name, None)
        self.metrics.classification_cps.pop(model_name, None)

    def _handle_custom_classification_update(
        self, topic: str, model_config: Any
    ) -> None:
        """Handle add/remove of custom classification processors."""
        model_name = topic.split("/")[-1]

        if model_config is None:
            self._remove_custom_classification_processor(model_name)
            logger.info(
                f"Successfully removed classification processor for model: {model_name}"
            )
            return

        self.config.classification.custom[model_name] = model_config

        # A disabled model must not run; tear down any existing processor and
        # do not register a new one.
        if not model_config.enabled:
            self._remove_custom_classification_processor(model_name)
            logger.info(f"Disabled classification processor for model: {model_name}")
            return

        for processor in self.realtime_processors:
            if (
                isinstance(
                    processor,
                    (
                        CustomStateClassificationProcessor,
                        CustomObjectClassificationProcessor,
                    ),
                )
                and processor.model_config.name == model_name
            ):
                processor.model_config = model_config
                logger.debug(
                    f"Updated config for classification processor: {model_name}"
                )
                return

        if model_config.state_config is not None:
            processor = CustomStateClassificationProcessor(
                self.config, model_config, self.requestor, self.metrics
            )
        else:
            processor = CustomObjectClassificationProcessor(
                self.config,
                model_config,
                self.event_metadata_publisher,
                self.requestor,
                self.metrics,
            )

        self.realtime_processors.append(processor)
        logger.info(
            f"Added classification processor for model: {model_name} (type: {type(processor).__name__})"
        )

    def _process_requests(self) -> None:
        """Process embeddings requests"""

        def _handle_request(topic: str, data: dict[str, Any]) -> str:
            try:
                # First handle the embedding-specific topics when semantic search is enabled
                if self.embeddings is None and topic in SEMANTIC_SEARCH_TOPICS:
                    # off, or still without its models; answer at once
                    logger.debug("Semantic search is not ready for %s", topic)
                    return None

                if self.embeddings is not None:
                    if topic == EmbeddingsRequestEnum.embed_description.value:
                        return serialize(
                            self.embeddings.embed_description(
                                data["id"], data["description"]
                            ),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.embed_thumbnail.value:
                        thumbnail = base64.b64decode(data["thumbnail"])
                        return serialize(
                            self.embeddings.embed_thumbnail(data["id"], thumbnail),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.generate_search.value:
                        return serialize(
                            self.embeddings.embed_description("", data, upsert=False),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.reindex.value:
                        response = self.embeddings.start_reindex()
                        return "started" if response else "in_progress"

                processors = [self.realtime_processors, self.post_processors]
                for processor_list in processors:
                    for processor in processor_list:
                        resp = processor.handle_request(topic, data)
                        if resp is not None:
                            return resp

                logger.error(f"No processor handled the topic {topic}")
                return None
            except Exception as e:
                logger.exception(f"Unable to handle embeddings request {e}")

        self.embeddings_responder.check_for_request(
            _handle_request, (self.event_subscriber, self.detection_subscriber)
        )

    def _process_updates(self) -> None:
        """Process event updates"""
        update = self.event_subscriber.check_for_update()

        if update is None:
            return

        source_type, event_type, camera, frame_name, data, frame_time = update

        logger.debug(
            f"Received update - source_type: {source_type}, camera: {camera}, data label: {data.get('label') if data else 'None'}"
        )

        if not camera or source_type != EventTypeEnum.tracked_object:
            logger.debug(
                f"Skipping update - camera: {camera}, source_type: {source_type}"
            )
            return

        if self.embeddings is not None:
            self.embeddings.update_stats()

        camera_config = self.config.cameras.get(camera)
        if camera_config is None:
            return

        # no need to process updated objects if no processors are active
        if len(self.realtime_processors) == 0 and len(self.post_processors) == 0:
            logger.debug(
                f"No processors active - realtime: {len(self.realtime_processors)}, post: {len(self.post_processors)}"
            )
            return

        # Create our own thumbnail based on the bounding box and the frame time
        yuv_frame = self.frame_manager.get(
            frame_name, camera_config.frame_shape_yuv, frame_time
        )

        if yuv_frame is None:
            logger.debug(
                "Unable to process object update because frame is unavailable."
            )
            return

        logger.debug(
            f"Processing {len(self.realtime_processors)} realtime processors for object {data.get('id')} (label: {data.get('label')})"
        )
        for processor in self.realtime_processors:
            logger.debug(f"Calling process_frame on {processor.__class__.__name__}")
            processor.process_frame(data, yuv_frame)

        for processor in self.post_processors:
            if isinstance(processor, ObjectDescriptionProcessor):
                # skip end events — _process_finalized handles them via event_end_subscriber.
                # processing them here can re-create tracked_events entries after cleanup
                # when the event_subscriber queue is backlogged behind event_end_subscriber.
                if event_type == EventStateEnum.end:
                    continue

                processor.process_data(
                    {
                        "camera": camera,
                        "data": data,
                        "state": "update",
                        "yuv_frame": yuv_frame,
                    },
                    PostProcessDataEnum.tracked_object,
                )

    def _process_finalized(self) -> None:
        """Process the end of an event."""
        while True:
            ended = self.event_end_subscriber.check_for_update()

            if ended == None:
                break

            event_id, camera, updated_db = ended

            # expire in realtime processors
            for processor in self.realtime_processors:
                processor.expire_object(event_id, camera)

            thumbnail: bytes | None = None

            if updated_db:
                try:
                    event: Event = Event.get(Event.id == event_id)
                except DoesNotExist:
                    for processor in self.post_processors:
                        if isinstance(processor, ObjectDescriptionProcessor):
                            processor.cleanup_event(event_id)
                    continue

                # Skip the event if not an object
                if event.data.get("type") != "object":
                    for processor in self.post_processors:
                        if isinstance(processor, ObjectDescriptionProcessor):
                            processor.cleanup_event(event_id)
                    continue

                # Extract valid thumbnail
                thumbnail = get_event_thumbnail_bytes(event)

                # Embed the thumbnail
                self._embed_thumbnail(event_id, thumbnail)

            # every post processor below reads config.cameras[camera], but
            # tracked_events still has to be released or the thumbnails held
            # for this event leak, same as the two exits above
            if camera not in self.config.cameras:
                logger.debug("Skipping post processing for removed camera %s", camera)

                for processor in self.post_processors:
                    if isinstance(processor, ObjectDescriptionProcessor):
                        processor.cleanup_event(event_id)

                continue

            # call any defined post processors
            for processor in self.post_processors:
                if isinstance(processor, LicensePlatePostProcessor):
                    recordings_available = self.recordings_available_through.get(camera)
                    if (
                        recordings_available is not None
                        and event_id in self.detected_license_plates
                        and self.config.cameras[camera].type != "lpr"
                    ):
                        processor.process_data(
                            {
                                "event_id": event_id,
                                "camera": camera,
                                "recordings_available": self.recordings_available_through[
                                    camera
                                ],
                                "obj_data": self.detected_license_plates[event_id][
                                    "obj_data"
                                ],
                            },
                            PostProcessDataEnum.recording,
                        )
                elif isinstance(processor, AudioTranscriptionPostProcessor):
                    continue
                elif isinstance(processor, SemanticTriggerProcessor):
                    processor.process_data(
                        {"event_id": event_id, "camera": camera, "type": "image"},
                        PostProcessDataEnum.tracked_object,
                    )
                elif isinstance(processor, ObjectDescriptionProcessor):
                    if not updated_db:
                        # Still need to cleanup tracked events even if not processing
                        processor.cleanup_event(event_id)
                        continue

                    processor.process_data(
                        {
                            "event": event,
                            "camera": camera,
                            "state": "finalize",
                            "thumbnail": thumbnail,
                        },
                        PostProcessDataEnum.tracked_object,
                    )
                else:
                    processor.process_data(
                        {"event_id": event_id, "camera": camera},
                        PostProcessDataEnum.tracked_object,
                    )

    def _expire_dedicated_lpr(self) -> None:
        """Remove plates not seen for longer than expiration timeout for dedicated lpr cameras."""
        now = datetime.datetime.now().timestamp()

        to_remove = []

        for id, data in self.detected_license_plates.items():
            camera_config = self.config.cameras.get(data["camera"])

            if camera_config is None:
                # camera was removed, drop the entry rather than expiring it
                to_remove.append(id)
                continue

            last_seen = data.get("last_seen", 0)
            if not last_seen:
                continue

            if now - last_seen > camera_config.lpr.expire_time:
                to_remove.append(id)
        for id in to_remove:
            self.event_metadata_publisher.publish(
                (id, now),
                EventMetadataTypeEnum.manual_event_end.value,
            )
            self.detected_license_plates.pop(id)

    def _process_recordings_updates(self) -> None:
        """Process recordings updates."""
        while True:
            update = self.recordings_subscriber.check_for_update()

            if not update:
                break

            (raw_topic, payload) = update

            if not raw_topic or not payload:
                break

            topic = str(raw_topic)

            if topic.endswith(RecordingsDataTypeEnum.saved.value):
                camera, _stream_type, recordings_available_through_timestamp, _ = (
                    payload
                )

                self.recordings_available_through[camera] = (
                    recordings_available_through_timestamp
                )

                logger.debug(
                    f"{camera} now has recordings available through {recordings_available_through_timestamp}"
                )

    def _process_review_updates(self) -> None:
        """Process review updates."""
        while True:
            review_updates = self.review_subscriber.check_for_update()

            if review_updates == None:
                break

            for processor in self.post_processors:
                if isinstance(processor, ReviewDescriptionProcessor):
                    processor.process_data(review_updates, PostProcessDataEnum.review)

    def _publish_runtime_devices(self) -> None:
        """Push each enrichment's loaded device to the shared metrics dict.

        Runs every loop iteration, so only changed entries cross the manager
        boundary.
        """
        for enrichment, device in fold_runtime_devices(
            snapshot_loaded_devices()
        ).items():
            if self._published_devices.get(enrichment) != device:
                self.metrics.runtime_devices[enrichment] = device
                self._published_devices[enrichment] = device

    def _process_event_metadata(self):
        # Check for regenerate description requests
        (topic, payload) = self.event_metadata_subscriber.check_for_update()

        if topic is None:
            return

        event_id, source, force = payload

        if event_id:
            for processor in self.post_processors:
                if isinstance(processor, ObjectDescriptionProcessor):
                    processor.handle_request(
                        "regenerate_description",
                        {
                            "event_id": event_id,
                            "source": RegenerateDescriptionEnum(source),
                            "force": force,
                        },
                    )

    def _process_frame_updates(self) -> None:
        """Process event updates"""
        (topic, data) = self.detection_subscriber.check_for_update()

        if topic is None:
            return

        camera, frame_name, frame_time, _, motion_boxes, _ = data

        if not camera or camera not in self.config.cameras:
            return

        camera_config = self.config.cameras.get(camera)
        if camera_config is None:
            return

        dedicated_lpr_enabled = (
            camera_config.type == CameraTypeEnum.lpr
            and "license_plate" not in camera_config.objects.track
        )

        has_enabled_custom_state = any(
            c.enabled and c.state_config and camera in c.state_config.cameras
            for c in self.config.classification.custom.values()
        )

        if not dedicated_lpr_enabled and not has_enabled_custom_state:
            # no active features that use this data
            return

        yuv_frame = self.frame_manager.get(
            frame_name, camera_config.frame_shape_yuv, frame_time
        )

        if yuv_frame is None:
            logger.debug(
                "Unable to process dedicated LPR update because frame is unavailable."
            )
            return

        for processor in self.realtime_processors:
            if (
                dedicated_lpr_enabled
                and len(motion_boxes) > 0
                and isinstance(processor, LicensePlateRealTimeProcessor)
            ):
                processor.process_frame(camera, yuv_frame, True)

            if isinstance(processor, CustomStateClassificationProcessor):
                processor.process_frame(
                    {"camera": camera, "motion": motion_boxes}, yuv_frame
                )

    def _process_deferred_results(self) -> None:
        """Drain results from deferred processors and perform IPC side-effects."""
        for processor in self.realtime_processors:
            results = processor.drain_results()

            for result in results:
                if result.get("type") != "classification":
                    continue

                if result["processor"] == "state":
                    self.requestor.send_data(
                        f"{result['camera']}/classification/{result['model_name']}",
                        result["state"],
                    )

                    # the first state verified after startup is not a change
                    if result["previous_state"] is not None:
                        self.detection_publisher.publish(
                            (
                                result["camera"],
                                {
                                    "model": result["model_name"],
                                    "from": result["previous_state"],
                                    "to": result["state"],
                                    "timestamp": result["timestamp"],
                                },
                            ),
                            DetectionTypeEnum.classification_state.value,
                        )
                elif result["processor"] == "object":
                    object_id = result["object_id"]
                    camera = result["camera"]
                    timestamp = result["timestamp"]
                    model_name = result["model_name"]
                    label = result["label"]
                    score = result["score"]
                    classification_type = result["classification_type"]

                    if classification_type == ObjectClassificationType.sub_label:
                        self.event_metadata_publisher.publish(
                            (object_id, label, score),
                            EventMetadataTypeEnum.sub_label,
                        )
                        self.requestor.send_data(
                            "tracked_object_update",
                            json.dumps(
                                {
                                    "type": TrackedObjectUpdateTypesEnum.classification,
                                    "id": object_id,
                                    "camera": camera,
                                    "timestamp": timestamp,
                                    "model": model_name,
                                    "sub_label": label,
                                    "score": score,
                                }
                            ),
                        )
                    elif classification_type == ObjectClassificationType.attribute:
                        self.event_metadata_publisher.publish(
                            (object_id, model_name, label, score),
                            EventMetadataTypeEnum.attribute.value,
                        )
                        self.requestor.send_data(
                            "tracked_object_update",
                            json.dumps(
                                {
                                    "type": TrackedObjectUpdateTypesEnum.classification,
                                    "id": object_id,
                                    "camera": camera,
                                    "timestamp": timestamp,
                                    "model": model_name,
                                    "attribute": label,
                                    "score": score,
                                }
                            ),
                        )

    def _embed_thumbnail(self, event_id: str, thumbnail: bytes | None) -> None:
        """Embed the thumbnail for an event, if it has a usable one."""
        if self.embeddings is None or thumbnail is None:
            return

        try:
            self.embeddings.embed_thumbnail(event_id, thumbnail)
        except ValueError:
            logger.warning(f"Failed to embed thumbnail for event {event_id}")
