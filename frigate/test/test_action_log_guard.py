"""Tests for settings and arguments that point at the action log."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ruamel.yaml import YAML

from frigate.action_log import guard
from frigate.action_log.guard import (
    ActionLogPathError,
    find_action_log_setting,
    is_action_log_file,
    points_at_action_log,
    refuse_action_log_paths,
)
from frigate.config import FrigateConfig
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util.builtin import clear_and_unlink
from frigate.util.config import apply_section_update
from frigate.util.ffmpeg import run_ffmpeg_with_progress, start_or_restart_ffmpeg
from frigate.util.image import run_ffmpeg_snapshot
from frigate.util.services import ffprobe_stream

LOG = "/config/action_log/action_log.db"


class TestDefaultPaths(unittest.TestCase):
    def test_refused(self) -> None:
        for text in (
            LOG,
            "/config/action_log",
            "/config/action_log/reserve.bin",
            "/config/action_log/new.mp4",
            "/media/frigate/.action_log_head",
            f"-y {LOG}",
            f"-i file:{LOG} -c copy",
            f"concat:/tmp/a.ts|{LOG}",
            f"-f tee [f=mp4]{LOG}|[f=mpegts]udp://10.0.0.1",
            f"-vf movie='{LOG}'",
            f"-vf movie=filename={LOG}:loop=0",
            f"subfile,,start,0,end,99,,:{LOG}",
            f"ffmpeg:{LOG}#video=copy",
            "/config//action_log/./action_log.db",
            "/config/x/../action_log/action_log.db",
            "//config/action_log/action_log.db",
            "/config/action%5Flog/action_log.db",
            "file:%2Fconfig%2Faction_log%2Faction_log.db",
            "/config/action\\_log/action_log.db",
            "/config/act*/action_log.db",
            "/conf?g/action_lo[g]/x",
            "/config/{action_log,other}/action_log.db",
            f"/proc/self/root{LOG}",
            "/proc/self/fd/12",
            "/proc/1234/cwd/x",
            os.path.relpath(LOG),
        ):
            with self.subTest(text=text):
                self.assertTrue(points_at_action_log(text))

    def test_normal_settings_are_allowed(self) -> None:
        for text in (
            "",
            "action_log",
            "rtsp://admin:pa/ss@10.0.0.1:554/cam/realmonitor?channel=1&subtype=0",
            "http://example.com/config/action_logs",
            "/config",
            "/config/model_cache/model.onnx",
            "/config/action_log_old/x",
            "/media/frigate/recordings/2026-12-30/03/sklad/00.00.mp4",
            "-f segment -segment_time 10 -strftime 1 -c:v copy",
            "%{localtime\\:%Y-%m-%d %H\\\\\\:%M}",
            "/usr/lib/ffmpeg/8.0/bin/ffmpeg",
            "/dev/dri/renderD128",
            "/tmp/cache/%Y%m%d%H%M%S%z.mp4",
            "ffmpeg:sklad#video=h264#hardware",
            "Asia/Ashgabat",
            "/media/frigate/clips/*",
        ):
            with self.subTest(text=text):
                self.assertFalse(points_at_action_log(text))

    def test_setting_is_named_without_its_value(self) -> None:
        config = {"cameras": {"a": {"ffmpeg": {"inputs": [{"path": LOG}]}}}}
        self.assertEqual(
            find_action_log_setting(config), "cameras.a.ffmpeg.inputs.0.path"
        )
        self.assertEqual(find_action_log_setting({LOG: 1}), "value")
        self.assertIsNone(find_action_log_setting({"a": [1, None, True, 2.5]}))


class TestOtherNames(unittest.TestCase):
    """The same files under other names, on a real folder."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="action_log_guard_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.log = Path(self.root, "config", "action_log", "action_log.db")
        self.log.parent.mkdir(parents=True)
        self.log.write_text("entries")
        for name, value in (
            ("default_db_path", str(self.log)),
            ("default_checkpoint_path", str(Path(self.root, "head"))),
        ):
            patcher = mock.patch.object(guard, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_links(self) -> None:
        folder = Path(self.root, "folder")
        folder.symlink_to(self.log.parent)
        file = Path(self.root, "file.mp4")
        file.symlink_to(self.log)
        hard = Path(self.root, "hard.mp4")
        os.link(self.log, hard)
        for path in (folder / "action_log.db", folder / "new", file, hard):
            with self.subTest(path=path):
                self.assertTrue(points_at_action_log(f"-i {path}"))
                self.assertTrue(is_action_log_file(path))
        self.assertFalse(is_action_log_file(Path(self.root, "other.mp4")))

    def test_deletion_by_the_program_is_refused(self) -> None:
        # Recordings.path comes from a database that can be exchanged
        link = Path(self.root, "00.00.mp4")
        link.symlink_to(self.log)
        for path in (self.log, link):
            clear_and_unlink(path)
        self.assertEqual(self.log.read_text(), "entries")

        normal = Path(self.root, "video.mp4")
        normal.write_text("x")
        clear_and_unlink(normal)
        self.assertFalse(normal.exists())

    def test_a_link_made_after_the_settings_were_checked(self) -> None:
        target = Path(self.root, "later.mp4")
        command = ["touch", str(target)]
        refuse_action_log_paths(command)
        target.symlink_to(self.log)
        with self.assertRaises(ActionLogPathError):
            start_or_restart_ffmpeg(command, mock.Mock(), mock.Mock())
        with self.assertRaises(ActionLogPathError):
            run_ffmpeg_with_progress(command, expected_duration_seconds=1)

    def test_probes(self) -> None:
        ffmpeg = mock.Mock(ffmpeg_path="/bin/false", ffprobe_path="/bin/false")
        with mock.patch("subprocess.run") as run:
            self.assertEqual(ffprobe_stream(ffmpeg, str(self.log)).returncode, 1)
            self.assertIsNone(run_ffmpeg_snapshot(ffmpeg, str(self.log), "png")[0])
        run.assert_not_called()


class TestConfig(BaseTestHttp):
    """The administrator is refused like everybody else."""

    def setUp(self) -> None:
        super().setUp([Event, Recordings, ReviewSegment])

    def changed(self, path: str, value: object) -> dict:
        config = YAML(typ="safe").load("{}")
        config = {**self.minimal_config}
        config["cameras"] = {
            "front_door": {**self.minimal_config["cameras"]["front_door"]}
        }
        target = config
        *parents, last = path.split(".")
        for key in parents:
            target[key] = dict(target.get(key) or {})
            target = target[key]
        target[last] = value
        return config

    def test_settings(self) -> None:
        for path, value in (
            ("ffmpeg.path", "/config/action_log"),
            ("ffmpeg.global_args", ["-y", "-report", LOG]),
            ("ffmpeg.input_args", f"-i {LOG}"),
            ("ffmpeg.output_args", {"record": f"-f segment {LOG}"}),
            ("cameras.front_door.ffmpeg", {"inputs": [{"path": LOG, "roles": []}]}),
            ("go2rtc.streams", {"a": f"ffmpeg:{LOG}#video=copy"}),
            ("go2rtc.streams", {"a": [f"exec:cp {LOG} /tmp/x"]}),
            ("database.path", LOG),
            ("mqtt.tls_ca_certs", LOG),
        ):
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "action log") as raised:
                    FrigateConfig.parse_object(self.changed(path, value))
                self.assertIn(path.split(".")[0], str(raised.exception))

    def test_placeholders_cannot_hide_the_path(self) -> None:
        config = self.changed(
            "ffmpeg.input_args", "-i /config/{FRIGATE_A}{FRIGATE_B}/x"
        )
        config["environment_vars"] = {"FRIGATE_A": "action", "FRIGATE_B": "_log"}
        with self.assertRaisesRegex(ValueError, "ffmpeg.input_args must not"):
            FrigateConfig.parse_object(config)

    def test_change_in_memory(self) -> None:
        camera = FrigateConfig(**self.minimal_config).cameras["front_door"]
        error = apply_section_update(camera, "ffmpeg", {"input_args": f"-i {LOG}"})
        self.assertIn("must not point at the action log", error or "")

    def test_custom_export_of_an_admin(self) -> None:
        app = super().create_app()
        self.insert_mock_recording("r1", 100, 200)
        with (
            AuthTestClient(app) as client,
            mock.patch("frigate.api.export.start_export_job") as started,
        ):
            for name, value in (
                ("ffmpeg_output_args", f"-y {LOG}"),
                ("ffmpeg_output_args", "-c copy -y /config/config.yml"),
                ("ffmpeg_input_args", f"-f concat -i {LOG}"),
            ):
                response = client.post(
                    "/export/custom/front_door/start/100/end/200", json={name: value}
                )
                self.assertEqual(response.status_code, 400, response.text)
            started.assert_not_called()
            response = client.post(
                "/export/custom/front_door/start/100/end/200",
                json={"ffmpeg_output_args": "-vf setpts=0.04*PTS -r 30"},
            )
            self.assertEqual(response.status_code, 202, response.text)
            started.assert_called_once()


if __name__ == "__main__":
    unittest.main()
