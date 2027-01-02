"""The notice about old copies of the settings, from the file of the kit."""

import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from frigate.notices.settings_copies import check_settings_copies
from frigate.notices.types import NOTICE_KINDS

DAY = 86400


class TestSettingsCopiesNotice(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "copies.json")

    def _check(self, content: str | None) -> tuple[dict[str, dict], set[str]]:
        """Raised kinds with their params, and resolved kinds."""
        if content is not None:
            with open(self.path, "w") as file:
                file.write(content)

        with (
            patch("frigate.notices.settings_copies.raise_notice") as raised,
            patch("frigate.notices.settings_copies.resolve_notice") as resolved,
        ):
            check_settings_copies(self.path)

        return (
            {call.args[0]: call.kwargs["params"] for call in raised.call_args_list},
            {call.args[0] for call in resolved.call_args_list},
        )

    def _ages(self, archive: float | None, second: float | None) -> str:
        now = time.time()
        return json.dumps(
            {
                "archive": None if archive is None else int(now - archive * DAY),
                "second": None if second is None else int(now - second * DAY),
            }
        )

    def test_fresh_copies_say_nothing(self) -> None:
        raised, resolved = self._check(self._ages(0.5, 2.5))
        self.assertEqual(raised, {})
        self.assertEqual(resolved, {"settings_copy_old", "settings_second_copy_old"})

    def test_each_place_has_its_own_notice(self) -> None:
        raised, resolved = self._check(self._ages(0.5, 4.2))
        self.assertEqual(raised, {"settings_second_copy_old": {"days": 4}})
        self.assertEqual(resolved, {"settings_copy_old"})

        raised, _ = self._check(self._ages(10.1, None))
        self.assertEqual(raised, {"settings_copy_old": {"days": 10}})

    def test_second_place_not_in_use(self) -> None:
        raised, resolved = self._check(self._ages(0.5, None))
        self.assertEqual(raised, {})
        self.assertIn("settings_second_copy_old", resolved)

    def test_no_file_says_nothing(self) -> None:
        raised, _ = self._check(None)
        self.assertEqual(raised, {})

    def test_damaged_file_changes_nothing(self) -> None:
        for content in ("", "{", "[]", "7"):
            with self.subTest(content=content):
                self.assertEqual(self._check(content), ({}, set()))

    def test_kinds_have_a_text_in_every_shown_language(self) -> None:
        root = os.path.join(os.path.dirname(__file__), "../../web/public/locales")
        for language in ("en", "ru", "tk"):
            with open(
                os.path.join(root, language, "views/system.json"), encoding="utf-8"
            ) as file:
                kinds = json.load(file)["health"]["notices"]["kinds"]
            for kind in ("settings_copy_old", "settings_second_copy_old"):
                with self.subTest(language=language, kind=kind):
                    self.assertIn(kind, NOTICE_KINDS)
                    self.assertIn("{{days}}", kinds[kind])


if __name__ == "__main__":
    unittest.main()
