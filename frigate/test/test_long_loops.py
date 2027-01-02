"""One bad step must not end a loop that runs as long as Frigate does."""

import asyncio
import itertools
import logging
import multiprocessing as mp
import os
import queue
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import zmq

import frigate.log
from frigate.camera.maintainer import CameraMaintainer
from frigate.comms.inter_process import InterProcessCommunicator
from frigate.comms.mqtt import MqttClient, QueuedPublish
from frigate.comms.webpush import WebPushClient
from frigate.config import FrigateConfig
from frigate.const import STREAM_TYPE_MAIN, STREAM_TYPE_SUB
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.events.audio import AudioEventMaintainer, AudioProcessor
from frigate.events.maintainer import EventProcessor
from frigate.events.types import EventStateEnum, EventTypeEnum
from frigate.ptz.autotrack import PtzAutoTracker
from frigate.review.maintainer import ReviewSegmentMaintainer
from frigate.stats.emitter import StatsEmitter
from frigate.storage import MAINTENANCE_INTERVAL, StorageMaintainer
from frigate.test.test_camera_watchdog import build_watchdog
from frigate.timeline import TimelineProcessor
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.util import loops
from frigate.util.loops import LoopGuard
from frigate.util.process import FrigateProcess
from frigate.video.detect import CameraTracker
from frigate.watchdog import FrigateWatchdog

logger = logging.getLogger(__name__)


class Stop(threading.Event):
    """A stop event that is set after a number of waits, without waiting."""

    def __init__(self, passes: int = 1000) -> None:
        super().__init__()
        self.passes = passes

    def wait(self, timeout: float | None = None) -> bool:
        self.passes -= 1
        if self.passes < 0:
            self.set()
        return self.is_set()


def bare(cls: type, **attributes: Any) -> Any:
    """Build an object with these attributes only, bypassing __init__."""
    item = cls.__new__(cls)
    if issubclass(cls, threading.Thread):
        threading.Thread.__init__(item, daemon=True)
    for name, value in attributes.items():
        setattr(item, name, value)
    return item


class LoopTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.stop = Stop()
        self.calls: list[Any] = []
        # a loop that goes on for ever is a failure and not a hanging test run
        timer = threading.Timer(20, self.stop.set)
        timer.daemon = True
        timer.start()
        self.addCleanup(timer.cancel)

    def feed(self, *items: Any, empty: Any = None) -> Any:
        """Return a function that gives the items one by one, then stops."""
        left = list(items)

        def take(*_: Any, **__: Any) -> Any:
            if left:
                return left.pop(0)
            self.stop.set()
            if isinstance(empty, type):
                raise empty
            return empty

        return take

    def fail_on(self, bad: Any) -> Any:
        """Return a function that notes its first argument and fails on one."""

        def call(value: Any = None, *_: Any, **__: Any) -> None:
            self.calls.append(value)
            if value == bad:
                raise RuntimeError("a bad one")

        return call


class TestLoopGuard(unittest.TestCase):
    def test_an_error_is_logged_and_ends_only_the_step(self) -> None:
        guard = LoopGuard(logger, threading.Event())
        done = []
        with self.assertLogs(logger, "ERROR") as logs:
            for number in range(3):
                with guard.step("counting"):
                    if number == 1:
                        raise ValueError("one")
                    done.append(number)
        self.assertEqual(done, [0, 2])
        self.assertIn("counting", logs.output[0])
        self.assertIn("ValueError: one", logs.output[0])

    def test_the_same_error_is_logged_once_a_minute(self) -> None:
        guard = LoopGuard(logger, Stop())
        with (
            patch.object(loops.time, "monotonic") as clock,
            self.assertLogs(logger, "ERROR") as logs,
        ):
            for second in range(0, 90, 10):
                clock.return_value = float(second)
                with guard.step("counting"):
                    raise ValueError
            with guard.step("counting"):
                raise KeyError
        self.assertEqual(len(logs.output), 3)
        self.assertIn("failures: 1)", logs.output[0])
        self.assertIn("failures: 6)", logs.output[1])
        self.assertIn("KeyError", logs.output[2])

    def test_it_does_not_hold_back_an_exit(self) -> None:
        guard = LoopGuard(logger, threading.Event())
        with self.assertRaises(SystemExit), guard.step("exit"):
            raise SystemExit(1)


