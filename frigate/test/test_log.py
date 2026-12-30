import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from pydantic import ValidationError

from frigate.config import FrigateConfig
from frigate.log import LOG_HANDLER, LogPipe
from frigate.util.builtin import clean_log_secrets

ROOTFS = Path(__file__).parents[2] / "docker/main/rootfs"
# invented; the pieces survive any encoding, so a partial leak is found too
PASSWORD_PIECES = ("Kumquat", "Walrus", "Zebra7")
PASSWORD = "Kumquat/Walrus@Zebra7"
ENCODED = "Kumquat%2FWalrus%40Zebra7"


class SecretAssertions(unittest.TestCase):
    def assert_masked(self, text: str) -> None:
        for piece in PASSWORD_PIECES:
            self.assertNotIn(piece, text)


class TestLogSecrets(SecretAssertions):
    def _format(self, message: str, *args, exc_info=None) -> str:
        record = logging.LogRecord(
            "test", logging.ERROR, __file__, 1, message, args, exc_info
        )
        return LOG_HANDLER.format(record)

    def test_masks_the_forms_seen_in_logs(self):
        for message, kept in (
            (f"timed out for rtsp://admin:{PASSWORD}@10.0.0.2/live", "10.0.0.2/live"),
            (
                f'"GET /api.cgi?cmd=GetEnc&user=admin&password={ENCODED} HTTP/1.1" 200',
                "cmd=GetEnc",
            ),
            (
                "Max retries exceeded with url: /api/streams?name=yard"
                f"&src=rtsp%3A%2F%2Fadmin%3A{ENCODED}%4010.0.0.2%2Flive (Caused by x)",
                "name=yard&src=rtsp%3A%2F%2F*%3A*%4010.0.0.2%2Flive (Caused by x)",
            ),
            (
                "/api/streams?src=http%3A%2F%2F10.0.0.2%2Fflv%3Fuser%3Dadmin"
                "%26password%3DKumquat%252FWalrus%2540Zebra7%26channel%3D1",
                "%26channel%3D1",
            ),
            (
                "input: {'host': '10.0.0.2', 'password': 'Kumquat \\' Walrus'}",
                "'host': '10.0.0.2', 'password': '*'}",
            ),
            (f'{{"password": "{PASSWORD}", "port": 80}}', '"port": 80'),
            (
                '<wsse:Password Type="http://x#PasswordText">'
                f"{PASSWORD}</wsse:Password><a>1</a>",
                "</wsse:Password><a>1</a>",
            ),
        ):
            with self.subTest(message=message):
                written = self._format("%s", message)
                self.assert_masked(written)
                self.assertIn(kept, written)

    def test_masks_tracebacks(self):
        try:
            raise ValueError(f"cannot open rtsp://admin:{PASSWORD}@10.0.0.2/live")
        except ValueError:
            written = self._format("failed", exc_info=sys.exc_info())

        self.assertIn("ValueError", written)
        self.assert_masked(written)

    def test_ordinary_messages_are_unchanged(self):
        for message in (
            # the generated admin password has to stay readable
            "***    Password: 0123456789abcdef   ***",
            "GET /api/events?limit=5&cameras=yard",
            "jwt token issued before password change",
            "src=http%3A%2F%2F10.0.0.2%2Flive%26channel%3D1",
            "{'user': 'admin', 'port': 80}",
        ):
            with self.subTest(message=message):
                self.assertEqual(clean_log_secrets(message), message)

    def test_long_lines_stay_fast(self):
        start = time.perf_counter()
        for text in (
            "%3A%2F%2Fu" * 20000,
            "%26password%3D" * 20000,
            "'password': '" * 20000,
            "<Password" * 20000,
        ):
            clean_log_secrets(text)
        self.assertLess(time.perf_counter() - start, 2)

    def test_config_errors_do_not_quote_the_input(self):
        config = {
            "mqtt": {"enabled": False},
            "cameras": {
                "yard": {
                    "ffmpeg": {"inputs": []},
                    "onvif": {"host": "10.0.0.2", "password": [PASSWORD]},
                }
            },
        }

        with self.assertRaises(ValidationError) as raised:
            FrigateConfig(**config)

        self.assertIn("onvif.password", str(raised.exception))
        self.assert_masked(str(raised.exception))


class TestStartupScriptErrors(SecretAssertions):
    def test_invalid_yaml_is_reported_without_the_line(self):
        root = Path(__file__).parents[2]
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.yml"
            config.write_text(f"mqtt:\n  password: Kumquat: {PASSWORD}\n")

            for script in (
                "go2rtc/create_config.py",
                "nginx/get_nginx_settings.py",
                "ffmpeg/get_ffmpeg_path.py",
            ):
                with self.subTest(script=script):
                    result = subprocess.run(
                        [sys.executable, str(ROOTFS / "usr/local" / script)],
                        env={
                            **os.environ,
                            "CONFIG_FILE": str(config),
                            "PYTHONPATH": str(root),
                        },
                        capture_output=True,
                        text=True,
                    )
                    # they carry on without the file, so that the page to
                    # repair it comes up
                    self.assertIn("not valid YAML near line 2", result.stderr)
                    self.assert_masked(result.stdout + result.stderr)


