"""Without its part of the database smart search is off, and the rest goes on."""

import os
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from peewee import DatabaseError

from frigate.config import FrigateConfig
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.embeddings import EmbeddingsContext, semantic_search_problem
from frigate.embeddings.maintainer import EmbeddingMaintainer

MODULE = "frigate.embeddings.maintainer."


def build_config(enabled: bool = True) -> FrigateConfig:
    return FrigateConfig(
        allow_restricted_models=True,
        mqtt={"enabled": False},
        semantic_search={"enabled": enabled},
        face_recognition={"enabled": True},
        cameras={
            "front_door": {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                }
            }
        },
    )


class SmartSearchTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "test.db")

    def database(self) -> SqliteVecQueueDatabase:
        """Open the database on a computer without the extension."""
        database = SqliteVecQueueDatabase(self.path, load_vec_extension=True)
        database.sqlite_vec_path = "/nonexistent/vec0-for-test"
        self.addCleanup(database.close)
        return database


class TestMaintainer(SmartSearchTestCase):
    def start(self, config: FrigateConfig) -> EmbeddingMaintainer:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        threading.Thread.__init__(maintainer, daemon=True)
        maintainer.config = config
        maintainer.metrics = MagicMock()
        maintainer.genai_manager = MagicMock()
        maintainer._local_transcription = False
        maintainer._model_features = []
        maintainer._add_model_feature = MagicMock()
        maintainer._start_model_features(self.database())
        return maintainer

    def test_the_notice_is_dropped_when_smart_search_is_off(self) -> None:
        config = build_config(enabled=False)
        with patch(MODULE + "resolve_kind") as resolve_kind:
            self.start(config)
        resolve_kind.assert_called_once_with("smart_search_unavailable")

    def features(self, maintainer: EmbeddingMaintainer) -> list[str]:
        return [c.args[0] for c in maintainer._add_model_feature.call_args_list]

    def test_without_the_extension_only_smart_search_is_off(self) -> None:
        # with the tables of an earlier run, and without
        for tables in (False, True):
            with self.subTest(tables=tables):
                if tables:
                    conn = sqlite3.connect(self.path)
                    conn.execute("CREATE TABLE vec_thumbnails (id)")
                    conn.execute("CREATE TABLE vec_descriptions (id)")
                    conn.commit()
                    conn.close()
                config = build_config()
                with (
                    patch(MODULE + "raise_notice") as raise_notice,
                    patch(MODULE + "Embeddings") as embeddings,
                    self.assertLogs("frigate.embeddings.maintainer", "ERROR"),
                ):
                    maintainer = self.start(config)
                self.assertFalse(config.semantic_search.enabled)
                self.assertEqual(self.features(maintainer), ["face_recognition"])
                embeddings.assert_not_called()
                raise_notice.assert_called_once_with("smart_search_unavailable")

    def test_tables_that_cannot_be_created_switch_it_off_too(self) -> None:
        config = build_config()
        with (
            patch.object(SqliteVecQueueDatabase, "check_vec_extension"),
            patch(MODULE + "raise_notice") as raise_notice,
            patch("frigate.embeddings.embeddings.InterProcessRequestor") as requestor,
            self.assertLogs("frigate.embeddings.maintainer", "ERROR"),
        ):
            self.start(config)
        self.assertFalse(config.semantic_search.enabled)
        raise_notice.assert_called_once()
        # nothing is left that could block when it is collected
        requestor.assert_not_called()

    def test_with_the_extension_it_starts(self) -> None:
        config = build_config()
        with (
            patch.object(SqliteVecQueueDatabase, "check_vec_extension"),
            patch(MODULE + "Embeddings"),
            patch(MODULE + "raise_notice") as raise_notice,
            patch(MODULE + "resolve_kind") as resolve_kind,
        ):
            maintainer = self.start(config)
        self.assertTrue(config.semantic_search.enabled)
        self.assertIn("semantic_search", self.features(maintainer))
        raise_notice.assert_not_called()
        resolve_kind.assert_called_once_with("smart_search_unavailable")


class TestApi(SmartSearchTestCase):
    def app(self, enabled: bool = True) -> SimpleNamespace:
        with patch("frigate.embeddings.EmbeddingsRequestor"):
            context = EmbeddingsContext(self.database())
        return SimpleNamespace(
            frigate_config=SimpleNamespace(
                semantic_search=SimpleNamespace(enabled=enabled)
            ),
            embeddings=context,
        )

    def test_it_says_that_smart_search_is_off(self) -> None:
        self.assertIn("not enabled", semantic_search_problem(self.app(False)) or "")
        self.assertIn("not available", semantic_search_problem(self.app()) or "")

    def test_only_the_good_answer_is_kept(self) -> None:
        app = self.app()
        database = app.embeddings.db
        with (
            patch.object(database, "check_vec_extension") as check,
            patch.object(database, "_table_exists") as exists,
        ):
            exists.return_value = False
            self.assertIsNotNone(semantic_search_problem(app))
            exists.return_value = True
            self.assertIsNone(semantic_search_problem(app))
            check.side_effect = DatabaseError
            self.assertIsNone(semantic_search_problem(app))
        self.assertEqual(check.call_count, 2)

    def test_an_api_without_embeddings_follows_the_config(self) -> None:
        app = self.app()
        app.embeddings = None
        self.assertIsNone(semantic_search_problem(app))


if __name__ == "__main__":
    unittest.main()