class TestMessageLoops(LoopTestCase):
    def test_embeddings(self) -> None:
        maintainer = bare(
            EmbeddingMaintainer, stop_event=self.stop, realtime_processors=[]
        )
        steps = (
            "_poll_model_features",
            "_check_camera_config_updates",
            "_check_enrichment_config_updates",
            "_process_requests",
            "_process_updates",
            "_process_recordings_updates",
            "_process_review_updates",
            "_process_frame_updates",
            "_process_deferred_results",
            "_expire_dedicated_lpr",
            "_process_finalized",
            "_process_event_metadata",
            "_publish_runtime_devices",
        )
        for name in steps:
            setattr(maintainer, name, MagicMock(side_effect=RuntimeError(name)))
        maintainer._publish_runtime_devices.side_effect = self.feed(1, 2)
        for name in (
            "config_updater",
            "enrichment_config_subscriber",
            "event_subscriber",
            "event_end_subscriber",
            "recordings_subscriber",
            "detection_subscriber",
            "detection_publisher",
            "event_metadata_publisher",
            "event_metadata_subscriber",
            "embeddings_responder",
            "requestor",
        ):
            setattr(maintainer, name, MagicMock())

        with self.assertLogs("frigate.embeddings.maintainer", "ERROR") as logs:
            maintainer.run()

        for name in steps:
            self.assertEqual(getattr(maintainer, name).call_count, 3, name)
        # each step reports its own error, once
        self.assertEqual(len(logs.output), len(steps) - 1)

    def test_review(self) -> None:
        maintainer = bare(
            ReviewSegmentMaintainer,
            stop_event=self.stop,
            config=SimpleNamespace(cameras={}),
            config_subscriber=MagicMock(),
            detection_subscriber=MagicMock(),
            requestor=MagicMock(),
            forcibly_end_segment=self.fail_on("bad"),
        )
        maintainer.config_subscriber.check_for_updates.side_effect = [
            {"record": ["bad"]},
            {"record": ["good"]},
            {},
        ]
        maintainer.detection_subscriber.check_for_update.side_effect = self.feed(
            ("video", ("too", "short")), empty=None
        )

        with self.assertLogs("frigate.review.maintainer", "ERROR") as logs:
            maintainer.run()

        self.assertEqual(self.calls, ["bad", "good"])
        self.assertEqual(len(logs.output), 2)
        maintainer.detection_subscriber.stop.assert_called_once()

    def test_events(self) -> None:
        def update(event_id: str) -> tuple:
            data = {"id": event_id}
            return (EventTypeEnum.api, EventStateEnum.start, "cam", "", data, 0)

        processor = bare(
            EventProcessor,
            stop_event=self.stop,
            timeline_queue=MagicMock(),
            events_in_process={},
            event_receiver=MagicMock(),
            event_end_publisher=MagicMock(),
            handle_external_detection=lambda _, data: self.fail_on("bad")(data["id"]),
            held_writes=MagicMock(),
        )
        processor.event_receiver.check_for_update.side_effect = self.feed(
            update("bad"), update("good")
        )

        with (
            patch("frigate.events.maintainer.Event") as event,
            self.assertLogs("frigate.events.maintainer", "ERROR") as logs,
        ):
            event.update.side_effect = RuntimeError("the database is locked")
            processor.run()

        self.assertEqual(self.calls, ["bad", "good"])
        self.assertEqual(len(logs.output), 2)
        processor.event_receiver.stop.assert_called_once()

    def test_timeline(self) -> None:
        processor = bare(
            TimelineProcessor,
            stop_event=self.stop,
            queue=MagicMock(),
            handle_api_entry=self.fail_on("bad"),
            held_writes=MagicMock(),
        )
        processor.queue.get.side_effect = self.feed(
            ("bad", EventTypeEnum.api, "start", {}, {}),
            ("good", EventTypeEnum.api, "start", {}, {}),
            empty=queue.Empty,
        )

        with self.assertLogs("frigate.timeline", "ERROR"):
            processor.run()

        self.assertEqual(self.calls, ["bad", "good"])

    def test_object_processing(self) -> None:
        states = {name: MagicMock() for name in ("bad", "good")}
        for state in states.values():
            state.tracked_objects = {}
        states["bad"].update.side_effect = RuntimeError("a bad frame")
        cameras = {
            name: SimpleNamespace(enabled=True, enabled_in_config=True)
            for name in states
        }
        processor = bare(
            TrackedObjectProcessor,
            stop_event=self.stop,
            config=SimpleNamespace(cameras=cameras),
            camera_states=states,
            tracked_objects_queue=MagicMock(),
            update_mqtt_motion=MagicMock(),
            set_sub_label=self.fail_on("bad"),
        )
        for name in (
            "camera_config_subscriber",
            "sub_label_subscriber",
            "event_end_subscriber",
            "detection_publisher",
            "event_sender",
            "requestor",
        ):
            setattr(processor, name, MagicMock())
        processor.camera_config_subscriber.check_for_updates.side_effect = lambda: (
            {} if self.calls else self.fail_on("config")("config")
        )
        labels = [("sub_label", ("bad", "x", 1)), ("sub_label", ("good", "x", 1))]
        processor.sub_label_subscriber.check_for_update.side_effect = lambda timeout: (
            labels.pop(0) if labels else None
        )
        processor.event_end_subscriber.check_for_update.return_value = None
        processor.tracked_objects_queue.get.side_effect = self.feed(
            ("bad", "bad_1", 1.0, {}, [], []),
            ("good", "good_1", 1.0, {}, [], []),
            empty=queue.Empty,
        )

        with self.assertLogs("frigate.track.object_processing", "ERROR") as logs:
            processor.run()

        self.assertEqual(self.calls, ["config", "bad", "good"])
        self.assertEqual(len(logs.output), 3)
        processor.detection_publisher.publish.assert_called_once()
        states["good"].shutdown.assert_called_once()

    def test_camera_moves(self) -> None:
        async def run() -> None:
            moves: asyncio.Queue = asyncio.Queue()
            for move in ("not a move", (2.0, 0.1, 0.0, 0)):
                moves.put_nowait(move)

            async def move_relative(*args: Any) -> None:
                self.calls.append(args[1])
                self.stop.set()

            async def still(*_: Any) -> None:
                pass

            tracker = bare(
                PtzAutoTracker,
                stop_event=self.stop,
                move_queues={"cam": moves},
                move_queue_locks={"cam": asyncio.Lock()},
                ptz_metrics={"cam": MagicMock()},
                config=SimpleNamespace(cameras={"cam": MagicMock()}),
                onvif=SimpleNamespace(_move_relative=move_relative),
                _wait_until_stopped=still,
                intercept={"cam": None},
                move_metrics={"cam": []},
            )
            with patch(
                "frigate.ptz.autotrack.ptz_moving_at_frame_time", return_value=False
            ):
                await asyncio.wait_for(tracker._process_move_queue("cam"), 10)

        with self.assertLogs("frigate.ptz.autotrack", "ERROR"):
            asyncio.run(run())
        self.assertEqual(self.calls, [0.1])


