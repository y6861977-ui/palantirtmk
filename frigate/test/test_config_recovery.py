"""Tests for starting with a damaged config and for the copies kept of it.

They run the real loader and the real scripts of the image on real files, so a
file that would keep nginx, go2rtc or Frigate from starting fails here.
"""

import contextlib
import io
import json
import os
import runpy
import stat
import tempfile
import unittest
from unittest.mock import patch

from ruamel.yaml import YAML

from frigate.config import FrigateConfig
from frigate.config.security import SecurityConfig
from frigate.util.builtin import last_good_config_path
from frigate.util.config import (
    explain_failed_config,
    keep_replaced_config,
    keep_started_config,
    last_good_candidates,
    load_startup_config,
    migrate_frigate_config,
    save_last_good_if_valid,
)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(ROOT, "docker/main/rootfs/usr/local")
SECRET = "Geheim-4711"

GOOD = f"""mqtt:
  enabled: false
auth:
  session_length: 7200
database:
  path: /config/other.db
networking:
  listen:
    internal: 127.0.0.1:5000
go2rtc:
  streams:
    front:
      - rtsp://user:{SECRET}@10.0.0.1/main
cameras:
  front:
    ffmpeg:
      inputs:
        - path: rtsp://user:{SECRET}@10.0.0.1/sub
          roles: [detect]
    detect: {{width: 640, height: 360, fps: 5}}
version: 0.19-0
"""

# every way a file was found damaged; the secret stands where the damage is
BROKEN: dict[str, bytes] = {
    "empty": b"",
    "blank": b"\n\n",
    "comment": b"# nothing left\n",
    "cut in a string": f'mqtt:\n  password: "{SECRET}'.encode(),
    "cut in a key": f"mqtt:\n  password: {SECRET}\n  enab".encode(),
    "cut in a list": GOOD[: GOOD.index("path: rtsp") + 2].encode(),
    "a list": b"- a\n- b\n",
    "a word": SECRET.encode(),
    "zero bytes": b"\x00" * 300,
    "random bytes": bytes(range(256)) * 4,
    "sections without content": b"tls:\nnetworking:\nffmpeg:\ngo2rtc:\ncameras:\n"
    b"security:\n",
    "sections of the wrong form": (
        b"tls: a\nnetworking: {ipv6: 1, listen: [1]}\nffmpeg: [b]\n"
        b"go2rtc: {streams: [a], api: 3, rtsp: x}\ncameras: [c]\nlive: 5\n"
        b"environment_vars: 7\nbirdseye: yes\nsecurity: [frame_protection]\n"
    ),
    "a camera of the wrong form": b"cameras:\n  front: 12\n  back:\n    live: x\n",
    "one port for both listeners": (
        b"networking: {listen: {internal: 8971, external: 8971}}\ncameras: 3\n"
    ),
    "a wrong value": GOOD.replace("width: 640", "width: wide").encode(),
}


