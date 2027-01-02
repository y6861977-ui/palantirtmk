"""Refuse passwords that are easy to guess. Works without Internet.

A password is measured by how much of it is left when everything predictable
counts as one character: a common word, a year, a row of keys, or a run like 1234. That
way a short built-in list covers their combinations as well.
"""

import re
from collections.abc import Callable
from enum import StrEnum

MIN_PASSWORD_LENGTH = 12

# what is left of a password must be at least this long
MIN_UNPREDICTABLE_LENGTH = 6

# "ababababab12" is as weak as a repeated character
MIN_DIFFERENT_CHARACTERS = 5

# runs of keys, and shares of them, count as one character from this length on
MIN_RUN_LENGTH = 3


class PasswordProblem(StrEnum):
    """Why a password is refused. The interface translates the value."""

    empty = "empty"
    too_short = "too_short"
    repeated = "repeated"
    predictable = "predictable"
    product_name = "product_name"
    username = "username"


MESSAGES = {
    PasswordProblem.empty: "Password cannot be empty",
    PasswordProblem.too_short: (
        f"Password must be at least {MIN_PASSWORD_LENGTH} characters long"
    ),
    PasswordProblem.repeated: (
        "Password repeats the same characters; choose a less predictable password"
    ),
    PasswordProblem.predictable: (
        "Password is too common or simple; choose a less predictable password"
    ),
    PasswordProblem.product_name: "Password must not contain the product name",
    PasswordProblem.username: "Password must not contain the username",
}

# names of the product and what it is called in the interface and in shops
PRODUCT_WORDS = (
    "frigate",
    "palantir",
    "палантир",
    "видеонаблюдение",
    "videonablyudenie",
    "videonabludenie",
    "wideogozegcilik",
    "wideogözegçilik",
)

# words people start with when they need a password for cameras or for a shop
COMMON_WORDS = (
    # English
    *("password", "passwort", "passw0rd", "pass", "administrator", "admin"),
    *("welcome", "letmein", "changeme", "iloveyou", "whatever", "trustno1"),
    *("monkey", "football", "baseball", "dragon", "superman", "sunshine"),
    *("princess", "master", "secret", "login", "user", "root", "guest"),
    *("security", "camera", "video", "kamera", "shop", "store", "office"),
    # Russian, also in Latin letters and typed on the English layout
    *("пароль", "parol", "gfhjkm", "админ", "администратор", "камера"),
    *("видео", "магазин", "magazin", "склад", "sklad", "касса", "kassa"),
    *("охрана", "ohrana", "офис", "привет", "privet", "любовь", "секрет"),
    # Turkmen, and names of places
    *("dukan", "dükan", "market", "açarsöz", "acarsoz", "gorag", "salam"),
    *("turkmenistan", "türkmenistan", "туркменистан", "turkmen", "туркмен"),
    *("ashgabat", "aşgabat", "asgabat", "ашхабад", "ашгабат"),
)

YEAR = r"(?:19|20)\d\d"

_KEY_ROWS = (
    "1234567890-=",
    "qwertyuiop[]",
    "asdfghjkl;'",
    "zxcvbnm,./",
    "йцукенгшщзхъ",
    "фывапролджэ",
    "ячсмитьбю.",
    # Turkmen
    "äwertyuiopňö",
    "asdfghjklžü",
    "çýbnm",
    # the columns: 1qaz 2wsx
    *("1qaz", "2wsx", "3edc", "4rfv", "5tgb", "6yhn", "7ujm", "8ik,", "9ol."),
    *("1йфя", "2цыч", "3увс", "4кам", "5епи", "6нрт", "7гоь", "8шлб", "9щдю"),
    # the number pad
    *("147", "258", "369"),
)

_NEIGHBOURS = {
    pair for row in _KEY_ROWS for a, b in zip(row, row[1:]) for pair in ((a, b), (b, a))
}

# a year is as easy to guess as a word
_WORDS = re.compile(
    "|".join((*sorted(map(re.escape, COMMON_WORDS), key=len, reverse=True), YEAR))
)


def find_password_problem(
    password: str, username: str | None = None
) -> PasswordProblem | None:
    """Return why a new password is refused, or None when it is good enough.

    Length helps more than special characters, so none are demanded:
    https://pages.nist.gov/800-63-3/sp800-63b.html
    """
    if not password:
        return PasswordProblem.empty

    if len(password) < MIN_PASSWORD_LENGTH:
        return PasswordProblem.too_short

    lowered = password.lower().replace("ё", "е")

    # 1-2-3-4 is no better than 1234
    letters = "".join(c for c in lowered if c.isalnum())
    symbols = {c for c in lowered if not c.isalnum()}

    if (
        len(set(lowered)) < MIN_DIFFERENT_CHARACTERS
        or _is_repeated_block(lowered)
        # a password of symbols is not judged by the few letters in it
        or (2 * len(letters) >= len(lowered) and _is_repeated_block(letters))
    ):
        return PasswordProblem.repeated

    if any(word in letters for word in PRODUCT_WORDS):
        return PasswordProblem.product_name

    if username and len(username) >= 3 and username.lower() in lowered:
        return PasswordProblem.username

    # without separators, each kind of them counts once
    unpredictable = min(
        _unpredictable_length(lowered),
        _unpredictable_length(letters) + len(symbols),
    )

    if unpredictable < MIN_UNPREDICTABLE_LENGTH:
        return PasswordProblem.predictable

    return None


def _is_repeated_block(text: str) -> bool:
    """Whether the text is one block over and over, such as klever7klever7.

    Uses the prefix function, whose time grows only linearly with the length.
    """
    if not text:
        return False

    # borders[i]: how long a start of the text is that also ends at i
    borders = [0] * len(text)

    for i in range(1, len(text)):
        size = borders[i - 1]

        while size and text[i] != text[size]:
            size = borders[size - 1]

        borders[i] = size + 1 if text[i] == text[size] else 0

    return 2 * (len(text) - borders[-1]) <= len(text)


def _unpredictable_length(text: str) -> int:
    """Length of the text when each common word, year, and run counts as one."""
    # a line break is no neighbour of any character
    text = _WORDS.sub("\n", text)
    length = 0
    start = 0

    while start < len(text):
        end = max(_run_end(text, start, step) for step in (_same, _up, _down, _keys))
        # shorter runs are found in any good password
        start = end if end - start >= MIN_RUN_LENGTH else start + 1
        length += 1

    return length


def _run_end(text: str, start: int, follows: Callable[[str, str], bool]) -> int:
    end = start + 1

    while end < len(text) and follows(text[end - 1], text[end]):
        end += 1

    return end


def _same(a: str, b: str) -> bool:
    return a == b


def _up(a: str, b: str) -> bool:
    return ord(b) - ord(a) == 1 or (a, b) == ("9", "0")


def _down(a: str, b: str) -> bool:
    return ord(a) - ord(b) == 1 or (a, b) == ("0", "9")


def _keys(a: str, b: str) -> bool:
    return (a, b) in _NEIGHBOURS
