"""Tests for what the action log records about settings changes.

Covers: the comparison of the settings before and after, for every section and
all three ways to change them, and the refusal of a database path that points
at the log.
"""

import io
import json
import os
import tempfile
import unittest
import urllib.parse
from unittest.mock import Mock, patch

from ruamel.yaml import YAML

from frigate.action_log import default_db_path
from frigate.action_log.config_changes import (
    camera_changes,
    changed_paths,
    database_path_refusal,
    format_path,
)
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.test.test_action_log_api import read_entries

LOG_PATH = default_db_path()


class TestChangedPaths(unittest.TestCase):
    def test_only_differences_are_listed(self) -> None:
        before = {
            "mqtt": {"host": "a", "port": 1883},
            "cameras": {"front": {"detect": {"fps": 5}, "zones": {"x": {}}}},
        }
        after = {
            "mqtt": {"host": "b", "port": 1883},
            "cameras": {"front": {"detect": {"fps": 7}}, "back": {"detect": {}}},
            "ui": {"order": 1},
        }
        paths = changed_paths(before, after)
        self.assertEqual(
            [format_path(path) for path in paths],
            [
                "mqtt.host",
                "cameras.front.detect.fps",
                "cameras.front.zones",
                "cameras.back",
                "ui",
            ],
        )
        self.assertEqual(
            [
                (action, camera)
                for action, camera, _ in camera_changes(before, after, paths)
            ],
            [("camera.change", "front"), ("camera.add", "back")],
        )
        self.assertEqual(changed_paths(after, after), [])

    def test_type_and_dotted_names(self) -> None:
        # YAML knows 1 and true, which Python calls equal
        self.assertEqual(changed_paths({"a": 1}, {"a": True}), [("a",)])
        self.assertEqual(
            format_path(changed_paths({"z": {"a.b": 1}}, {"z": {"a.b": 2}})[0]),
            "z.a\\.b",
        )

    def test_removed_cameras_section(self) -> None:
        before = {"cameras": {"a": {}, "b": {}}}
        paths = changed_paths(before, {})
        self.assertEqual(
            [(action, name) for action, name, _ in camera_changes(before, {}, paths)],
            [("camera.delete", "a"), ("camera.delete", "b")],
        )


class ConfigRouteTestCase(BaseTestHttp):
    """Runs the settings routes against a real settings file."""

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.app.config_publisher = Mock()
        self.client = AuthTestClient(self.app)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config_path = os.path.join(folder.name, "config.yml")
        self.write(self.dump(self.minimal_config))
        finder = patch(
            "frigate.api.app.find_config_file", return_value=self.config_path
        )
        finder.start()
        self.addCleanup(finder.stop)

    @staticmethod
    def dump(settings: dict) -> str:
        stream = io.StringIO()
        YAML().dump(settings, stream)
        return stream.getvalue()

    def write(self, text: str) -> None:
        with open(self.config_path, "w") as config_file:
            config_file.write(text)

    def read(self) -> str:
        with open(self.config_path) as config_file:
            return config_file.read()

    def save(self, text: str):
        return self.client.post(
            "/config/save?save_option=saveonly",
            content=text,
            headers={"content-type": "text/plain"},
        )

    def set(self, query: str = "", data: dict | None = None, **body):
        return self.client.put(
            f"/config/set{query}",
            json={"requires_restart": 0, "config_data": data, **body},
        )

    def changes(self) -> list[tuple]:
        """(action, result, camera, fields) of everything after the start."""
        return [
            (
                entry["action"],
                entry["result"],
                entry["camera"],
                json.loads(entry["details"] or "{}").get("fields"),
            )
            for entry in read_entries(self.app.action_log)
            if entry["phase"] != "start"
        ]