class _ConfigFolder(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.path = os.path.join(tmp.name, "config.yml")
        self.last_good, self.previous = last_good_candidates(self.path)

        for patcher in (
            patch.dict(os.environ, {"CONFIG_FILE": self.path}),
            patch("frigate.util.config.CONFIG_DIR", tmp.name),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, content: str | bytes, path: str | None = None) -> None:
        with open(path or self.path, "wb") as f:
            f.write(content.encode() if isinstance(content, str) else content)

    def read(self, path: str | None = None) -> str:
        with open(path or self.path) as f:
            return f.read()


class TestDamagedConfig(_ConfigFolder):
    def _script(self, name: str) -> tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            runpy.run_path(os.path.join(SCRIPTS, name), run_name="__main__")
        return out.getvalue(), err.getvalue()

    def _go2rtc(self) -> tuple[dict, str]:
        """Run the go2rtc script with its fixed target moved to the folder."""
        target = os.path.join(self.folder, "go2rtc.yaml")
        with contextlib.suppress(FileNotFoundError):
            os.remove(target)
        real_open = os.open

        def redirect(path, *args, **kwargs):
            if path == "/dev/shm/go2rtc.yaml":
                path = target
            return real_open(path, *args, **kwargs)

        with patch("os.open", redirect):
            out, err = self._script("go2rtc/create_config.py")
        return YAML(typ="safe").load(self.read(target)), out + err

    def test_services_and_safe_mode_start_with_every_damaged_file(self) -> None:
        for with_copy in (False, True):
            for name, content in BROKEN.items():
                with self.subTest(name, with_copy=with_copy):
                    self.write(content)
                    if with_copy:
                        self.write(GOOD, self.last_good)

                    with self.assertRaises(Exception) as caught:
                        FrigateConfig.load(install=True)
                    reason = explain_failed_config(self.path, caught.exception)
                    self.assertEqual(name == "empty", "empty" in reason and not content)
                    self.assertNotIn(SECRET, reason)

                    safe = FrigateConfig.load_safe(install=True)
                    self.assertTrue(safe.safe_mode)
                    self.assertEqual(safe.cameras, {})
                    # nobody gets in without a password because of the damage
                    self.assertTrue(safe.auth.enabled)

                    nginx, log = self._script("nginx/get_nginx_settings.py")
                    settings = json.loads(nginx)
                    self.assertTrue(settings["tls"]["enabled"])
                    self.assertIs(settings["security"]["frame_protection"], True)
                    listen = settings["listen"]
                    self.assertNotEqual(
                        listen["internal_port"], listen["external_port"]
                    )
                    self.assertNotIn(SECRET, log)

                    ffmpeg, log = self._script("ffmpeg/get_ffmpeg_path.py")
                    self.assertTrue(ffmpeg.strip().endswith("/bin/ffmpeg"))
                    self.assertNotIn(SECRET, log)

                    streams, log = self._go2rtc()
                    self.assertIn("api", streams)
                    self.assertNotIn(SECRET, log)

                    # a file without a version is migrated first, and its
                    # original is the backup then
                    with open(self.path, "rb") as f:
                        unchanged = f.read() == content
                    backup = os.path.join(self.folder, "backup_config.yaml")
                    if not unchanged:
                        with open(backup, "rb") as f:
                            self.assertEqual(f.read(), content)

    def test_unreadable_file_uses_the_settings_of_the_copy(self) -> None:
        self.write(b"\x00" * 100)
        self.write(GOOD, self.last_good)

        safe = FrigateConfig.load_safe(install=True)
        self.assertEqual(safe.auth.session_length, 7200)
        self.assertEqual(safe.database.path, "/config/other.db")

        # the listener without a login must not become reachable from outside
        settings = json.loads(self._script("nginx/get_nginx_settings.py")[0])
        self.assertEqual(settings["listen"]["internal"], "127.0.0.1:5000")

        streams, _ = self._go2rtc()
        self.assertIn("front", streams["streams"])

    def _frame_protection(self, security: str) -> tuple[bool, str]:
        self.write(f"security:{security}\n")
        out, log = self._script("nginx/get_nginx_settings.py")
        return json.loads(out)["security"]["frame_protection"], log

    def test_damaged_security_section_keeps_the_frame_protection(self) -> None:
        for security in ("", " off", " 0", " []", " [frame_protection]", " {}"):
            with self.subTest(security):
                self.assertIs(self._frame_protection(security)[0], True)

    def test_only_a_clear_no_switches_the_frame_protection_off(self) -> None:
        for value in ("", "''", "[]", "{}", "2", "[false]", "nope", SECRET):
            with self.subTest(value):
                enabled, log = self._frame_protection(f" {{frame_protection: {value}}}")
                self.assertIs(enabled, True)
                self.assertIn("security.frame_protection", log)
                self.assertNotIn(SECRET, log)

        # the spellings the validation of Frigate reads the same way
        for value, expected in (
            ("true", True),
            ("on", True),
            ("false", False),
            ("off", False),
            ("no", False),
            ("0", False),
        ):
            with self.subTest(value):
                self.assertIs(
                    SecurityConfig.model_validate(
                        YAML().load(f"frame_protection: {value}")
                    ).frame_protection,
                    expected,
                )
                self.assertEqual(
                    self._frame_protection(f" {{frame_protection: {value}}}"),
                    (expected, ""),
                )

    def test_damaged_copy_is_skipped(self) -> None:
        self.write(b"")
        self.write(b"\x00", self.last_good)
        self.write(GOOD, self.previous)
        self.assertEqual(load_startup_config()["auth"], {"session_length": 7200})

    def test_new_installation_has_no_file_yet(self) -> None:
        self.assertEqual(load_startup_config(), {})


class TestKeptCopies(_ConfigFolder):
    def _mode(self, path: str) -> int:
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_start_keeps_the_config(self) -> None:
        self.write(GOOD)
        keep_started_config(self.path)

        self.assertEqual(self.read(self.last_good), GOOD)
        self.assertEqual(self._mode(self.last_good), 0o600)
        self.assertFalse(os.path.exists(self.previous))

        keep_started_config(self.path)
        self.assertFalse(os.path.exists(self.previous))

    def test_file_cut_to_a_valid_one_does_not_replace_the_only_copy(self) -> None:
        self.write(GOOD)
        keep_started_config(self.path)
        self.write("mqtt:\n  enabled: false\ncameras: {}\n")
        keep_started_config(self.path)

        self.assertIn("cameras: {}", self.read(self.last_good))
        self.assertEqual(self.read(self.previous), GOOD)
        self.assertEqual(self._mode(self.previous), 0o600)

    def test_invalid_change_does_not_reach_the_copy(self) -> None:
        self.write(GOOD)
        save_last_good_if_valid(self.path)
        self.write(BROKEN["a wrong value"])
        save_last_good_if_valid(self.path)
        self.assertEqual(self.read(last_good_config_path(self.path)), GOOD)

    def test_config_with_an_ignored_setting_reaches_the_copy(self) -> None:
        # Frigate starts with it, so it is a config that works
        config = GOOD + "ffmpeg:\n  path: /config/custom-ffmpeg\n"
        self.write(config)
        save_last_good_if_valid(self.path)
        self.assertEqual(self.read(self.last_good), config)

    def test_replaced_config_is_kept_once(self) -> None:
        self.write(BROKEN["random bytes"])
        kept = keep_replaced_config(self.path)
        assert kept is not None
        self.assertEqual(self._mode(kept), 0o600)
        with open(kept, "rb") as f:
            self.assertEqual(f.read(), BROKEN["random bytes"])
        self.assertEqual(keep_replaced_config(self.path), kept)

        self.write(BROKEN["cut in a list"])
        self.assertNotEqual(keep_replaced_config(self.path), kept)

        self.write(b"\n")
        self.assertIsNone(keep_replaced_config(self.path))

    def test_failed_migration_leaves_the_file_alone(self) -> None:
        old = "detectors: 5\ncameras:\n  front: 3\n"
        self.write(old)
        with self.assertRaises(Exception):
            migrate_frigate_config(self.path)
        self.assertEqual(self.read(), old)


if __name__ == "__main__":
    unittest.main()