class TestPeriodicLoops(LoopTestCase):
    def test_camera_maintainer_starts_the_other_cameras(self) -> None:
        self.stop.passes = 20
        prefix = "_CameraMaintainer__"
        cameras = ("bad", "good")
        maintainer = bare(
            CameraMaintainer,
            stop_event=self.stop,
            config=SimpleNamespace(cameras={name: name for name in cameras}),
            camera_stop_events={name: threading.Event() for name in cameras},
            camera_processes=dict.fromkeys(cameras),
            capture_processes=dict.fromkeys(cameras),
            update_subscriber=MagicMock(),
            frame_manager=MagicMock(),
        )
        maintainer.update_subscriber.check_for_updates.side_effect = RuntimeError
        for name in (
            "init_historical_regions",
            "start_camera_processor",
            "start_camera_capture",
            "stop_camera_process",
            "stop_camera_capture_process",
        ):
            setattr(maintainer, prefix + name, MagicMock(side_effect=RuntimeError))

        with self.assertLogs("frigate.camera.maintainer", "ERROR"):
            maintainer.run()

        for name in (
            "start_camera_processor",
            "start_camera_capture",
            "stop_camera_process",
            "stop_camera_capture_process",
        ):
            called = getattr(maintainer, prefix + name).call_args_list
            self.assertEqual([call.args[0] for call in called], list(cameras), name)
        self.assertGreater(maintainer.update_subscriber.check_for_updates.call_count, 1)
        maintainer.frame_manager.cleanup.assert_called_once()

    def test_autotracker_goes_on_with_the_next_camera(self) -> None:
        self.stop.passes = 4
        camera = MagicMock(enabled=True)
        tracker = bare(
            PtzAutoTracker,
            stop_event=self.stop,
            config=SimpleNamespace(cameras={"bad": camera, "good": camera}),
            config_subscriber=MagicMock(),
            onvif=MagicMock(),
            camera_maintenance=self.fail_on("bad"),
        )
        with (
            patch("frigate.ptz.autotrack.asyncio.run_coroutine_threadsafe"),
            self.assertLogs("frigate.ptz.autotrack", "ERROR"),
        ):
            tracker.run()
        self.assertEqual(self.calls[:4], ["bad", "good", "bad", "good"])

    def test_stats(self) -> None:
        self.stop.passes = 6
        emitter = bare(
            StatsEmitter,
            stop_event=self.stop,
            config=MagicMock(),
            stats_tracking={},
            snapshot_lock=threading.Lock(),
            hardware_stats=MagicMock(),
            requestor=MagicMock(),
            stats_history=[],
            _check_update_notice=MagicMock(side_effect=RuntimeError),
            _update_notices=MagicMock(),
        )
        emitter.config.mqtt.stats_interval = 60
        with (
            patch("frigate.stats.emitter.time.sleep"),
            patch("frigate.stats.emitter.flush_notices"),
            patch(
                "frigate.stats.emitter.stats_snapshot",
                side_effect=[RuntimeError("no stats"), {}, {}, {}, {}, {}],
            ),
            self.assertLogs("frigate.stats.emitter", "ERROR") as logs,
        ):
            emitter.run()
        self.assertEqual(len(logs.output), 2)
        self.assertGreater(len(emitter.stats_history), 0)

    def test_suspended_notifications(self) -> None:
        self.stop.passes = 6
        client = bare(
            WebPushClient,
            stop_event=self.stop,
            _clear_expired_suspensions=MagicMock(side_effect=RuntimeError),
        )
        with self.assertLogs("frigate.comms.webpush", "ERROR"):
            client._process_suspensions()
        self.assertGreater(client._clear_expired_suspensions.call_count, 1)

    def test_storage_tries_again_after_the_interval(self) -> None:
        clock = [0.0]

        class Clock(Stop):
            def wait(self, timeout: float | None = None) -> bool:
                clock[0] += timeout or 0
                return clock[0] > 3 * MAINTENANCE_INTERVAL

        def maintain() -> None:
            self.calls.append(clock[0])
            raise RuntimeError("the maintenance failed")

        storage = bare(
            StorageMaintainer,
            stop_event=Clock(),
            config=SimpleNamespace(safe_mode=False),
            config_subscriber=MagicMock(),
            calculate_camera_bandwidth=MagicMock(side_effect=RuntimeError),
            early_cleanups=[],
            early_cleanups_paused=False,
            _is_nearly_full=lambda: False,
            _check_settings_disk=lambda: None,
            _maintain_once=maintain,
        )
        with (
            patch("frigate.storage.time.monotonic", lambda: clock[0]),
            patch("frigate.storage.notices"),
            self.assertLogs("frigate.storage", "ERROR"),
        ):
            storage.run()
        # and not at each check of the free space, every few seconds
        self.assertIn(len(self.calls), (2, 3))


