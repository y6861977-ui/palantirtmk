"""Settings that would let somebody change the action log."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import ruamel.yaml

from frigate.config import FrigateConfig
from frigate.models import Notice, NoticeStats
from frigate.notices import install_registry, report_ignored_settings
from frigate.notices.registry import NoticeRegistry
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util.config import resolve_ffmpeg_path
from frigate.util.forbidden_settings import NO_SOURCE, ignore_forbidden_settings

LOG = "/config/action_log/action_log.db"
OWN = "/config/custom-ffmpeg"


def settings(**values: Any) -> dict[str, Any]:
    return {
        "mqtt": {"host": "mqtt"},
        "cameras": {
            name: {
                "ffmpeg": {
                    "inputs": [
                        {"path": f"rtsp://10.0.0.1:554/{name}", "roles": ["detect"]}
                    ]
                },
                "record": {"enabled": True},
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }
            for name in ("front_door", "gate")
        },
        **values,
    }


class TestStart(unittest.TestCase):
    """What the program does with a file that somebody changed by hand."""

    def start(self, config: dict[str, Any], *ignored: str) -> FrigateConfig:
        result = FrigateConfig.parse_object(config, install=True)
        self.assertEqual(result.ignored_settings, sorted(ignored))
        self.assertFalse(result.safe_mode)
        self.assertEqual(set(result.cameras), {"front_door", "gate"})
        for camera in result.cameras.values():
            self.assertTrue(camera.enabled)
            self.assertTrue(camera.record.enabled)
        return result

    def test_normal_settings_stay(self) -> None:
        config = settings(ffmpeg={"path": "default"})
        self.assertIs(ignore_forbidden_settings(config, everything=True)[0], config)
        self.start(config)

    def test_another_ffmpeg(self) -> None:
        config = settings(ffmpeg={"path": OWN, "retry_interval": 7})
        config["cameras"]["gate"]["ffmpeg"]["path"] = "/config"
        result = self.start(config, "ffmpeg.path", "cameras.gate.ffmpeg.path")
        self.assertEqual(result.ffmpeg.retry_interval, 7)
        for ffmpeg in (result.ffmpeg, result.cameras["gate"].ffmpeg):
            self.assertEqual(ffmpeg.ffmpeg_path, resolve_ffmpeg_path("default"))

    def test_arguments(self) -> None:
        config = settings(
            ffmpeg={"global_args": ["-hide_banner", "-report", LOG], "gpu": 1}
        )
        gate = config["cameras"]["gate"]["ffmpeg"]
        gate["output_args"] = {"record": f"-f segment {LOG}"}
        gate["inputs"][0]["input_args"] = f"-i {LOG}"
        result = self.start(
            config,
            "ffmpeg.global_args",
            "cameras.gate.ffmpeg.output_args.record",
            "cameras.gate.ffmpeg.inputs.0.input_args",
        )
        # the whole list has its normal value, not the rest of it
        self.assertEqual(
            result.ffmpeg.global_args, FrigateConfig(**settings()).ffmpeg.global_args
        )
        self.assertEqual(result.ffmpeg.gpu, 1)
        self.assertNotIn("action_log", str(result.cameras["gate"].ffmpeg_cmds))

    def test_a_source_of_a_camera(self) -> None:
        config = settings()
        config["cameras"]["gate"]["ffmpeg"]["inputs"].append(
            {"path": f"file:{LOG}", "roles": ["record"]}
        )
        result = self.start(config, "cameras.gate.ffmpeg.inputs.1.path")
        inputs = result.cameras["gate"].ffmpeg.inputs
        self.assertEqual(
            [i.path for i in inputs], ["rtsp://10.0.0.1:554/gate", NO_SOURCE]
        )

    def test_go2rtc(self) -> None:
        source = f"ffmpeg:{LOG}#video=copy"
        config = settings(
            go2rtc={"streams": {"a": source, "b": ["rtsp://10.0.0.1/b", source]}}
        )
        result = self.start(config, "go2rtc.streams.a", "go2rtc.streams.b.1")
        self.assertEqual(
            result.go2rtc.model_dump()["streams"],
            {"a": NO_SOURCE, "b": ["rtsp://10.0.0.1/b", NO_SOURCE]},
        )

    def test_placeholders(self) -> None:
        config = settings(
            environment_vars={"FRIGATE_LOG": LOG, "FRIGATE_A": "/config/action"},
            ffmpeg={"input_args": "-i {FRIGATE_A}_log/x"},
        )
        config["cameras"]["gate"]["ffmpeg"]["inputs"][0]["path"] = "{FRIGATE_LOG}"
        with mock.patch("frigate.util.env.apply_config_env_vars"):
            self.start(
                config,
                "environment_vars.FRIGATE_LOG",
                "ffmpeg.input_args",
                "cameras.gate.ffmpeg.inputs.0.path",
            )

    def test_database_and_mqtt(self) -> None:
        config = settings(database={"path": LOG})
        config["mqtt"]["tls_ca_certs"] = LOG
        result = self.start(config, "database.path", "mqtt.tls_ca_certs")
        self.assertEqual(result.database.path, "/config/frigate.db")
        # not without encryption instead
        self.assertFalse(result.mqtt.enabled)

    def test_environment(self) -> None:
        """Nothing that loads code or writes files, but all that hardware needs."""
        forbidden = (
            "LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT GCONV_PATH PYTHONPATH PYTHONSTARTUP "
            "BASH_ENV ENV PATH HOME NODE_OPTIONS FFREPORT OPENSSL_CONF SSLKEYLOGFILE "
            "LIBVA_DRIVERS_PATH LIBVA_TRACE CUDA_INJECTION64_PATH PIP_INDEX_URL "
            "GO2RTC_ALLOW_ARBITRARY_EXEC"
        ).split()
        fine = {
            "LIBVA_DRIVER_NAME": "i965",
            "LIBVA_MESSAGING_LEVEL": "1",
            "CUDA_VISIBLE_DEVICES": "0",
            "HSA_OVERRIDE_GFX_VERSION": "9.0.0",
            "FRIGATE_PATH": "x",
            "HTTPS_PROXY": "http://10.0.0.1:3128",
            "no_proxy": "localhost",
            "TZ": "Asia/Ashgabat",
        }
        config = settings(environment_vars={**dict.fromkeys(forbidden, "x"), **fine})
        with mock.patch("frigate.util.env.apply_config_env_vars") as apply:
            result = self.start(config, *(f"environment_vars.{n}" for n in forbidden))
        self.assertEqual(result.environment_vars, fine)
        apply.assert_called_once_with(fine)

    def test_the_file_is_not_rewritten(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "config.yml")
            text = (
                "# my notes\nversion: 0.19-0\nmqtt:\n  enabled: false\n"
                f"ffmpeg:\n  path: {OWN}\ndatabase:\n  path: {LOG}\n"
                "cameras: {}\n"
            )
            path.write_text(text)
            with mock.patch("frigate.config.config.find_config_file") as find:
                find.return_value = str(path)
                config = FrigateConfig.load(install=True)
            self.assertEqual(config.ignored_settings, ["database.path", "ffmpeg.path"])
            self.assertEqual(path.read_text(), text)

    def test_other_mistakes_are_still_found(self) -> None:
        with self.assertRaises(ValueError):
            FrigateConfig.parse_object(
                settings(ffmpeg={"path": OWN, "gpu": "x"}), install=True
            )


class TestHelperOfGo2rtc(unittest.TestCase):
    """The scripts that run before the program read the same file."""

    ROOT = Path(__file__).parents[2]

    def test_ffmpeg_path(self) -> None:
        script = self.ROOT / "docker/main/rootfs/usr/local/ffmpeg/get_ffmpeg_path.py"
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder, "config.yml")
            config.write_text(f"ffmpeg:\n  path: {OWN}\n")
            result = subprocess.run(
                [sys.executable, str(script)],
                env={
                    **os.environ,
                    "CONFIG_FILE": str(config),
                    "PYTHONPATH": str(self.ROOT),
                },
                capture_output=True,
                text=True,
                check=True,
            )
        self.assertEqual(result.stdout.strip(), resolve_ffmpeg_path("default"))


class TestSaving(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Notice, NoticeStats])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "config.yml")
        for module in ("frigate.api.app", "frigate.config.config"):
            patcher = mock.patch(f"{module}.find_config_file")
            patcher.start().return_value = str(self.path)
            self.addCleanup(patcher.stop)

    def write(self, config: dict[str, Any]) -> None:
        with open(self.path, "w") as file:
            ruamel.yaml.YAML().dump(config, file)

    def client(self) -> AuthTestClient:
        self.minimal_config = settings()
        return AuthTestClient(super().create_app())

    def set(self, client: AuthTestClient, data: dict[str, Any]) -> int:
        return client.put(
            "/config/set", json={"requires_restart": 1, "config_data": data}
        ).status_code

    def test_new_ones_are_refused(self) -> None:
        self.write(settings())
        before = self.path.read_text()
        with self.client() as client, mock.patch("frigate.api.app.mark_denied") as mark:
            for number, data in enumerate(
                (
                    {"ffmpeg": {"path": OWN}},
                    {"cameras": {"gate": {"ffmpeg": {"path": "/usr"}}}},
                    {"ffmpeg": {"input_args": f"-i {LOG}"}},
                    {"environment_vars": {"LD_PRELOAD": "/config/x.so"}},
                ),
                1,
            ):
                self.assertEqual(self.set(client, data), 400, data)
                self.assertEqual(self.path.read_text(), before)
                self.assertEqual(mark.call_count, number)

    def test_an_old_one_does_not_block_other_changes(self) -> None:
        self.write(settings(ffmpeg={"path": OWN, "input_args": f"-i {LOG}"}))
        with self.client() as client:
            self.assertEqual(self.set(client, {"ffmpeg": {"gpu": 1}}), 200)
            self.assertIn(OWN, self.path.read_text())
            # another value is a new one
            for data in ({"path": "/config/x"}, {"input_args": f"-y {LOG}"}):
                self.assertEqual(self.set(client, {"ffmpeg": data}), 400)

            text = self.path.read_text()
            for body, status in (
                (text + "\n# note\n", 200),
                (text.replace(OWN, "/config/other"), 400),
            ):
                answer = client.post(
                    "/config/save?save_option=saveonly",
                    content=body,
                    headers={"Content-Type": "text/plain"},
                )
                self.assertEqual(answer.status_code, status, answer.text)

    def test_notice(self) -> None:
        registry = NoticeRegistry()
        install_registry(registry)
        self.addCleanup(install_registry, None)
        report_ignored_settings([f"cameras.c{n}.ffmpeg.path" for n in range(7)])
        (notice,) = registry.active()
        self.assertEqual(notice["kind"], "settings_ignored")
        self.assertTrue(notice["params"]["settings"].endswith("(+2)"))
        report_ignored_settings([])
        self.assertEqual(registry.active(), [])


if __name__ == "__main__":
    unittest.main()