class TestConfigChangeEntries(ConfigRouteTestCase):
    def test_a_removed_camera_keeps_its_name(self) -> None:
        settings = json.loads(json.dumps(self.minimal_config))
        settings["cameras"]["cam_1"] = {
            **settings["cameras"]["front_door"],
            "friendly_name": "Ворота",
        }
        self.write(self.dump(settings))
        self.assertEqual(
            self.set(data={"cameras": {"cam_1": ""}}).status_code, 200
        )
        (entry,) = [
            e
            for e in read_entries(self.app.action_log)
            if e["action"] == "camera.delete"
        ]
        self.assertEqual(json.loads(entry["details"])["camera_name"], "Ворота")

    def test_saving_identical_settings_changes_no_camera(self) -> None:
        self.assertEqual(self.save(self.read()).status_code, 200)
        self.assertEqual(self.changes(), [("config.change", "ok", None, [])])

    def test_save_lists_only_the_changed_fields(self) -> None:
        settings = json.loads(json.dumps(self.minimal_config))
        settings["mqtt"]["host"] = "other"
        settings["cameras"]["front_door"]["detect"]["fps"] = 7
        settings["cameras"]["back"] = settings["cameras"]["front_door"]
        self.assertEqual(self.save(self.dump(settings)).status_code, 200)

        fps = "cameras.front_door.detect.fps"
        self.assertEqual(
            self.changes(),
            [
                ("config.change", "ok", None, ["mqtt.host", fps, "cameras.back"]),
                ("camera.change", "ok", "front_door", [fps]),
                ("camera.add", "ok", "back", ["cameras.back"]),
            ],
        )

    def test_set_lists_fields_of_every_section(self) -> None:
        self.assertEqual(self.set(data={"mqtt": {"host": "other"}}).status_code, 200)
        self.assertEqual(self.changes(), [("config.change", "ok", None, ["mqtt.host"])])

    def test_set_by_query(self) -> None:
        field = "cameras.front_door.detect.fps"
        self.assertEqual(self.set(f"?{field}=8").status_code, 200)
        self.assertEqual(
            self.changes(),
            [
                ("config.change", "ok", None, [field]),
                ("camera.change", "ok", "front_door", [field]),
            ],
        )

    def test_refused_change_lists_nothing(self) -> None:
        response = self.set(
            data={"cameras": {"front_door": {"detect": {"fps": "banana"}}}}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.changes(), [("config.change", "error", None, None)])

    def test_running_settings_only(self) -> None:
        response = self.set(
            data={"cameras": {"front_door": {"detect": {"fps": 9}}}}, skip_save=True
        )
        self.assertEqual(response.status_code, 200)

        finish = read_entries(self.app.action_log)[1]
        details = json.loads(finish["details"])
        self.assertIn("cameras.front_door.detect.fps", details["fields"])
        self.assertIs(details["saved"], False)
        self.assertEqual(self.changes()[1][:3], ("camera.change", "ok", "front_door"))

    def test_values_are_never_stored(self) -> None:
        settings = json.loads(json.dumps(self.minimal_config))
        settings["mqtt"].update(user="u", password="S3cretValue")
        self.assertEqual(self.save(self.dump(settings)).status_code, 200)

        self.assertEqual(self.changes()[0][3], ["mqtt.user", "mqtt.password"])
        self.assertNotIn("S3cretValue", json.dumps(read_entries(self.app.action_log)))


class TestDatabasePathRefusal(ConfigRouteTestCase):
    def assert_refused(self, response, before: str) -> None:
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("action log", response.json()["message"])
        self.assertEqual(self.read(), before)
        self.assertEqual(self.changes()[-1], ("config.change", "denied", None, None))

    def test_every_spelling_of_the_query_is_refused(self) -> None:
        before = self.read()
        log = urllib.parse.quote(LOG_PATH)
        literal = urllib.parse.quote(str({"path": LOG_PATH}))
        for query in (
            f"?database.path={log}",
            f"?database={literal}",
            # a backslash escapes the next character of a key
            f"?data%5Cbase.path={log}",
            f"?database.pa%5Cth={log}",
            f"?database.path={log}-wal",
            f"?database.path={urllib.parse.quote(os.path.dirname(LOG_PATH))}",
            f"?database.path={urllib.parse.quote('/config/x/../action_log/a.db')}",
        ):
            with self.subTest(query=query):
                self.assert_refused(self.set(query), before)

    def test_body_and_file_are_refused(self) -> None:
        before = self.read()
        self.assert_refused(self.set(data={"database": {"path": LOG_PATH}}), before)
        self.assert_refused(
            self.save(f"{before}\ndatabase:\n  path: {LOG_PATH}\n"),
            before,
        )

    def test_every_setting_that_names_the_log_is_refused(self) -> None:
        before = self.read()
        ffmpeg = {"output_args": {"record": f"-f mp4 {LOG_PATH}"}}
        self.assert_refused(self.set(data={"ffmpeg": ffmpeg}), before)
        self.assert_refused(
            self.set(data={"cameras": {"front_door": {"ffmpeg": ffmpeg}}}), before
        )
        self.assert_refused(
            self.set(
                data={"cameras": {"front_door": {"ffmpeg": ffmpeg}}}, skip_save=True
            ),
            before,
        )

    def test_other_path_is_allowed(self) -> None:
        response = self.set(data={"database": {"path": "/config/custom.db"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("/config/custom.db", self.read())

    def test_links_to_the_log_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            log_folder = os.path.join(folder, "action_log")
            os.mkdir(log_folder)
            log = os.path.join(log_folder, "action_log.db")
            open(log, "w").close()
            symlink, hard_link = (os.path.join(folder, name) for name in ("s", "h"))
            os.symlink(log, symlink)
            os.link(log, hard_link)

            with patch(
                "frigate.action_log.config_changes.default_db_path", return_value=log
            ):
                self.assertIsNotNone(database_path_refusal(symlink))
                self.assertIsNotNone(database_path_refusal(hard_link))
                self.assertIsNone(
                    database_path_refusal(os.path.join(folder, "action_log.db"))
                )


if __name__ == "__main__":
    unittest.main()
