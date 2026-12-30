"""Smart search must degrade, not crash the maintainer, without sqlite-vec."""

import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from frigate.config import FrigateConfig
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.models import Event, Recordings, ReviewSegment, Timeline, Trigger

MINIMAL_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "semantic_search": {"enabled": True},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {
                "height": 1080,
                "width": 1920,
                "fps": 5,
            },
        }
    },
}


class TestSmartSearchDegrade(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.db = SqliteVecQueueDatabase(
            os.path.join(self.tmp_dir.name, "test.db"),
            load_vec_extension=True,
        )
        self.addCleanup(self.db.close)
        self.db.sqlite_vec_path = "/nonexistent/vec0-for-test"
        self.db.bind([Event, Recordings, ReviewSegment, Timeline, Trigger])
        self.db.start()
        self.addCleanup(self.db.stop)

    def _make_maintainer(self) -> EmbeddingMaintainer:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        threading.Thread.__init__(maintainer, daemon=True)
        maintainer.genai_manager = MagicMock()
        maintainer.embeddings = None
        return maintainer

    def test_missing_extension_switches_smart_search_off(self) -> None:
        """The Embeddings constructor raises without the extension; the
        maintainer must survive, switch smart search off, and warn once."""
        config = FrigateConfig(**MINIMAL_CONFIG)
        maintainer = self._make_maintainer()

        with (
            patch("frigate.embeddings.maintainer.raise_notice") as raise_notice,
            self.assertLogs("frigate.embeddings.maintainer", level="ERROR"),
        ):
            maintainer._init_semantic_search(config, self.db, MagicMock())

        self.assertFalse(config.semantic_search.enabled)
        self.assertIsNone(maintainer.embeddings)
        raise_notice.assert_called_once_with(
            "smart_search_unavailable",
            params={"error": "the sqlite-vec extension did not load"},
        )

    def test_degraded_config_does_not_retry_embeddings(self) -> None:
        """After the degrade the flag stays off, so a later init on the same
        config does not raise or restart the loop."""
        config = FrigateConfig(**MINIMAL_CONFIG)
        with patch("frigate.embeddings.maintainer.raise_notice"):
            self._make_maintainer()._init_semantic_search(config, self.db, MagicMock())

        with patch("frigate.embeddings.maintainer.Embeddings") as embeddings_cls:
            maintainer = self._make_maintainer()
            maintainer._init_semantic_search(config, self.db, MagicMock())

        embeddings_cls.assert_not_called()
        self.assertIsNone(maintainer.embeddings)

    def test_disabled_semantic_search_is_a_no_op(self) -> None:
        config = FrigateConfig(
            **{**MINIMAL_CONFIG, "semantic_search": {"enabled": False}}
        )

        with (
            patch("frigate.embeddings.maintainer.raise_notice") as raise_notice,
            patch("frigate.embeddings.maintainer.Embeddings") as embeddings_cls,
        ):
            maintainer = self._make_maintainer()
            maintainer._init_semantic_search(config, self.db, MagicMock())

        self.assertIsNone(maintainer.embeddings)
        embeddings_cls.assert_not_called()
        raise_notice.assert_not_called()


if __name__ == "__main__":
    unittest.main()
