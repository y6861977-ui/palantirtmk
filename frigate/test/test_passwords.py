"""Tests for the refusal of passwords that are easy to guess."""

import itertools
import json
import secrets
import time
import unittest
from pathlib import Path

from frigate.util.passwords import (
    MESSAGES,
    PasswordProblem,
    _is_repeated_block,
    find_password_problem,
)


class TestFindPasswordProblem(unittest.TestCase):
    def assert_problem(self, problem, *passwords):
        for password in passwords:
            with self.subTest(password=password):
                self.assertEqual(find_password_problem(password), problem)

    def test_length(self):
        self.assert_problem(PasswordProblem.empty, "")
        self.assert_problem(PasswordProblem.too_short, "short", "Tr3-paprika")

    def test_number_runs(self):
        self.assert_problem(
            PasswordProblem.predictable,
            "12345678901234",
            "98765432109876",
            "0123456789012",
            "abcdefghijklmn",
        )

    def test_repeated_characters(self):
        self.assert_problem(
            PasswordProblem.repeated,
            "aaaaaaaaaaaa",
            "abababababab",
            "1111222233334444",
            "klever7klever7",
        )

    def test_keyboard_rows(self):
        self.assert_problem(
            PasswordProblem.predictable,
            "qwertyuiop12",
            "qwerty123456",
            "1qaz2wsx3edc",
            "poiuytrewq99",
            "йцукенгшщзхъ",
            "ЙЦУКЕНгшщзхъ1",
            "фывапролджэ1",
            "qwertyйцукен12",
        )

    def test_common_words(self):
        self.assert_problem(
            PasswordProblem.predictable,
            "password1234",
            "Password2026!",
            "пароль123456",
            "магазин2026!!",
            "Dukan12345678",
            "admin-magazin",
        )

    def test_separators_do_not_hide_a_pattern(self):
        self.assert_problem(
            PasswordProblem.predictable,
            "1-2-3-4-5-6-7-8-9-0-1-2",
            "q-w-e-r-t-y-1-2-3-4-x",
            "1 2 3 4 5 6 7 8 9 0",
            "1-2_3.4,5-6_7.8",
            "й-ц-у-к-е-н-г-ш-щ",
            "p.a.s.s.w.o.r.d.1.2.3",
        )
        self.assert_problem(
            PasswordProblem.repeated, "klever7-klever7", "k7m-k7m-k7m-k7m"
        )

    def test_good_passwords_with_separators(self):
        self.assert_problem(
            None,
            "correct-horse-battery",
            "wolf_table_green_9",
            "берёза-окно-туман",
            "синий чайник у окна",
            "магазин-берёза-7391",
            "gyzyl-alma-gök-asman",
            "ak pişik öýde ýatyr",
            "dükan-çynar-4817",
            # hardly any letters
            "?!;:%*()=+aa",
            "#7&!k%(2)=?;",
        )

    def test_a_long_password_is_accepted_and_checked_quickly(self):
        start = time.monotonic()
        self.assert_problem(None, secrets.token_hex(50_000))
        self.assert_problem(PasswordProblem.repeated, "ab7kx" * 20_000)
        self.assert_problem(None, "a" * 50_000 + "Bereza-7391-okno")
        # generous for a slow machine
        self.assertLess(time.monotonic() - start, 10)

    def test_repeated_blocks_of_every_short_text(self):
        for length in range(1, 11):
            for text in map("".join, itertools.product("ab", repeat=length)):
                expected = any(
                    (text[:size] * length)[:length] == text
                    for size in range(1, length // 2 + 1)
                )
                self.assertEqual(_is_repeated_block(text), expected, text)

    def test_product_name(self):
        self.assert_problem(
            PasswordProblem.product_name,
            "myFrigateHome1",
            "a-palantirmk-vault",
            "Palantir-tmk-99x",
            "Видеонаблюдение-7",
        )

    def test_username(self):
        self.assertEqual(
            find_password_problem("kamyljon-secret", "Kamyljon"),
            PasswordProblem.username,
        )

    def test_good_passwords(self):
        self.assert_problem(
            None,
            "Tr33house-Paprika!",
            "Bereza-7391-okno",
            "correct horse battery",
            "зелёный чайник 48",
            "Gara pişik 2 sany",
        )

    def test_generated_passwords(self):
        for _ in range(500):
            self.assertIsNone(find_password_problem(secrets.token_hex(16)))

    def test_every_problem_has_a_message(self):
        self.assertEqual(set(MESSAGES), set(PasswordProblem))

    def test_every_problem_is_translated(self):
        locales = Path(__file__).parents[2] / "web/public/locales"
        if not locales.is_dir():
            self.skipTest("the interface is not part of this image")

        for language in ("en", "ru", "tk"):
            settings = json.loads(
                (locales / language / "views/settings.json").read_text("utf-8")
            )
            reasons = settings["users"]["dialog"]["passwordSetting"]["reasons"]
            self.assertEqual(set(reasons), {p.value for p in PasswordProblem})


if __name__ == "__main__":
    unittest.main()