class TestCommunication(LoopTestCase):
    def test_ipc_answers_whatever_comes(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        address = f"ipc://{os.path.join(folder.name, 'comms')}"
        with patch("frigate.comms.inter_process.SOCKET_REP_REQ", address):
            communicator = InterProcessCommunicator()
        self.addCleanup(communicator.stop)
        communicator.subscribe(
            lambda topic, value: {object()} if topic == "set" else value
        )
        communicator.start()

        context = zmq.Context()
        self.addCleanup(context.destroy, linger=0)
        socket = context.socket(zmq.REQ)
        socket.setsockopt(zmq.RCVTIMEO, 5000)
        socket.connect(address)
        with self.assertLogs("frigate.comms.inter_process", "WARNING"):
            # not JSON, not a pair, not a list, an answer that is not JSON
            for message in (b"\xff{", b"[1, 2, 3]", b"{}", b'["set", 1]'):
                socket.send(message)
                self.assertEqual(socket.recv_json(), [], message)
        socket.send_json(("echo", {"a": 1}))
        self.assertEqual(socket.recv_json(), {"a": 1})

    def test_mqtt_drops_only_the_message_it_does_not_accept(self) -> None:
        done = threading.Event()
        client = bare(
            MqttClient,
            client=MagicMock(),
            config=MagicMock(),
            _schedule_reconnect=MagicMock(),
            _buffer_undelivered=MagicMock(),
        )
        client.client.publish.side_effect = ValueError("Invalid topic.")
        with self.assertLogs("frigate.comms.mqtt", "ERROR"):
            client._publish_direct(QueuedPublish("frigate/a+b", "1", False, done))
        self.assertTrue(done.is_set())
        client._schedule_reconnect.assert_not_called()
        client._buffer_undelivered.assert_not_called()


class TestCameraProcesses(LoopTestCase):
    def test_a_bad_frame_does_not_end_the_detection_of_a_camera(self) -> None:
        tracker = bare(
            CameraTracker,
            log_config=None,
            config=MagicMock(),
            model_config=MagicMock(),
            labelmap={},
            detection_queue=MagicMock(),
            detected_objects_queue=MagicMock(),
            camera_metrics=MagicMock(),
            ptz_metrics=MagicMock(),
            region_grid=[],
            stop_event=self.stop,
            pre_run_setup=MagicMock(),
        )
        tracker.camera_metrics.frame_queue.empty.return_value = True
        module = "frigate.video.detect."
        with (
            patch(module + "process_frames") as process_frames,
            patch(module + "subscribe_to_updates") as subscribe,
            patch(module + "ImprovedMotionDetector"),
            patch(module + "RemoteObjectDetector"),
            patch(module + "NorfairTracker"),
            patch(module + "SharedMemoryFrameManager"),
            patch(module + "InterProcessRequestor"),
            patch(module + "cv2.setNumThreads"),
            self.assertLogs("frigate.video.detect", "ERROR"),
        ):
            process_frames.side_effect = self._frames(process_frames)
            tracker.run()

        self.assertEqual(process_frames.call_count, 3)
        subscribe.assert_called_once()

    def _frames(self, process_frames: MagicMock) -> Any:
        def run(*_: Any, **__: Any) -> None:
            if process_frames.call_count < 3:
                raise RuntimeError("a bad frame")
            self.stop.set()

        return run

    def _run_watchdog(self, starts: Any, clock: Any, ticks: int) -> Any:
        watchdog = build_watchdog()
        self.stop.passes = ticks
        watchdog.stop_event = self.stop
        watchdog.segment_subscriber.check_for_update.return_value = (None, None)
        watchdog.camera_fps.value = 0
        watchdog.detection_frame.value = 0
        watchdog._no_frames_received = MagicMock(return_value=False)
        watchdog._check_config_updates = MagicMock(return_value={})
        with (
            patch("frigate.video.ffmpeg.start_or_restart_ffmpeg", side_effect=starts),
            patch("frigate.video.ffmpeg.stop_ffmpeg"),
            patch("frigate.video.ffmpeg.CameraCaptureRunner"),
            patch("frigate.video.ffmpeg.LogPipe"),
            patch("frigate.video.ffmpeg.time") as mock_time,
            self.assertLogs("watchdog.front_door", "ERROR"),
        ):
            mock_time.monotonic.side_effect = clock
            watchdog.run()
        return watchdog

    def test_a_failed_start_of_ffmpeg_is_repeated(self) -> None:
        started: list[MagicMock] = []
        attempts = iter([True, False])
        now = iter(range(0, 10**6, 20))

        def start(*_: Any, **__: Any) -> MagicMock:
            # the first process starts, and the second one does not
            if not next(attempts, True):
                raise OSError("no memory")
            process = MagicMock()
            process.poll.return_value = None
            started.append(process)
            return process

        watchdog = self._run_watchdog(start, lambda: next(now), ticks=6)

        self.assertFalse(watchdog.start_incomplete)
        # the one that ran alone, and both of the complete start
        self.assertEqual(len(started), 3)
        self.assertTrue(all(process.terminate.called for process in started))

    def test_an_error_does_not_end_the_watch_over_a_camera(self) -> None:
        now = iter(range(0, 10**6, 20))
        failures = iter([True])

        def clock() -> int:
            return next(now)

        with patch(
            "frigate.video.ffmpeg.CameraWatchdog._recorded_streams",
            side_effect=lambda roles: [] if not next(failures, False) else 1 // 0,
        ) as recorded_streams:
            self._run_watchdog(lambda *_, **__: MagicMock(), clock, ticks=8)
        self.assertGreater(recorded_streams.call_count, 2)

    def test_audio_of_a_camera(self) -> None:
        camera = MagicMock(enabled=True)
        camera.name = "cam"
        maintainer = bare(
            AudioEventMaintainer,
            stop_event=self.stop,
            camera_stop_event=threading.Event(),
            camera_config=camera,
            logger=logger,
            config_subscriber=MagicMock(),
            was_enabled=True,
            was_audio_enabled=camera.audio.enabled,
            start_or_restart_ffmpeg=MagicMock(side_effect=OSError("no memory")),
            read_audio=MagicMock(side_effect=[RuntimeError, None, None]),
            audio_listener=None,
            transcription_thread=None,
            logpipe=MagicMock(),
            requestor=MagicMock(),
            detection_publisher=MagicMock(),
        )
        maintainer.config_subscriber.check_for_updates.side_effect = self.feed(
            {}, {}, empty={}
        )
        with self.assertLogs(logger, "ERROR") as logs:
            maintainer.run()
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(maintainer.read_audio.call_count, 3)

    def test_audio_starts_for_the_other_cameras(self) -> None:
        self.stop.passes = 5
        cameras = {name: SimpleNamespace(name=name) for name in ("bad", "good")}
        for camera in cameras.values():
            camera.enabled_in_config = False
        processor = bare(
            AudioProcessor,
            config=MagicMock(cameras=cameras),
            stop_event=self.stop,
            logger=logger,
            pre_run_setup=MagicMock(),
            _popen=None,
            spawn_if_needed=lambda camera: self.fail_on("bad")(camera.name),
        )
        self.addCleanup(
            setattr, threading.current_thread(), "name", threading.current_thread().name
        )
        with (
            patch("frigate.events.audio.CameraConfigUpdateSubscriber"),
            patch("frigate.events.audio.resolve_feature_notices"),
            patch.object(AudioProcessor, "pid", 1),
            self.assertLogs(logger, "ERROR"),
        ):
            processor.run()
        self.assertEqual(self.calls[:4], ["bad", "good", "bad", "good"])


class TickingStop(threading.Event):
    """A stop event that stops after a number of 1 s loop waits.

    The short waits of a LoopGuard pause pass through, so the number of ticks
    is exact however many errors happen in between.
    """

    def __init__(self, ticks: int, on_tick: dict[int, Any] | None = None) -> None:
        super().__init__()
        self.left = ticks
        self.tick = 0
        self.on_tick = on_tick or {}

    def wait(self, timeout: float | None = None) -> bool:
        if timeout is not None and timeout >= 1 and not self.is_set():
            self.tick += 1
            action = self.on_tick.get(self.tick)
            if action is not None:
                action()
            self.left -= 1
            if self.left <= 0:
                self.set()
        return self.is_set()


class TestWatchdogFailedStarts(LoopTestCase):
    """The state of a camera must stay visible while its start keeps failing."""

    def _run(
        self,
        ticks: int,
        starts: Any,
        camera_enabled: bool = True,
        on_tick: dict[int, Any] | None = None,
        configure: Any = None,
    ) -> Any:
        watchdog = build_watchdog()
        self.stop = TickingStop(ticks, on_tick)
        watchdog.stop_event = self.stop
        watchdog.config.enabled = camera_enabled
        watchdog.was_enabled = camera_enabled
        watchdog.segment_subscriber.check_for_update.return_value = (None, None)
        watchdog.camera_fps.value = 5.0
        watchdog._no_frames_received = MagicMock(return_value=False)
        watchdog._check_config_updates = MagicMock(return_value={})
        if configure is not None:
            configure(watchdog)
        clock = itertools.count(0, 1)
        with (
            patch("frigate.video.ffmpeg.start_or_restart_ffmpeg", side_effect=starts),
            patch("frigate.video.ffmpeg.CameraCaptureRunner"),
            patch("frigate.video.ffmpeg.LogPipe"),
            patch("frigate.video.ffmpeg.stop_ffmpeg"),
            patch("frigate.video.ffmpeg.time") as mock_time,
            self.assertLogs("watchdog.front_door", "ERROR"),
        ):
            mock_time.monotonic.side_effect = lambda: next(clock)
            watchdog.run()
        return watchdog

    @staticmethod
    def _start_then_fail(processes: list[Any]) -> Any:
        """One ffmpeg starts, every further start fails."""

        def start(*_: Any, **__: Any) -> Any:
            if processes:
                raise OSError("no memory")
            process = MagicMock()
            processes.append(process)
            return process

        return start

    def test_a_camera_switched_off_mid_start_stops(self) -> None:
        """An off switch before a start succeeded stops what did start.

        The camera was off at startup, so was_enabled is still False when the
        start fails half way, and the later switch-off is not a change.
        """
        processes: list[Any] = []
        holder: dict[str, Any] = {}

        def enable(watchdog: Any) -> None:
            watchdog.config.enabled = True

        def disable(watchdog: Any) -> None:
            watchdog.config.enabled = False

        watchdog = self._run(
            6,
            self._start_then_fail(processes),
            camera_enabled=False,
            on_tick={
                2: lambda: enable(holder["watchdog"]),
                4: lambda: disable(holder["watchdog"]),
            },
            configure=lambda w: holder.update(watchdog=w),
        )
        self.assertFalse(watchdog.start_incomplete)
        self.assertIsNone(watchdog.ffmpeg_detect_process)
        self.assertEqual(watchdog.ffmpeg_other_processes, [])
        self.assertEqual(watchdog.detect_status.last_status, "disabled")
        self.assertEqual(
            watchdog.record_status[STREAM_TYPE_MAIN].last_status, "disabled"
        )
        self.assertEqual(
            watchdog.record_status[STREAM_TYPE_SUB].last_status, "disabled"
        )
        self.assertTrue(all(process.terminate.called for process in processes))

    def test_a_camera_that_cannot_start_looks_offline(self) -> None:
        def start(*_: Any, **__: Any) -> None:
            raise OSError("no memory")

        watchdog = self._run(3, start)

        self.assertEqual(watchdog.detect_status.last_status, "offline")
        self.assertEqual(watchdog.camera_fps.value, 0)

    def test_a_failed_restart_keeps_its_interval(self) -> None:
        def break_restarts(watchdog: Any) -> None:
            watchdog.reset_capture_thread = MagicMock(
                side_effect=RuntimeError("restart fails")
            )
            start_detect = watchdog.start_ffmpeg_detect

            def dead_capture_thread() -> None:
                start_detect()
                watchdog.capture_thread.is_alive.return_value = False

            watchdog.start_ffmpeg_detect = dead_capture_thread

        watchdog = self._run(25, lambda *_, **__: MagicMock(), configure=break_restarts)

        # with retry_interval 10 s and 1 s ticks: at tick 10 and at tick 20
        self.assertEqual(watchdog.reset_capture_thread.call_count, 2)


class TestFailingFrames(LoopTestCase):
    """Frames that keep failing leave the camera looking healthy, while the
    recorder, which waits on frame data, stores nothing for it."""

    def _run_tracker(self, detect_results: list[Any]) -> Any:
        tracker = bare(
            CameraTracker,
            log_config=None,
            config=MagicMock(),
            model_config=SimpleNamespace(
                height=320, width=320, attributes_map={}, all_attributes=[]
            ),
            labelmap={},
            detection_queue=MagicMock(),
            detected_objects_queue=MagicMock(),
            camera_metrics=MagicMock(),
            ptz_metrics=MagicMock(),
            region_grid=[[{"sizes": []}]],
            stop_event=self.stop,
            pre_run_setup=MagicMock(),
        )
        tracker.config.name = "front_door"
        tracker.config.detect.stationary.interval = 10**9
        tracker.config.onvif.autotracking.enabled = False
        tracker.camera_metrics.frame_queue.empty.return_value = True
        tracker.camera_metrics.process_fps.value = 5.0
        frame_times = iter(range(4))

        def get(*_: Any, **__: Any) -> Any:
            try:
                return (f"front_door_{next(frame_times)}", time.time())
            except StopIteration:
                self.stop.set()
                raise queue.Empty from None

        tracker.camera_metrics.frame_queue.get.side_effect = get
        clock = itertools.count(0, 30)
        module = "frigate.video.detect."
        with (
            patch(module + "subscribe_to_updates") as subscribe,
            patch(module + "ImprovedMotionDetector") as motion,
            patch(module + "RemoteObjectDetector"),
            patch(module + "NorfairTracker") as norfair,
            patch(module + "SharedMemoryFrameManager"),
            patch(module + "InterProcessRequestor"),
            patch(module + "cv2.setNumThreads"),
            patch(module + "time") as mock_time,
            patch(module + "raise_notice", create=True) as raise_notice,
            patch(module + "resolve_notice", create=True) as resolve_notice,
            self.assertLogs("frigate.video.detect", "ERROR"),
        ):
            subscribe.return_value.check_for_updates.return_value = {}
            motion.return_value.detect.side_effect = detect_results
            norfair.return_value.tracked_objects = {}
            norfair.return_value.untracked_object_boxes = []
            mock_time.monotonic.side_effect = lambda: next(clock)
            tracker.run()
        return tracker, raise_notice, resolve_notice

    def test_a_minute_of_failing_frames_is_reported(self) -> None:
        tracker, raise_notice, _ = self._run_tracker([RuntimeError("bad frame")] * 4)

        # frames fail at t=0, t=30 and t=60, so the notice comes at a minute
        raise_notice.assert_called_once_with("detection_failed", scope="front_door")
        self.assertEqual(tracker.camera_metrics.process_fps.value, 0)

    def test_a_recovered_frame_resolves_the_notice(self) -> None:
        _, raise_notice, resolve_notice = self._run_tracker(
            [RuntimeError("bad frame")] * 3 + [[]]
        )

        raise_notice.assert_called_once_with("detection_failed", scope="front_door")
        resolve_notice.assert_called_once_with("detection_failed", "front_door")


class Worker(FrigateProcess):
    """Its thread ends at once, or after the stop."""

    def __init__(self, stop_event: Any, crash: bool) -> None:
        super().__init__(stop_event, 0, name="worker", daemon=True)
        self.crash = crash

    def run(self) -> None:
        self.pre_run_setup()
        self.run_until_stopped(
            threading.Thread(target=int if self.crash else self.stop_event.wait)
        )


class TestWatchdog(LoopTestCase):
    def test_a_process_without_its_thread_exits_with_an_error(self) -> None:
        stop = mp.Event()
        listener = SimpleNamespace(queue=mp.Queue())
        with patch.object(frigate.log, "log_listener", listener, create=True):
            crashed, stopped = Worker(stop, True), Worker(stop, False)
            crashed.start()
            stopped.start()
            crashed.join(30)
            self.assertEqual(crashed.exitcode, 1)
            self.assertIsNone(stopped.exitcode)
            stop.set()
            stopped.join(30)
            self.assertEqual(stopped.exitcode, 0)

    def test_a_failed_restart_is_repeated(self) -> None:
        def process(alive: bool) -> MagicMock:
            item = MagicMock(exitcode=1)
            item.is_alive.return_value = alive

            def close() -> None:
                item.is_alive.side_effect = ValueError("process object is closed")

            item.close.side_effect = close
            return item

        dead, broken, running = process(False), process(False), process(True)
        broken.start.side_effect = OSError("no memory")
        factory = MagicMock(side_effect=[OSError("no memory"), broken, running])
        watchdog = FrigateWatchdog({}, MagicMock())
        watchdog.register("review", dead, factory)
        (entry,) = watchdog._monitored

        with self.assertLogs("frigate.watchdog", "ERROR"):
            for _ in range(4):
                watchdog._check_process(entry)

        self.assertIs(entry.process, running)
        dead.close.assert_called_once()
        self.assertEqual(factory.call_count, 3)

    def test_an_error_does_not_end_the_watchdog(self) -> None:
        self.stop.passes = 6
        watchdog = FrigateWatchdog({}, self.stop)
        watchdog._check_detectors = MagicMock(side_effect=RuntimeError)
        for name in ("bad", "good"):
            watchdog.register(name, MagicMock(), MagicMock())
        watchdog._check_process = lambda entry: self.fail_on("bad")(entry.name)
        with (
            patch("frigate.watchdog.time.sleep"),
            self.assertLogs("frigate.watchdog", "ERROR"),
        ):
            watchdog.run()
        self.assertEqual(self.calls[:4], ["bad", "good", "bad", "good"])


class TestOutput(LoopTestCase):
    def test_a_frame_that_fails_does_not_end_the_output(self) -> None:
        from frigate.output import output

        config = FrigateConfig(
            mqtt={"enabled": False},
            birdseye={"enabled": False},
            cameras={
                "cam": {
                    "ffmpeg": {
                        "inputs": [{"path": "rtsp://10.0.0.1/a", "roles": ["detect"]}]
                    }
                }
            },
        )
        process = output.OutputProcess(config, self.stop)
        process.pre_run_setup = MagicMock()
        frame = ("video", ("cam", "cam_1", 1.0, [], [], []))
        with (
            patch.object(output, "make_server"),
            patch.object(output, "threading"),
            patch.object(output, "DetectionSubscriber") as detections,
            patch.object(output, "CameraConfigUpdateSubscriber") as updates,
            patch.object(output, "ConfigSubscriber") as configs,
            patch.object(output, "SharedMemoryFrameManager"),
            patch.object(output, "JsmpegCamera"),
            patch.object(output, "PreviewRecorder") as preview,
            patch.object(output, "move_preview_frames"),
            self.assertLogs("frigate.output.output", "ERROR"),
        ):
            detections.return_value.check_for_update.side_effect = self.feed(
                frame, frame
            )
            updates.return_value.check_for_updates.return_value = {}
            configs.return_value.check_for_update.return_value = (None, None)
            write = preview.return_value.write_data
            write.side_effect = [RuntimeError("a bad frame"), None]
            process.run()
        self.assertEqual(write.call_count, 2)


if __name__ == "__main__":
    unittest.main()
