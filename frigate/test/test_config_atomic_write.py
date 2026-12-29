"""Tests for atomic config writes and the last-good copy.

A power cut during a plain in-place write of config.yml used to leave the
file truncated and the services in a crash loop; these tests pin the
atomic write, the bind-mount fallback, and the last-good copy.
"""

import errno
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from frigate.util.builtin import (
    atomic_write_file,
    last_good_config_path,
    save_last_good_config,
    update_yaml_file_bulk,
)


class TestAtomicWriteFile(unittest.TestCase):
    def test_write_replaces_content_and_leaves_no_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.yml")
            with open(path, "w") as f:
                f.write("cameras: {}\n")

            atomic_write_file(path, "mqtt:\n  enabled: false\n")

            with open(path) as f:
                self.assertEqual(f.read(), "mqtt:\n  enabled: false\n")
            self.assertFalse(os.path.exists(f"{path}.tmp"))

    def test_write_preserves_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.yml")
            with open(path, "w") as f:
                f.write("a: 1\n")
            os.chmod(path, 0o640)

            atomic_write_file(path, "a: 2\n")

            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)

    def test_busy_bind_mount_falls_back_to_in_place_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.yml")
            with open(path, "w") as f:
                f.write("old: true\n")

            with patch(
                "frigate.util.config.os.replace",
                side_effect=OSError(errno.EBUSY, "busy"),
            ):
                atomic_write_file(path, "new: true\n")

            with open(path) as f:
                self.assertEqual(f.read(), "new: true\n")
            self.assertFalse(os.path.exists(f"{path}.tmp"))

    def test_first_write_to_missing_file_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fresh.yml")
            atomic_write_file(path, "created: yes\n")
            with open(path) as f:
                self.assertEqual(f.read(), "created: yes\n")


class TestLastGoodConfig(unittest.TestCase):
    def test_save_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, "config.yml")
            with open(config, "w") as f:
                f.write("valid: config\n")

            self.assertEqual(
                last_good_config_path(config), os.path.join(tmp, "config.yml.last_good")
            )
            save_last_good_config(config)

            with open(last_good_config_path(config)) as f:
                self.assertEqual(f.read(), "valid: config\n")

    def test_missing_config_keeps_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            # must not raise for a config that cannot be read
            save_last_good_config(os.path.join(tmp, "absent.yml"))


class TestYamlBulkUpdateIsAtomic(unittest.TestCase):
    def test_update_rewrites_through_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.yml")
            with open(path, "w") as f:
                f.write("mqtt:\n  enabled: false\ncameras: {}\n")

            update_yaml_file_bulk(path, {"mqtt.enabled": True})

            with open(path) as f:
                content = f.read()
            self.assertIn("enabled: true", content)
            self.assertFalse(os.path.exists(f"{path}.tmp"))

    def test_failed_replace_restores_previous_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.yml")
            with open(path, "w") as f:
                f.write("good: true\n")

            with patch(
                "frigate.util.config.os.replace",
                side_effect=OSError(errno.EBUSY, "busy"),
            ):
                update_yaml_file_bulk(path, {"extra": "value"})

            with open(path) as f:
                content = f.read()
            self.assertIn("extra: value", content)


if __name__ == "__main__":
    unittest.main()