@unittest.skipUnless(shutil.which("sed"), "needs sed")
class TestGo2rtcLogFilter(SecretAssertions):
    def _filter(self, line: str) -> str:
        script = ROOTFS / "usr/local/go2rtc/mask_secrets.sed"
        return subprocess.run(
            ["sed", "-u", "-E", "-f", str(script)],
            input=line,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def test_masks_go2rtc_lines(self):
        """Lines taken from go2rtc 1.10.0 with a camera that does not answer."""
        for line, kept in (
            (
                f'ERR error="streams: parse \\"rtsp://admin:{PASSWORD}@10.0.0.2:1/a\\": '
                'invalid port \\":Kumquat\\" after host"',
                '10.0.0.2:1/a\\": invalid port * after host"',
            ),
            (
                'ERR error="streams: Get \\"http://10.0.0.2/flv?app=bcs&user=admin'
                f'&password={ENCODED}\\": dial tcp: connection refused"',
                '&password=*\\": dial tcp: connection refused"',
            ),
            (
                'DBG [exec] run rtsp args=["ffmpeg","-i","http://10.0.0.2/flv?app=bcs'
                f'\\u0026user=admin\\u0026password={ENCODED}","-c:v","copy"]',
                '"-c:v","copy"]',
            ),
            (
                f"Error opening input file rtsp://admin:{PASSWORD}@10.0.0.2:1/live.",
                "Error opening input file rtsp://*:*@10.0.0.2:1/live.",
            ),
        ):
            with self.subTest(line=line):
                written = self._filter(line + "\n")
                self.assert_masked(written)
                self.assertIn(kept, written)

    def test_ordinary_lines_are_unchanged(self):
        text = (
            "INF go2rtc platform=linux/amd64 version=1.10.0\n"
            "INF [rtsp] listen addr=:8554\n"
            'WRN error="streams: dial tcp 10.0.0.2:554: i/o timeout"\n'
        )
        self.assertEqual(self._filter(text), text)


class TestNginxAccessLog(unittest.TestCase):
    def setUp(self) -> None:
        self.config = (ROOTFS / "usr/local/nginx/conf/nginx.conf").read_text()

    def test_log_format_uses_the_masked_request(self):
        log_format = re.search(r"log_format main(.*?);", self.config, re.S).group(1)
        self.assertIn('"$loggable_request"', log_format)
        for variable in ("$request ", '$request"', "$request_uri", "$args"):
            self.assertNotIn(variable, log_format)

    def test_query_is_dropped_for_routes_with_camera_addresses(self):
        pattern = re.search(
            r'"~\*(\^.*?)" "\$request_target\?\*\$request_protocol";', self.config
        ).group(1)
        regex = re.compile(pattern.replace("(?<", "(?P<"), re.I)

        for request in (
            "GET /api/reolink/detect?host=h&password=p HTTP/1.1",
            "GET /api/ffprobe?paths=rtsp://u:p@h HTTP/1.1",
            "GET /api/ffprobe/snapshot?url=rtsp://u:p@h HTTP/2.0",
            "GET /api/onvif/probe?password=p HTTP/1.1",
            "GET /api//onvif/probe/?password=p HTTP/1.1",
            "PUT /api/go2rtc/streams/yard?src=rtsp://u:p@h HTTP/1.1",
            "PUT /api/config/set?mqtt.password=p HTTP/1.1",
        ):
            with self.subTest(request=request):
                match = regex.match(request)
                self.assertIsNotNone(match)
                self.assertEqual(match["request_target"], request.split("?")[0])
                self.assertRegex(match["request_protocol"], r"^ HTTP/[12]\.[01]$")

        for request in (
            "GET /api/events?limit=5 HTTP/1.1",
            "POST /api/reolink/detect HTTP/1.1",
            "GET /api/ffprobe_other?x=1 HTTP/1.1",
        ):
            with self.subTest(request=request):
                self.assertIsNone(regex.match(request))


class TestLogPipe(unittest.TestCase):
    def test_survives_non_utf8_output(self):
        pipe = LogPipe("test.logpipe")
        os.write(pipe.fileno(), b"cuInit(0) failed -> \x80\xd3\xf1?CX:\n")
        os.write(pipe.fileno(), b"next line\n")
        pipe.close()
        pipe.join(timeout=5)

        self.assertFalse(pipe.is_alive())
        self.assertEqual(
            list(pipe.deque),
            ["cuInit(0) failed -> ���?CX:", "next line"],
        )


if __name__ == "__main__":
    unittest.main()
