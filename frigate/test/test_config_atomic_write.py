"""Tests for atomic config writes and the last-good copy.

A power cut during a plain in-place write of config.yml used to leave the
file truncated and the services in a crash loop. Every write here goes to a
real folder; only the failure itself is injected.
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
    remove_stale_temp_files,
    save_last_good_config,
    update_yaml_file_bulk,
)


def _mode(path: str) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class _InFolder(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.path = os.path.join(tmp.name, "config.yml")

        # what the container runs with; it must not decide who reads passwords
        umask = os.umask(0o022)
        self.addCleanup(os.umask, umask)

    def write(self, content: str, mode: int = 0o600) -> None:
        with open(self.path, "w") as f:
            f.write(content)
        os.chmod(self.path, mode)

    def read(self, path: str | None = None) -> str:
        with open(path or self.path) as f:
            return f.read()


class TestAtomicWriteFile(_InFolder):
    def test_replaces_content_and_leaves_no_temp(self) -> None:
        self.write("cameras: {}\n")
        atomic_write_file(self.path, "mqtt:\n  enabled: false\n")

        self.assertEqual(self.read(), "mqtt:\n  enabled: false\n")
        self.assertEqual(os.listdir(self.folder), ["config.yml"])

    def test_keeps_the_mode_of_the_file(self) -> None:
        for mode in (0o600, 0o640, 0o644):
            with self.subTest(mode=oct(mode)):
                self.write("a: 1\n", mode)
                atomic_write_file(self.path, "a: 2\n")
                self.assertEqual(_mode(self.path), mode)

    def test_temp_file_is_private_while_it_is_written(self) -> None:
        self.write("a: 1\n", 0o644)
        seen: list[int] = []
        fsync = os.fsync

        def spy(fd: int) -> None:
            seen.extend(
                _mode(os.path.join(self.folder, name))
                for name in os.listdir(self.folder)
                if name.endswith(".tmp")
            )
            fsync(fd)

        with patch("os.fsync", spy):
            atomic_write_file(self.path, "a: 2\n")

        self.assertEqual(seen[0], 0o600)

    def test_new_file_is_private(self) -> None:
        atomic_write_file(self.path, "created: yes\n")
        self.assertEqual(self.read(), "created: yes\n")
        self.assertEqual(_mode(self.path), 0o600)

    def test_single_mounted_file_is_written_in_place(self) -> None:
        self.write("old: true\n" * 5)
        with patch("os.replace", side_effect=OSError(errno.EBUSY, "busy")):
            atomic_write_file(self.path, "new: true\n")

        self.assertEqual(self.read(), "new: true\n")
        self.assertEqual(os.listdir(self.folder), ["config.yml"])

    def test_folder_without_write_permission_still_saves(self) -> None:
        self.write("old: true\n")
        with patch("tempfile.mkstemp", side_effect=PermissionError(errno.EACCES, "no")):
            atomic_write_file(self.path, "new: true\n")

        self.assertEqual(self.read(), "new: true\n")

    def test_full_disk_keeps_the_old_file_and_no_temp(self) -> None:
        self.write("old: true\n")
        with patch("os.fsync", side_effect=OSError(errno.ENOSPC, "full")):
            with self.assertRaises(OSError):
                atomic_write_file(self.path, "new: true\n")

        self.assertEqual(self.read(), "old: true\n")
        self.assertEqual(os.listdir(self.folder), ["config.yml"])

    def test_failed_write_in_place_puts_the_old_content_back(self) -> None:
        self.write("old: true\n")
        with (
            patch("tempfile.mkstemp", side_effect=PermissionError(errno.EACCES, "no")),
            patch("os.fsync", side_effect=OSError(errno.ENOSPC, "full")),
            self.assertRaises(OSError),
        ):
            atomic_write_file(self.path, "new: true and longer than before\n")

        self.assertEqual(self.read(), "old: true\n")

    def test_symbolic_link_stays_a_link(self) -> None:
        real = os.path.join(self.folder, "real.yml")
        with open(real, "w") as f:
            f.write("old: true\n")
        os.symlink(real, self.path)

        atomic_write_file(self.path, "new: true\n")

        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(self.read(real), "new: true\n")

    def test_stale_temp_files_are_removed_and_nothing_else(self) -> None:
        self.write("a: 1\n")
        for name in (".config.yml.abc.tmp", ".config.yml.last_good.abc.tmp", "b.tmp"):
            with open(os.path.join(self.folder, name), "w"):
                pass

        remove_stale_temp_files(self.path)
        self.assertEqual(sorted(os.listdir(self.folder)), ["b.tmp", "config.yml"])


class TestLastGoodConfig(_InFolder):
    def test_copy_is_private_whatever_the_config_is(self) -> None:
        copy = last_good_config_path(self.path)
        for mode in (0o600, 0o644):
            with self.subTest(mode=oct(mode)):
                self.write("valid: config\n", mode)
                save_last_good_config(self.path)
                self.assertEqual(self.read(copy), "valid: config\n")
                self.assertEqual(_mode(copy), 0o600)

    def test_a_readable_copy_of_an_older_version_becomes_private(self) -> None:
        self.write("valid: config\n")
        copy = last_good_config_path(self.path)
        with open(copy, "w") as f:
            f.write("older: config\n")
        self.assertEqual(_mode(copy), 0o644)

        save_last_good_config(self.path)
        self.assertEqual(_mode(copy), 0o600)

    def test_a_failed_copy_does_not_raise(self) -> None:
        # the config itself is already saved at this point
        save_last_good_config(os.path.join(self.folder, "absent.yml"))

        self.write("valid: config\n")
        with patch("tempfile.mkstemp", side_effect=OSError(errno.ENOSPC, "full")):
            save_last_good_config(self.path)

        with open(self.path, "wb") as f:
            f.write(b"\xff\xfe\x00")
        save_last_good_config(self.path)
        self.assertFalse(os.path.exists(last_good_config_path(self.path)))


class TestYamlBulkUpdate(_InFolder):
    def test_update_leaves_one_file(self) -> None:
        self.write("mqtt:\n  enabled: false\ncameras: {}\n")
        update_yaml_file_bulk(self.path, {"mqtt.enabled": True})

        self.assertIn("enabled: true", self.read())
        self.assertEqual(os.listdir(self.folder), ["config.yml"])


if __name__ == "__main__":
    unittest.main()
