"""Acceptance of the action log on a running system (docs/product/action-log.md, part 9).

Does every kind of action from the document as an administrator, a viewer, a
person with a role for one camera, and without signing in. Remembers what it
really did and compares that with the log in both directions: every action has
its entry with the right name, camera, time, start, and end, and there is no
entry for something that was not done. The result is a table in Russian.

Needs Python 3.11 and nothing else. The password is asked for, or taken from the
variable ACCEPTANCE_PASSWORD, so that it does not end up in the shell history:

    python testing-scripts/action_log_acceptance.py https://192.168.1.10:8971

    # also the failures: restart, hard kill, locked log, full disk, old copy
    python testing-scripts/action_log_acceptance.py https://localhost:8971 \
        --container frigate --internal http://localhost:5000

    # only reading, for a system that others are using
    python testing-scripts/action_log_acceptance.py https://192.168.1.10:8971 \
        --reading --refused seller

    # remove what an interrupted run has left behind; asks first
    python testing-scripts/action_log_acceptance.py https://192.168.1.10:8971 --clean

The exit code is 0 when everything that was tried is right, 1 when something is
wrong, and 2 when nothing is wrong but the main points could not be tried.

The chain of the entries is computed again here, from the entries and the rule in
part 4 of the document, and compared with the newest hash the log showed at many
moments of the run. A log that was rewritten as a whole before the run looks
right; to notice that, pass the number and the hash from an earlier report or
CSV file with --known NUMBER:HASH.

Nobody else may work under the name of the administrator meanwhile: entries of
that name that the script did not cause count as failed. Entries of other people
are listed, and the code is 2, because only they can say whether they did that.
The same goes for entries the log lost before the run, and for an address in the
entries that this computer does not know as its own (--my-address).

What it changes: it makes its own users, a role, two switched off cameras, short
exports, a case, and an event, and removes them at the end. The entries stay in
the log, because nobody can delete them. It deletes no video of yours unless
--delete-video is given. With --container it restarts and kills that container.
The full disks and the old copy are tried in a second container that keeps
everything in memory; the log and the archive of the first are never replaced.
"""

import argparse
import base64
import contextlib
import csv
import getpass
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import textwrap
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit

PASSED, FAILED, NOT_TRIED = "прошло", "НЕ ПРОШЛО", "не проверено"

# the clock of the server is known to a second only
SLACK_MS = 2500
# a viewing group ends after this silence, and ended groups are looked for every
# 30 seconds
GROUP_SECONDS = 600
SWEEP_SECONDS = 40
HOUR_MS = 3_600_000
# a group never lasts longer than this, also without any silence
GROUP_MAX_MS = HOUR_MS
LOG_PATH = "/config/action_log/action_log.db"
# nobody has recordings from 2001, so a deletion there deletes nothing
LONG_AGO = 978_307_200

# what the program writes by itself at any time
SYSTEM_ACTIONS = {
    "log.check",
    "log.checkpoint",
    "log.gap",
    "log.integrity_failed",
    "system.start",
    "system.stop",
}

CSV_COLUMNS = [
    "seq",
    "time",
    "utc_offset",
    "actor_kind",
    "actor",
    "role",
    "ip",
    "via",
    "action",
    "phase",
    "result",
    "camera",
    "object_id",
    "range_start",
    "range_end",
    "request_id",
    "details",
]

# what the hash of an entry covers, besides the hash of the entry before it
HASHED = ["ts_ms", *(n for n in CSV_COLUMNS if n not in ("time", "utc_offset"))]
GENESIS = "0" * 64
# shown instead of characters that could confuse a reader; the hash covers the
# characters that were there before
REPLACED = "\ufffd"

# rules of the document this script has no test for; the table says so
UNCHECKED = (
    (
        "Много неудачных входов: ограничение и сводная запись",
        "проверка закрыла бы вход с этого адреса",
    ),
    (
        "Описания событий от AI пишутся как отправка кадров",
        "скрипт не отправляет кадры внешней службе",
    ),
    (
        "Экспорт, прерванный отключением: конец дописан после запуска",
        "отключение проверяется без идущего экспорта",
    ),
    (
        "Пределы: 10 000 групп и 5 000 записей в памяти",
        "нужны тысячи разных запросов подряд",
    ),
    (
        "Выход при полном диске помнится после перезапуска",
        "в этом скрипте такой проверки нет",
    ),
    (
        "Запас места 64 МБ: возвращён и вырос снова",
        "проверяется только отказ, когда места нет совсем",
    ),
    ("Поиск камеры Reolink: проверка камеры", "нужна такая камера"),
    ("Ежедневная проверка цепочки после 03:00", "нужно ждать ночи"),
)

FIELD_NAMES = {
    "actor_kind": "вид пользователя",
    "actor": "имя",
    "role": "роль",
    "ip": "адрес",
    "via": "способ",
    "phase": "начало/конец",
    "result": "итог",
    "camera": "камера",
    "object_id": "объект",
    "range_start": "начало отрезка",
    "range_end": "конец отрезка",
    "details": "подробности",
    "ts_ms": "время",
}


class NotTried(Exception):
    """This cannot be tried here; the text says why."""


class Trouble(Exception):
    """A step cannot go on. The text is ours, so the report may show it."""


def reason(err: Exception) -> str:
    """Name an error for the report.

    The text of a foreign error can hold an answer of the server, a path, or an
    address, so only its kind and the line of this script are named.
    """
    if isinstance(err, (Trouble, NotTried)):
        return str(err)
    lines = [
        frame.lineno
        for frame in traceback.extract_tb(err.__traceback__)
        if os.path.basename(frame.filename) == os.path.basename(__file__)
    ]
    return f"{type(err).__name__}, строка {lines[-1] if lines else '?'}"


@dataclass
class Row:
    """One line of the table; a core row that stays open decides the exit code."""

    title: str
    core: bool = False
    problems: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    checks: int = 0

    @property
    def result(self) -> str:
        if self.problems:
            return FAILED
        return NOT_TRIED if self.skipped or not self.checks else PASSED

    @property
    def text(self) -> str:
        parts = [*self.problems, *self.skipped, *self.notes]
        shown = "; ".join(parts[:6])
        return f"{shown}; и ещё {len(parts) - 6}" if len(parts) > 6 else shown


@dataclass(frozen=True)
class Person:
    """Who an entry must name."""

    kind: str
    name: str | None = None
    role: str | None = None


NOBODY = Person("unknown")
INTERNAL = Person("internal_port")
MQTT = Person("mqtt")


@dataclass
class Expected:
    """An entry that must be there, or a start and its finish.

    Attributes:
        begin_ms, end_ms: When it was done, by the clock of the server.
        until_ms: When the finish was there at the latest.
        details: Fields the details must have with these values.
        end_details: The same for the finish.
        shared: Requests like this one share an entry. It may be missing only
            when the log holds the entry of the group this one belongs to.
        any_ip: The address the server saw is not known.
        late: The finish follows after the silence of a group.
        requests: For a late finish, how many requests there were at most.
    """

    row: Row
    what: str
    person: Person
    action: str
    begin_ms: int
    end_ms: int
    pair: bool = False
    until_ms: int = 0
    # several when the answer does not tell which one is right
    result: str | tuple[str, ...] = "ok"
    end_result: str = "ok"
    via: str = "web"
    camera: str | None = None
    object_id: Any = None
    any_object: bool = False
    range_ms: tuple[int, int] | None = None
    any_range: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    end_details: dict[str, Any] = field(default_factory=dict)
    shared: bool = False
    any_ip: bool = False
    late: Row | None = None
    requests: int = 0

    def differences(self, entry: dict[str, Any], ip: str | None) -> list[str]:
        """The fields of a start or single entry that are wrong."""
        wanted: dict[str, Any] = {
            "actor_kind": self.person.kind,
            "actor": self.person.name,
            "role": self.person.role,
            "via": self.via,
            "phase": "start" if self.pair or self.late else "single",
            "camera": self.camera,
        }
        if self.person.kind != "mqtt" and ip is not None and not self.any_ip:
            wanted["ip"] = ip
        elif self.person.kind == "internal_port" and not entry["ip"]:
            # unknown to us, but the program must know it
            wanted["ip"] = "?"
        if not self.any_object:
            wanted["object_id"] = self.object_id
        if not self.any_range:
            wanted["range_start"], wanted["range_end"] = self.range_ms or (None, None)
        wrong = [name for name, value in wanted.items() if entry[name] != value]
        results = (self.result,) if isinstance(self.result, str) else self.result
        if entry["result"] not in results:
            wrong.append("result")
        if not _holds(entry["details"], self.details):
            wrong.append("details")
        if not self.begin_ms - SLACK_MS <= entry["ts_ms"] <= self.end_ms + SLACK_MS:
            wrong.append("ts_ms")
        return wrong


def _holds(details: dict[str, Any] | None, wanted: dict[str, Any]) -> bool:
    """Compare the wanted fields; a function as the value is a test of its own."""
    found = details or {}
    return all(
        value(found.get(name)) if callable(value) else found.get(name) == value
        for name, value in wanted.items()
    )


@dataclass(frozen=True)
class Comparison:
    """What is left after every expected entry has found its own.

    Attributes:
        invented: Entries of our people or our address for nothing we did.
        others: Entries of other people, or that came over MQTT.
        system: Entries of the program itself.
    """

    invented: list[dict[str, Any]]
    others: list[dict[str, Any]]
    system: list[dict[str, Any]]


def describe(entry: dict[str, Any]) -> str:
    """Name an entry in a few words, for the table."""
    who = entry["actor"] or entry["actor_kind"]
    where = f", {entry['camera']}" if entry["camera"] else ""
    return (
        f"№ {entry['seq']} {entry['action']} ({who}{where}, "
        f"{entry['phase']}, {entry['result']})"
    )


def compare(
    expected: list[Expected],
    entries: list[dict[str, Any]],
    names: set[str],
    ip: str | None,
    history: list[dict[str, Any]] | None = None,
    silence_ms: float = GROUP_SECONDS * 1000,
) -> Comparison:
    """Give every expected entry its own entry of the log; write down problems.

    Args:
        expected: What was done, in order.
        entries: The entries of that time, oldest first.
        names: The people the script acts as.
        ip: The address the server sees the script at.
        history: The entries of the last hour before that time.
        silence_ms: A group ends after this much silence.
    """
    free = {entry["seq"]: entry for entry in entries}
    everything = [*(history or []), *entries]

    for item in expected:
        item.row.checks += 1
        candidates = [e for e in free.values() if e["action"] == item.action]
        match = next((e for e in candidates if not item.differences(e, ip)), None)
        if match is None:
            if item.shared:
                _check_group(item, expected, everything, ip, silence_ms)
            else:
                item.row.problems.append(_missing(item, candidates, ip))
            continue
        del free[match["seq"]]
        if item.pair or item.late:
            _match_finish(item, match, free)

    invented, others, system = [], [], []
    for entry in free.values():
        nameless = entry["actor_kind"] in ("unknown", "internal_port")
        if entry["actor_kind"] == "system":
            # the program itself does nothing else
            known = entry["action"] in SYSTEM_ACTIONS
            (system if known else invented).append(entry)
        elif entry["actor"] in names or (nameless and entry["ip"] == ip):
            invented.append(entry)
        else:
            others.append(entry)
    return Comparison(invented, others, system)


def _check_group(
    item: Expected,
    expected: list[Expected],
    entries: list[dict[str, Any]],
    ip: str | None,
    silence_ms: float,
) -> None:
    """An entry is missing: find the one of the group this request belongs to.

    Without such an entry it is a problem. When the entry is there, but nothing
    shows that the group still lasted, the row is not passed either: others can
    have kept the group alive, which the log does not say.
    """
    at = item.begin_ms
    before = [entry for entry in entries if entry["ts_ms"] <= item.end_ms + SLACK_MS]
    first = max(
        (
            entry["ts_ms"]
            for entry in before
            if entry["action"] == item.action
            and set(item.differences(entry, ip)) <= {"ts_ms"}
        ),
        default=None,
    )
    # a group ends at the latest with the program itself
    started = max(
        (entry["ts_ms"] for entry in before if entry["action"] == "system.start"),
        default=0,
    )
    if first is None or first < started or at - first > GROUP_MAX_MS + SLACK_MS:
        item.row.problems.append(_missing(item, [], ip))
        return

    def key(other: Expected) -> tuple[Any, ...]:
        return (
            *(other.action, other.person, other.via, other.camera),
            *(other.result, other.object_id, sorted(other.details.items())),
        )

    asked = sorted(
        other.begin_ms
        for other in expected
        if other.shared and first < other.begin_ms <= at and key(other) == key(item)
    )
    for earlier, later in zip([first, *asked], [*asked, at]):
        if later - earlier > silence_ms + SLACK_MS:
            # the exit code must not say that all is well
            item.row.core = True
            item.row.skipped.append(
                f"{item.what}: своей записи нет, последняя такая сделана "
                f"{(at - first) / 60_000:.0f} мин назад; подождите "
                f"{silence_ms / 60_000:.0f} мин и запустите снова"
            )
            return


# the program keeps this text, with the space, instead of details with a secret
HIDDEN_DETAILS, HIDDEN_TEXT = {"_redacted": True}, '{"_redacted": true}'


def canonical(value: Any) -> str:
    """The form of JSON the hash is computed from (part 4 of the document)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Link:
    """An entry as its hash covers it.

    Attributes:
        text: The entry in the canonical form.
        lost_to: The last lost number, when the entry records a loss.
        exact: False when characters of the entry are not shown as stored.
    """

    seq: int
    text: str
    lost_to: int | None
    exact: bool


def link(entry: dict[str, Any]) -> Link:
    """Prepare an entry of the API for the chain."""
    values = {name: entry[name] for name in HASHED}
    details = entry["details"]
    if details is not None:
        # stored as text, and that text is what the hash covers
        values["details"] = (
            HIDDEN_TEXT if details == HIDDEN_DETAILS else canonical(details)
        )
    loss = entry["action"] == "log.integrity_failed"
    return Link(
        seq=entry["seq"],
        text=canonical({"v": 1, **values}),
        lost_to=(details or {}).get("lost_to") if loss else None,
        exact=REPLACED not in json.dumps(entry, ensure_ascii=False),
    )


def texts(value: Any) -> Iterator[str]:
    """Every text in an entry, as it is and not as JSON writes it."""
    match value:
        case str():
            yield value
        case dict():
            for name, item in value.items():
                yield str(name)
                yield from texts(item)
        case list():
            for item in value:
                yield from texts(item)


_ADDRESS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*)://")
# a login in front of an address, also without a scheme
_LOGIN = re.compile(r"[^\s:/@]+:[^\s@]+@[^\s@]")

# an address in numbers, which the program removes from names of cameras
_NUMBERS = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")


def leak(entry: dict[str, Any], values: Iterable[str]) -> str | None:
    """Name what must not stand in an entry: "secret", "address", or "web".

    "web" is a plain web address, which a person can have typed into a name.
    """
    found = None
    for text in texts(entry):
        if any(value in text for value in values):
            return "secret"
        if _LOGIN.search(text):
            found = "address"
        for scheme in _ADDRESS.findall(text):
            if scheme.lower() not in ("http", "https"):
                found = "address"
            else:
                found = found or "web"
    return found


def passwords_in(settings: str) -> set[str]:
    """The passwords and keys in the text of the settings file."""
    found = set()
    for line in settings.splitlines():
        for pattern in (r"://[^\s:/@]*:(\S+)@", r"://[^\s:/@]*:([^\s@]+)@"):
            for value in re.findall(pattern, line):
                found |= {value, unquote(value)}
        named = re.match(
            r"(?i)[\s-]*[\"']?[\w-]*(?:password|passwd|pwd|secret|token|api_key)"
            r"[\"']?\s*:\s+(\"[^\"]*\"|'[^']*'|[^\s#]\S*)",
            line,
        )
        if named:
            found.add(named[1].strip("\"'"))
    # a name in braces stands for a value the file does not hold
    return {value for value in found if value and "{" not in value}


def can_be_searched(value: str) -> bool:
    """Whether a password cannot be an ordinary word of the log, like "admin"."""
    return len(value) >= 6 and not re.fullmatch(r"[a-z]+|[A-Z]?[a-z]+", value)


class Chain:
    """The heads the log has shown, and the same computed from the entries.

    The program checks its chain itself; this does not ask it. The entries are
    computed from number 1 on and must lead to every head that was seen: the
    newest entry at many moments of the run, the closing lines of the CSV files,
    and heads the operator has kept from earlier.
    """

    def __init__(self, known: Iterable[tuple[int, str]] = ()) -> None:
        self.heads: dict[int, str] = {}
        self.given = set()
        self.problems: list[str] = []
        for seq, value in known:
            self.given.add(seq)
            self.see(seq, value)

    def see(self, seq: int, value: str) -> None:
        """Remember the newest entry and its hash."""
        if self.heads.setdefault(seq, value) != value:
            text = f"запись № {seq} показана с другим хешем, чем раньше"
            if text not in self.problems:
                self.problems.append(text)

    def check(self, links: list[Link], row: Row) -> None:
        """Compute the hashes again and write into the row what is wrong."""
        row.checks += 1
        row.problems += self.problems
        value, number, right = GENESIS, 0, 0
        broken = False
        inexact = [item.seq for item in links if not item.exact]
        seen = set()
        for item in links:
            if item.seq != number + 1 and item.lost_to != item.seq - 1:
                row.problems.append(
                    f"записей № {number + 1}-{item.seq - 1} нет, и пропажа не записана"
                )
            value = hashlib.sha256((value + item.text).encode()).hexdigest()
            number = item.seq
            seen.add(number)
            if number not in self.heads or broken:
                continue
            if self.heads[number] == value:
                right = number
                continue
            broken = True
            place = f"между № {right + 1} и № {number}"
            hidden = [seq for seq in inexact if right < seq <= number]
            if hidden:
                row.skipped.append(
                    f"{place} есть записи с недопустимыми знаками "
                    f"(№ {hidden[0]}), по ним цепочку не пересчитать"
                )
            else:
                row.problems.append(
                    f"цепочка не сходится: {place} запись изменена, удалена "
                    f"или добавлена"
                )
        gone = sorted(set(self.heads) - seen)
        if gone:
            row.problems.append(f"записи № {gone[0]}, известной раньше, больше нет")
        row.notes.append(
            f"пересчитано записей: {len(links)}, сверено с отметками: "
            f"{len(set(self.heads) & seen)}"
        )
        first = min(self.heads, default=0)
        row.notes.append(
            f"самая старая отметка № {first}"
            + ("" if self.given else ", сделана этим запуском")
            + "; журнал, целиком переписанный до неё, так не заметить (--known)"
        )


def _missing(item: Expected, candidates: list[dict[str, Any]], ip: str | None) -> str:
    close = [
        (item.differences(entry, ip), entry)
        for entry in candidates
        if entry["phase"] != "finish"
    ]
    if close:
        wrong, entry = min(close, key=lambda pair: len(pair[0]))
        if len(wrong) <= 2:
            fields = ", ".join(FIELD_NAMES[name] for name in wrong)
            return f"{item.what}: в записи № {entry['seq']} неверно: {fields}"
    return f"{item.what}: записи {item.action} нет"


def _match_finish(
    item: Expected, start: dict[str, Any], free: dict[int, dict[str, Any]]
) -> None:
    row = item.late or item.row
    row.checks += item.late is not None
    finish = next(
        (
            entry
            for entry in free.values()
            if entry["phase"] == "finish"
            and entry["request_id"] == start["request_id"]
            and entry["action"] == start["action"]
        ),
        None,
    )
    if finish is None:
        row.problems.append(f"{item.what}: есть начало № {start['seq']}, нет конца")
        return
    del free[finish["seq"]]

    same = ("actor_kind", "actor", "role", "ip", "via", "camera", "object_id")
    wrong = [
        name
        for name in (*same, "range_start", "range_end")
        if finish[name] != start[name]
    ]
    if finish["seq"] < start["seq"]:
        wrong.append("phase")
    if finish["result"] != item.end_result:
        wrong.append("result")
    details = finish["details"] or {}
    if not _holds(details, item.end_details):
        wrong.append("details")
    if item.late:
        last = details.get("last_request_ms") or 0
        if not item.end_ms - SLACK_MS <= last <= item.until_ms + SLACK_MS:
            wrong.append("ts_ms")
        if not 1 <= (details.get("requests") or 0) <= item.requests:
            wrong.append("details")
    elif not (
        start["ts_ms"] <= finish["ts_ms"] <= max(item.end_ms, item.until_ms) + SLACK_MS
    ):
        wrong.append("ts_ms")
    if wrong:
        fields = ", ".join(FIELD_NAMES[name] for name in dict.fromkeys(wrong))
        row.problems.append(
            f"{item.what}: в записи о конце № {finish['seq']} неверно: {fields}"
        )


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes
    cookies: dict[str, str]
    begin_ms: int
    end_ms: int
    seconds: float

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class Site:
    """The program as a browser sees it, with one session per person."""

    def __init__(self, address: str) -> None:
        parts = urlsplit(address if "://" in address else f"https://{address}")
        self.tls = parts.scheme == "https"
        host = parts.hostname or "localhost"
        # Windows tries IPv6 first and loses two seconds with every request
        self.host = "127.0.0.1" if host == "localhost" else host
        self.port = parts.port or (443 if self.tls else 80)
        self.base = parts.path.rstrip("/")
        self.cookies: dict[str | None, str] = {}
        # the address this computer has on the way to the server
        self.own_ip: str | None = None
        # server clock minus ours
        self.offset_ms = 0
        # the certificate of a new installation is its own
        self.context = ssl.create_default_context()
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE

    def now_ms(self) -> int:
        return int(time.time() * 1000) + self.offset_ms

    def read_clock(self) -> None:
        """Learn the clock of the server at the moment its second changes."""
        earlier = None
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            date = self.call(None, "GET", "/login").headers.get("date")
            if date is None:
                return
            now = int(time.time() * 1000)
            server = int(parsedate_to_datetime(date).timestamp() * 1000)
            if earlier is not None and server != earlier:
                self.offset_ms = server - now
                return
            earlier = server
            time.sleep(0.05)

    def call(
        self,
        who: str | None,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: dict[str, str] | None = None,
        first_bytes: int | None = None,
        timeout: float = 60,
    ) -> Answer:
        """Send a request; with first_bytes hang up after that many bytes."""
        lines = {"X-CSRF-TOKEN": "1", "X-Cache-Bypass": "1", **(headers or {})}
        if who in self.cookies:
            lines["Cookie"] = self.cookies[who]
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            lines["Content-Type"] = "application/json"
        connection: http.client.HTTPConnection
        if self.tls:
            connection = http.client.HTTPSConnection(
                self.host, self.port, timeout=timeout, context=self.context
            )
        else:
            connection = http.client.HTTPConnection(
                self.host, self.port, timeout=timeout
            )
        begin_ms, began = self.now_ms(), time.monotonic()
        try:
            connection.request(method, self.base + path, data, lines)
            if connection.sock is not None:
                self.own_ip = connection.sock.getsockname()[0]
            response = connection.getresponse()
            if first_bytes is None:
                content = response.read()
            else:
                content = response.read1(first_bytes)
            cookies = {}
            for line in response.headers.get_all("Set-Cookie") or []:
                name, _, value = line.partition(";")[0].partition("=")
                cookies[name.strip()] = value
            return Answer(
                response.status,
                {name.lower(): value for name, value in response.getheaders()},
                content,
                cookies,
                begin_ms,
                self.now_ms(),
                time.monotonic() - began,
            )
        finally:
            connection.close()

    def keep_session(self, who: str, answer: Answer) -> None:
        held = dict(
            part.split("=", 1)
            for part in self.cookies.get(who, "").split("; ")
            if "=" in part
        )
        held.update(answer.cookies)
        self.cookies[who] = "; ".join(f"{k}={v}" for k, v in held.items() if v)

    def sign_in(self, who: str, password: str) -> Answer:
        answer = self.call(
            None, "POST", "/api/login", {"user": who, "password": password}
        )
        if answer.ok:
            self.cookies.pop(who, None)
            self.keep_session(who, answer)
        return answer

    def websocket(
        self,
        who: str | None,
        path: str,
        messages: tuple[tuple[str, Any], ...] = (),
        wait: float = 1.0,
    ) -> Answer:
        """Connect like a browser, send commands, and hang up."""
        begin_ms, began = self.now_ms(), time.monotonic()
        raw = socket.create_connection((self.host, self.port), 20)
        connection = (
            self.context.wrap_socket(raw, server_hostname=self.host)
            if self.tls
            else raw
        )
        with connection:
            host = f"{self.host}:{self.port}"
            lines = {
                "Host": host,
                "Origin": f"{'https' if self.tls else 'http'}://{host}",
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
            }
            if who in self.cookies:
                lines["Cookie"] = self.cookies[who]
            head = "".join(f"{name}: {value}\r\n" for name, value in lines.items())
            connection.sendall(f"GET {self.base}{path} HTTP/1.1\r\n{head}\r\n".encode())
            status = int(connection.recv(4096).split()[1])
            if status == 101:
                for topic, payload in messages:
                    connection.sendall(_frame({"topic": topic, "payload": payload}))
                time.sleep(wait)
        return Answer(
            status, {}, b"", {}, begin_ms, self.now_ms(), time.monotonic() - began
        )


def _frame(message: dict[str, Any]) -> bytes:
    """One masked text frame, as a client has to send it."""
    data = json.dumps(message).encode()
    size = len(data)
    length = bytes([0x80 | size]) if size < 126 else b"\xfe" + struct.pack(">H", size)
    mask = os.urandom(4)
    return b"\x81" + length + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def publish_mqtt(address: str, topic: str, payload: str) -> None:
    """Send one message to a broker without a password (MQTT 3.1.1)."""

    def text(value: str) -> bytes:
        return struct.pack(">H", len(value.encode())) + value.encode()

    def packet(kind: int, body: bytes) -> bytes:
        size, length = len(body), b""
        while True:
            size, digit = divmod(size, 128)
            length += bytes([digit | (0x80 if size else 0)])
            if not size:
                return bytes([kind]) + length + body

    host, _, port = address.partition(":")
    with socket.create_connection((host, int(port or 1883)), 10) as connection:
        connection.sendall(
            packet(0x10, text("MQTT") + b"\x04\x02\x00\x1e" + text("acceptance"))
        )
        if connection.recv(4)[-1:] != b"\x00":
            raise NotTried("брокер MQTT не принял соединение без пароля")
        connection.sendall(packet(0x30, text(topic) + payload.encode()))
        time.sleep(1)
        connection.sendall(b"\xe0\x00")


def read_pages(
    site: Site,
    who: str,
    after: int = 0,
    asked: Callable[[Answer], None] = lambda answer: None,
) -> Iterator[list[dict[str, Any]]]:
    """All entries after a number, newest first, page by page."""
    before = None
    while True:
        query = {"limit": 200, **({"before_seq": before} if before else {})}
        answer = site.call(who, "GET", f"/api/action_log?{urlencode(query)}")
        page = answer.json()
        if not answer.ok or not isinstance(page, dict):
            raise Trouble(f"журнал не читается: {answer.status}")
        asked(answer)
        yield [entry for entry in page["entries"] if entry["seq"] > after]
        before = page["next_before_seq"]
        if before is None or page["entries"][-1]["seq"] <= after:
            return


def docker(*arguments: str, check: bool = True, timeout: float = 180) -> str:
    """Run docker and return what it printed."""
    result = subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if check and result.returncode:
        print(result.stderr.strip()[-300:], file=sys.stderr)
        raise Trouble(f"docker {arguments[0]}: не выполнено, код {result.returncode}")
    return result.stdout + result.stderr


class Table:
    """The rows, in the order they were begun."""

    def __init__(self) -> None:
        self.rows: list[Row] = []
        # never shown, wherever they come from
        self.secrets: list[str] = []

    @contextmanager
    def row(self, title: str, core: bool = False) -> Iterator[Row]:
        """Try something; whatever goes wrong becomes a line, not a crash."""
        row = Row(title, core)
        self.rows.append(row)
        print(f"... {title}", flush=True)
        try:
            yield row
        except NotTried as err:
            row.skipped.append(str(err))
        except Exception as err:  # noqa: BLE001
            row.problems.append(f"проверка прервана: {reason(err)}")

    def text(self, row: Row) -> str:
        """The explanation of a row, without passwords and addresses."""
        text = re.sub(r"\w+://\S+", "<адрес>", row.text)
        for value in self.secrets:
            text = text.replace(value, "<скрыто>") if value else text
        return text

    def verdict(self) -> int:
        """The exit code: 1 something is wrong, 2 the main points are open."""
        if self.count(FAILED):
            return 1
        open_rows = [row for row in self.rows if row.core and row.result != PASSED]
        return 2 if open_rows or not self.count(PASSED) else 0

    def note_not_tried(self, title: str, why: str) -> None:
        self.rows.append(Row(title, skipped=[why]))

    def count(self, result: str) -> int:
        return sum(row.result == result for row in self.rows)

    def summary(self) -> str:
        return (
            f"Прошло: {self.count(PASSED)}. Не прошло: {self.count(FAILED)}. "
            f"Не проверено: {self.count(NOT_TRIED)}."
        )

    def show(self) -> str:
        lines = [f"{'Итог':<13} {'Что проверяли':<46} Пояснение", "-" * 118]
        for row in self.rows:
            titles = textwrap.wrap(row.title, 45) or [""]
            texts = textwrap.wrap(self.text(row), 57) or [""]
            for index in range(max(len(titles), len(texts))):
                lines.append(
                    f"{row.result if index == 0 else '':<13} "
                    f"{titles[index] if index < len(titles) else '':<46} "
                    f"{texts[index] if index < len(texts) else ''}".rstrip()
                )
        return "\n".join([*lines, "-" * 118, self.summary()])

    def markdown(self, head: str) -> str:
        def cell(text: str) -> str:
            return text.replace("|", "\\|").replace("\n", " ")

        lines = [
            "# Приёмка журнала действий",
            "",
            head,
            "",
            f"**{self.summary()}**",
            "",
            "| № | Что проверяли | Итог | Пояснение |",
            "| --- | --- | --- | --- |",
        ]
        for number, row in enumerate(self.rows, 1):
            result = f"**{row.result}**" if row.result == FAILED else row.result
            lines.append(
                f"| {number} | {cell(row.title)} | {result} | {cell(self.text(row))} |"
            )
        return "\n".join(lines) + "\n"


def result_of(answer: Answer, issued: bool = False) -> str:
    """The result the log must give for an answer (design section 1.2)."""
    if answer.status in (401, 403):
        return "denied"
    if answer.status >= 400:
        return "error"
    return "issued" if issued else "ok"


def whole_hours(start: float, end: float) -> tuple[int, int]:
    first = int(start * 1000) // HOUR_MS * HOUR_MS
    return first, -(-int(end * 1000) // HOUR_MS) * HOUR_MS


@dataclass
class Footage:
    """Two neighboring pieces of the archive of one camera, in seconds."""

    camera: str
    start: float
    end: float


class Acceptance:
    """Does the actions and remembers them."""

    def __init__(self, options: argparse.Namespace, table: Table) -> None:
        self.options = options
        self.table = table
        self.site = Site(options.address)
        self.internal = Site(options.internal) if options.internal else None
        self.expected: list[Expected] = []
        self.chain = Chain(options.known)
        self.first_seq = 0
        self.began_ms = 0
        self.ip: str | None = None
        self.settings: dict[str, Any] = {}
        # rows that several steps write into; judged under these names
        self.signing = Row("Вход администратора")
        self.reading = Row("Чтение журнала само записывается")
        # the settings file as the administrator sees it, None when not asked for
        self.raw_settings: str | None = None
        # what must never appear in the log, nor in the report
        self.secrets = table.secrets
        self.secrets.append(options.password)
        self.last_grouped = 0.0

        run = f"acc{int(time.time()) % 10**8:x}"
        self.run = run
        self.owner = options.user
        self.admin, self.viewer, self.guard = (
            f"{run}_admin",
            f"{run}_viewer",
            f"{run}_guard",
        )
        self.guest = f"{run}_guest"
        self.role = f"{run}_role"
        self.camera_name = "Проба журнала"
        self.camera_one, self.camera_two = f"{run}_cam1", f"{run}_cam2"
        self.passwords = {
            name: f"Zq7-{secrets.token_hex(12)}"
            for name in (self.admin, self.viewer, self.guard, self.guest)
        }
        self.secrets += self.passwords.values()
        self.people = {
            self.owner: Person("user", self.owner, "admin"),
            self.admin: Person("user", self.admin, "admin"),
            self.viewer: Person("user", self.viewer, "viewer"),
            self.guard: Person("user", self.guard, self.role),
        }
        # people who must not read the log
        self.refused = [self.viewer, self.guard]
        if options.reading:
            self.admin, self.refused = self.owner, []
        self.made_users: list[str] = []
        self.made_cameras: list[str] = []
        self.made_cases: list[str] = []
        self.made_exports: list[str] = []
        self.made_events: list[str] = []
        self.made_roles: list[str] = []
        self.shown: Footage | None = None
        self.hidden: Footage | None = None
        self.late = Row("Конец просмотра и группы пишется после тишины")

    # -- helpers ---------------------------------------------------------------

    def expect(
        self,
        row: Row,
        what: str,
        who: str | Person | None,
        action: str,
        answer: Answer,
        **fields: Any,
    ) -> Expected:
        person = (
            who
            if isinstance(who, Person)
            else NOBODY
            if who is None
            else self.people[who]
        )
        item = Expected(
            row=row,
            what=what,
            person=person,
            action=action,
            begin_ms=answer.begin_ms,
            end_ms=answer.end_ms,
            # another way to the server can show it another address
            any_ip=person == INTERNAL
            and self.internal is not None
            and self.internal.host != self.site.host,
            **fields,
        )
        self.expected.append(item)
        return item

    def change(
        self,
        row: Row,
        what: str,
        who: str,
        action: str,
        method: str,
        path: str,
        body: Any = None,
        *,
        wanted: int | None = 200,
        **fields: Any,
    ) -> Answer:
        """Do something that writes a start and a finish, or one refusal."""
        answer = self.site.call(who, method, path, body)
        result = result_of(answer, action.startswith("download."))
        if result == "denied" and self.people[who].role != "admin":
            # refused before it began
            fields.pop("details", None)
            fields.pop("end_details", None)
            self.expect(row, what, who, action, answer, result="denied", **fields)
        else:
            self.expect(
                row, what, who, action, answer, pair=True, end_result=result, **fields
            )
        self.want(row, what, answer, wanted)
        return answer

    @staticmethod
    def want(row: Row, what: str, answer: Answer, status: int | None) -> None:
        """The answer itself; an unexpected refusal is a problem of its own."""
        if status is None or answer.status == status:
            return
        if status == 200 and answer.ok:
            return
        text = f"{what}: сервер ответил {answer.status}, ожидали {status}"
        if (
            status in (401, 403, 503)
            or answer.status in (401, 403)
            or answer.status >= 500
        ):
            row.problems.append(text)
        else:
            row.skipped.append(text)

    def denied(
        self, row: Row, what: str, who: str, answer: Answer, route: str, camera: Any
    ) -> None:
        """A refused reading request of the API."""
        self.want(row, what, answer, 403)
        self.expect(
            row,
            what,
            who,
            "access.denied",
            answer,
            result="denied",
            camera=camera,
            any_object=True,
            any_range=True,
            details={"method": "GET", "resource": route},
        )

    def grouped(self, item: Expected, answer: Answer, requests: int) -> None:
        """The finish of this one comes after the silence."""
        item.late = self.late
        item.until_ms = answer.end_ms
        item.requests = requests
        self.last_grouped = time.monotonic()

    def entries(self, who: str | None = None, after: int = 0) -> list[dict[str, Any]]:
        """All entries after a number, oldest first."""
        return [entry for page in self.pages(who, after) for entry in page][::-1]

    def pages(
        self, who: str | None = None, after: int = 0
    ) -> Iterator[list[dict[str, Any]]]:
        name = who or self.owner
        return read_pages(
            self.site, name, after, lambda answer: self.read_log(name, answer)
        )

    def read_log(self, who: str, answer: Answer) -> None:
        self.expect(
            self.reading,
            "Чтение журнала",
            who,
            "log.view",
            answer,
            # one entry for a group of requests
            shared=True,
        )

    def status(self, **query: Any) -> dict[str, Any]:
        path = "/api/action_log/status"
        if query:
            path += f"?{urlencode(query)}"
        answer = self.site.call(self.owner, "GET", path)
        found = answer.json()
        if not answer.ok or not isinstance(found, dict):
            raise Trouble(f"состояние журнала не читается: {answer.status}")
        if found["head"]:
            self.chain.see(found["head"]["seq"], found["head"]["hash"])
        return found

    def wait_until_up(self, seconds: float = 180) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                answer = self.site.sign_in(self.owner, self.options.password)
                if answer.ok:
                    self.expect(
                        self.signing,
                        "Вход администратора",
                        self.owner,
                        "auth.login",
                        answer,
                    )
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(1)
        raise Trouble(f"программа не ответила за {seconds:.0f} секунд")

    # -- the steps -------------------------------------------------------------

    def prepare(self) -> None:
        """Sign in, read the settings, and remember where the log is now."""
        self.site.read_clock()
        self.began_ms = self.site.now_ms()
        if self.internal:
            self.internal.offset_ms = self.site.offset_ms
        answer = self.site.sign_in(self.owner, self.options.password)
        if not answer.ok:
            raise SystemExit(f"Администратор не вошёл: ответ {answer.status}")
        status = self.status()
        if not status["head"]:
            raise SystemExit("Журнал пуст или недоступен")
        self.first_seq = status["head"]["seq"]
        self.settings = self.site.call(self.owner, "GET", "/api/config").json()

    def try_known_people(self) -> None:
        """Sign in people of the system instead of making new ones."""
        with self.table.row("Вход людей без права читать журнал") as row:
            if not self.options.refused:
                raise NotTried("имена не заданы (--refused)")
            for name in self.options.refused:
                password = os.environ.get(
                    f"ACCEPTANCE_PASSWORD_{name}"
                ) or getpass.getpass(f"Пароль {name}: ")
                self.secrets.append(password)
                answer = self.site.sign_in(name, password)
                if not answer.ok:
                    row.problems.append(f"{name} не вошёл: ответ {answer.status}")
                    continue
                role = self.site.call(name, "GET", "/api/profile").json()["role"]
                self.people[name] = Person("user", name, role)
                self.expect(row, f"Вход {name}", name, "auth.login", answer)
                self.refused.append(name)

    def find_footage(self) -> None:
        """Choose the camera the guard may see, and one that is hidden."""
        cameras = [
            name
            for name, camera in self.settings["cameras"].items()
            if camera.get("enabled", True) and not name.startswith("_")
        ]
        if self.options.camera:
            cameras.sort(key=lambda name: name != self.options.camera)
        found = [f for name in cameras if (f := self._footage(name))]
        if not found:
            raise NotTried("нет ни одной камеры с архивом")
        self.shown = found[0]
        self.hidden = next(iter(found[1:]), None)
        if self.hidden is None:
            other = next((n for n in cameras if n != found[0].camera), None)
            if other is not None:
                self.hidden = Footage(other, found[0].start, found[0].end)

    def _footage(self, camera: str) -> Footage | None:
        path = f"/api/{quote(camera)}/recordings/summary?timezone=UTC"
        days = self.site.call(self.owner, "GET", path).json()
        for day in days if isinstance(days, list) else []:
            for hour in day.get("hours", []):
                begin = datetime.fromisoformat(
                    f"{day['day']}T{int(hour['hour']):02}:00:00+00:00"
                ).timestamp()
                query = urlencode({"after": begin, "before": begin + 3600})
                rows = self.site.call(
                    self.owner, "GET", f"/api/{quote(camera)}/recordings?{query}"
                ).json()
                # the newest piece can still be moved
                rows = [
                    row
                    for row in (rows if isinstance(rows, list) else [])
                    if row["start_time"] >= begin
                    and row["end_time"] <= begin + 3600
                    and row["end_time"] * 1000 < self.site.now_ms() - 60_000
                ]
                if rows:
                    first = min(rows, key=lambda row: row["start_time"])
                    return Footage(
                        camera, int(first["start_time"]), int(first["end_time"])
                    )
        return None

    def camera(self) -> Footage:
        if self.shown is None:
            raise NotTried("нет камеры с архивом")
        return self.shown

    def other_camera(self) -> Footage:
        if self.hidden is None:
            raise NotTried("нужна вторая камера")
        return self.hidden

    def config_set(
        self,
        row: Row,
        what: str,
        data: dict[str, Any],
        topic: str | None = None,
        **f: Any,
    ) -> Answer:
        body = {"config_data": data, "requires_restart": 0}
        if topic:
            body["update_topic"] = topic
        return self.change(
            row, what, self.owner, "config.change", "PUT", "/api/config/set", body, **f
        )

    def try_users(self) -> None:
        with self.table.row("Пользователи: создание, роль, пароль, удаление") as row:
            # any camera will do here, also one without an archive
            shown = (
                self.shown.camera
                if self.shown
                else next((n for n in self.settings["cameras"] if n[0] != "_"), None)
            )
            if shown is None:
                raise NotTried("нет ни одной камеры")
            answer = self.config_set(
                row,
                "Новая роль на одну камеру",
                {"auth": {"roles": {self.role: [shown]}}},
                "config/auth",
                # without other settings of this section the section itself is new
                end_details={
                    "fields": lambda names: (
                        names in (["auth"], ["auth.roles"], [f"auth.roles.{self.role}"])
                    )
                },
            )
            if answer.ok:
                self.made_roles.append(self.role)
            for name, role in (
                (self.admin, "admin"),
                (self.viewer, "viewer"),
                (self.guard, self.role),
                (self.guest, "viewer"),
            ):
                answer = self.change(
                    row,
                    f"Создание пользователя {name}",
                    self.owner,
                    "user.create",
                    "POST",
                    "/api/users",
                    {"username": name, "password": self.passwords[name], "role": role},
                    details={"user": name, "role": role},
                )
                if answer.ok:
                    self.made_users.append(name)
            guest = f"/api/users/{self.guest}"
            self.change(
                row,
                "Смена роли",
                self.owner,
                "user.role",
                "PUT",
                f"{guest}/role",
                {"role": self.role},
                object_id=self.guest,
                details={"role": self.role},
                end_details={"old_role": "viewer", "role": self.role},
            )
            self.passwords[self.guest] = f"Zq7-{secrets.token_hex(12)}"
            self.secrets.append(self.passwords[self.guest])
            self.change(
                row,
                "Смена чужого пароля администратором",
                self.owner,
                "user.password",
                "PUT",
                f"{guest}/password",
                {"password": self.passwords[self.guest]},
                object_id=self.guest,
            )
            answer = self.change(
                row,
                "Удаление пользователя",
                self.owner,
                "user.delete",
                "DELETE",
                guest,
                object_id=self.guest,
            )
            if answer.ok:
                self.made_users.remove(self.guest)
            self.change(
                row,
                "Запрет удалить admin",
                self.owner,
                "user.delete",
                "DELETE",
                "/api/users/admin",
                wanted=403,
                object_id="admin",
            )

    def try_sign_in(self) -> None:
        with self.table.row("Вход каждого пользователя", core=True) as row:
            for name in (self.admin, self.viewer, self.guard):
                answer = self.site.sign_in(name, self.passwords[name])
                self.want(row, f"Вход {name}", answer, 200)
                if not answer.ok:
                    continue
                self.expect(row, f"Вход {name}", name, "auth.login", answer)

        with self.table.row("Неудачный вход; введённое имя не сохраняется") as row:
            wrong, typed = secrets.token_hex(10), f"typed-{secrets.token_hex(6)}"
            self.secrets += [wrong, typed]
            for name, reason in (
                (self.viewer, "invalid_password"),
                (typed, "unknown_user"),
            ):
                answer = self.site.call(
                    None, "POST", "/api/login", {"user": name, "password": wrong}
                )
                if answer.status == 429:
                    raise NotTried("слишком много попыток, повторите через 10 минут")
                self.want(row, "Неверный пароль", answer, 401)
                known = name in self.people
                self.expect(
                    row,
                    "Неверный пароль" if known else "Неизвестное имя",
                    Person("user", name) if known else NOBODY,
                    "auth.login_failed",
                    answer,
                    result="denied",
                    details={"reason": reason},
                )

        with self.table.row("Выход; украденная копия входа не работает") as row:
            name = self.viewer
            second = Site(self.options.address)
            second.offset_ms = self.site.offset_ms
            answer = second.sign_in(name, self.passwords[name])
            self.expect(row, "Второй вход", name, "auth.login", answer)
            answer = second.call(name, "GET", "/api/logout")
            self.expect(row, "Выход", name, "auth.logout", answer)
            row.checks += 1
            if second.call(name, "GET", "/api/profile").status != 401:
                row.problems.append("после выхода старая cookie ещё действует")
            answer = second.call(name, "GET", "/api/logout")
            self.expect(
                row,
                "Выход без действующего входа",
                None,
                "auth.logout",
                answer,
                result="denied",
                # one entry for an address, also of an earlier run
                shared=True,
            )

        with self.table.row("Свой пароль меняет сам пользователь") as row:
            new = f"Zq7-{secrets.token_hex(12)}"
            self.secrets.append(new)
            answer = self.change(
                row,
                "Смена своего пароля",
                self.viewer,
                "user.password",
                "PUT",
                f"/api/users/{self.viewer}/password",
                {"old_password": self.passwords[self.viewer], "password": new},
                object_id=self.viewer,
            )
            if answer.ok:
                self.passwords[self.viewer] = new
                self.site.keep_session(self.viewer, answer)

    def _streams(self, camera: str) -> str | None:
        """The name of a go2rtc stream of the camera."""
        live = self.settings["cameras"][camera].get("live") or {}
        for name in (live.get("streams") or {}).values():
            return str(name)
        streams = self.site.call(self.owner, "GET", "/api/go2rtc/streams").json()
        return camera if isinstance(streams, dict) and camera in streams else None

    def _is_silent(self, camera: str) -> bool:
        """Whether the program gets no frames from a camera right now."""
        stats = self.site.call(self.owner, "GET", "/api/stats").json()
        found = ((stats or {}).get("cameras") or {}).get(camera) or {}
        return found.get("camera_fps") == 0

    def try_live(self) -> None:
        camera = self.camera().camera
        silent = self._is_silent(camera)
        name = quote(camera)
        stream = self._streams(camera)
        ways: list[tuple[str, str, str, str]] = [
            ("latest", "Живая картинка", "web", f"/api/{name}/latest.jpg"),
            ("mjpeg", "MJPEG", "web", f"/api/{name}?fps=1&height=90"),
            ("jsmpeg", "JSMPEG", "nginx", f"/live/jsmpeg/{name}"),
            ("mse", "MSE", "nginx", f"/live/mse/api/ws?src={quote(stream or '')}"),
            (
                "webrtc",
                "WebRTC",
                "nginx",
                f"/live/webrtc/api/ws?src={quote(stream or '')}",
            ),
            ("hls", "HLS", "nginx", f"/stream/{name}/index.m3u8"),
        ]
        for kind, title, via, path in ways:
            with self.table.row(f"Просмотр вживую: {title}") as row:
                if kind in ("mse", "webrtc") and stream is None:
                    raise NotTried("у камеры нет потока go2rtc")
                for who in (self.admin, self.viewer, self.guard):
                    # twice: one entry for the group
                    for again in range(2):
                        if kind in ("jsmpeg", "mse", "webrtc"):
                            answer = self.site.websocket(who, path, wait=0.2)
                            self.want(row, title, answer, 101)
                        else:
                            answer = self.site.call(who, "GET", path, first_bytes=2000)
                            if kind == "hls" and answer.status == 404:
                                raise NotTried("программа не создаёт файлы HLS")
                            self.want(row, title, answer, 200)
                        if again:
                            continue
                        details: dict[str, Any] = {
                            "kind": kind,
                            "no_signal": True if silent else None,
                        }
                        if kind in ("mse", "webrtc"):
                            details["stream"] = stream
                        self.expect(
                            row,
                            f"{title}, {who}",
                            who,
                            "view.live",
                            answer,
                            via=via,
                            camera=camera,
                            # a notice instead of a picture counts as failed
                            result=("ok", "error") if silent else result_of(answer),
                            details=details,
                        )

        with self.table.row("Камера без сигнала отмечена в журнале") as row:
            quiet = next(
                (
                    name
                    for name, settings in self.settings["cameras"].items()
                    if settings.get("enabled", True)
                    and name != camera
                    and self._is_silent(name)
                ),
                None,
            )
            if quiet is None:
                raise NotTried("все другие камеры дают изображение")
            answer = self.site.call(
                self.admin, "GET", f"/api/{quote(quiet)}/latest.jpg"
            )
            self.want(row, "Картинка камеры без сигнала", answer, 200)
            self.expect(
                row,
                "Картинка камеры без сигнала",
                self.admin,
                "view.live",
                answer,
                camera=quiet,
                # an older picture was shown, or only a notice
                result=("ok", "error"),
                details={"kind": "latest", "no_signal": True},
            )

        with self.table.row("Чужая камера вживую: отказ и запись") as row:
            hidden = self.other_camera().camera
            name = quote(hidden)
            path = f"/api/{name}/latest.jpg"
            self.denied(
                row,
                "Картинка чужой камеры",
                self.guard,
                self.site.call(self.guard, "GET", path),
                "/{camera_name}/latest.{extension}",
                hidden,
            )
            foreign = self._streams(hidden)
            for kind, path in (
                ("jsmpeg", f"/live/jsmpeg/{name}"),
                ("mse", f"/live/mse/api/ws?src={quote(foreign or '')}"),
                ("webrtc", f"/live/webrtc/api/ws?src={quote(foreign or '')}"),
            ):
                if kind != "jsmpeg":
                    if foreign is None:
                        continue
                answer = self.site.websocket(self.guard, path, wait=0.2)
                if kind != "jsmpeg":
                    # JSMPEG connects, but gets no pictures
                    self.want(row, f"{kind} чужой камеры", answer, 403)
                self.expect(
                    row,
                    f"{kind} чужой камеры",
                    self.guard,
                    "access.denied",
                    answer,
                    result="denied",
                    via="nginx",
                    camera=hidden,
                    any_object=True,
                    details={"resource": f"/live/{kind}"},
                )

    def try_archive(self) -> None:
        footage = self.camera()
        camera, start, end = footage.camera, footage.start, footage.end
        span = whole_hours(start, end)
        with self.table.row("Архив: одна запись на час, перемотка без новых") as row:
            for who in (self.admin, self.viewer, self.guard):
                base = f"/vod/{quote(camera)}/start/{start}/end/{end}/"
                first = answer = self.site.call(who, "GET", f"{base}master.m3u8")
                self.want(row, f"Архив, {who}", answer, 200)
                requests = 1
                if answer.ok:
                    for path in self._playlist(base, answer, who):
                        answer = self.site.call(who, "GET", path)
                        requests += 1
                    # a jump inside the hour
                    middle = start + (end - start) // 2
                    answer = self.site.call(
                        who,
                        "GET",
                        f"/vod/{quote(camera)}/start/{middle}/end/{end}/master.m3u8",
                    )
                    requests += 1
                item = self.expect(
                    row,
                    f"Архив, {who}",
                    who,
                    "view.archive",
                    first,
                    camera=camera,
                    range_ms=span,
                    result=result_of(first),
                )
                if first.ok:
                    # nginx may ask for the list of files again for one request
                    self.grouped(item, answer, 3 * requests)

        with self.table.row("Чужая камера в архиве: отказ и запись") as row:
            hidden = self.other_camera()
            answer = self.site.call(
                self.guard,
                "GET",
                f"/vod/{quote(hidden.camera)}/start/{hidden.start}/end/{hidden.end}"
                "/master.m3u8",
            )
            row.checks += 1
            if answer.ok:
                row.problems.append("чужой архив открылся")
            answer.status = 403
            self.denied(
                row,
                "Архив чужой камеры",
                self.guard,
                answer,
                "/vod/{camera_name}/start/{start_ts}/end/{end_ts}",
                hidden.camera,
            )

    def _playlist(self, base: str, master: Answer, who: str) -> list[str]:
        """The addresses a player asks for next: the list and two pieces."""

        def names(text: bytes) -> list[str]:
            return [
                urljoin(base, line)
                for line in text.decode("utf-8", "replace").splitlines()
                if line and not line.startswith("#")
            ]

        paths = [urlsplit(name).path for name in names(master.body)][:1]
        if paths:
            listed = self.site.call(who, "GET", paths[0])
            paths += [urlsplit(name).path for name in names(listed.body)][:2]
        return paths

    def try_images(self) -> None:
        footage = self.camera()
        name = quote(footage.camera)
        with self.table.row("Снимки: одна запись на камеру") as row:
            for who in (self.admin, self.guard):
                answers = [
                    self.site.call(
                        who,
                        "GET",
                        f"/api/{name}/recordings/{footage.start + second}/snapshot.jpg",
                    )
                    for second in (1, 2)
                ]
                self.want(row, "Кадр из архива", answers[0], 200)
                self.expect(
                    row,
                    f"Кадр из архива, {who}",
                    who,
                    "view.images",
                    answers[0],
                    camera=footage.camera,
                    result=result_of(answers[0]),
                )

        with self.table.row("Картинки, которых нет: просмотр не пишется") as row:
            row.checks += 1
            answer = self.site.call(
                self.viewer,
                "GET",
                f"/api/preview/{name}/start/{LONG_AGO}/end/{LONG_AGO + 3600}",
            )
            # an entry for it would be found as one too many
            self.want(row, "Превью за 2001 год", answer, 404)

        with self.table.row("Событие: создание, снимки, скачивание, удаление") as row:
            answer = self.change(
                row,
                "Создание события",
                self.admin,
                "other.change",
                "POST",
                f"/api/events/{name}/acceptance/create",
                {"duration": 3, "include_recording": False},
                camera=footage.camera,
                details={"resource": "/events/{camera_name}/{label}/create"},
            )
            event = (answer.json() or {}).get("event_id")
            if not answer.ok or not event:
                raise NotTried("событие не создаётся")
            self.made_events.append(event)
            path = f"/api/events/{quote(event)}"
            for _ in range(30):
                # the answer holds the picture; the group of the frames covers it
                if self.site.call(self.admin, "GET", path).ok:
                    break
                time.sleep(0.5)
            else:
                raise NotTried("созданное событие не появилось в базе")
            self.site.call(self.admin, "GET", f"{path}/thumbnail.jpg")
            answer = self.site.call(
                self.guard, "GET", f"{path}/thumbnail.jpg?download=true"
            )
            self.expect(
                row,
                "Скачивание снимка",
                self.guard,
                "download.image",
                answer,
                pair=True,
                camera=footage.camera,
                object_id=event,
                end_result=result_of(answer, issued=True),
            )
            self.want(row, "Скачивание снимка", answer, 200)
            query = urlencode({"limit": 1, "include_thumbnails": 1})
            answer = self.site.call(self.viewer, "GET", f"/api/events?{query}")
            events = answer.json()
            if events and events[0].get("thumbnail"):
                self.expect(
                    row,
                    "Список событий с миниатюрами",
                    self.viewer,
                    "view.images",
                    answer,
                    camera=events[0]["camera"],
                )
            else:
                row.notes.append("список событий отдан без миниатюр")
            answer = self.change(
                row,
                "Удаление события",
                self.admin,
                "event.delete",
                "DELETE",
                path,
                camera=footage.camera,
                object_id=event,
            )
            if answer.ok:
                self.made_events.remove(event)

    def _export(
        self, row: Row, what: str, who: str, camera: Footage, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Make an export, wait for it, and return its record."""
        custom = "custom/" if "ffmpeg_output_args" in body else ""
        end = min(camera.end, camera.start + 5)
        answer = self.site.call(
            who,
            "POST",
            f"/api/export/{custom}{quote(camera.camera)}/start/{camera.start}/end/{end}",
            body,
        )
        self.want(row, what, answer, 202)
        export_id = (answer.json() or {}).get("export_id")
        if not export_id:
            return None
        self.made_exports.append(export_id)
        details = {"name": body["name"]}
        if custom:
            details["custom"] = True
        record, until = self._finished_export(export_id)
        self.expect(
            row,
            what,
            who,
            "export.create",
            answer,
            pair=True,
            until_ms=until,
            camera=camera.camera,
            object_id=export_id,
            range_ms=(camera.start * 1000, end * 1000),
            details=details,
            end_result="ok" if record else "error",
        )
        if record is None:
            row.skipped.append(f"{what}: сам экспорт не удался")
        return record

    def _finished_export(self, export_id: str) -> tuple[dict[str, Any] | None, int]:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            job = self.site.call(
                self.owner, "GET", f"/api/jobs/export/{quote(export_id)}"
            )
            if (job.json() or {}).get("status") not in ("queued", "running"):
                listed = self.site.call(self.owner, "GET", "/api/exports").json()
                until = self.site.now_ms() + 1000
                found = next((e for e in listed or [] if e["id"] == export_id), None)
                return (found if found and not found["in_progress"] else None), until
            time.sleep(0.3)
        return None, self.site.now_ms()

    def try_exports(self) -> None:
        shown = self.camera()
        record = None
        with self.table.row("Экспорт с именем пользователя, начало и конец") as row:
            record = self._export(
                row, "Экспорт", self.guard, shown, {"name": f"{self.run} one"}
            )
            self._export(
                row,
                "Экспорт со своими параметрами",
                self.admin,
                shown,
                {"name": f"{self.run} custom", "ffmpeg_output_args": "-c copy"},
            )

        with self.table.row("Экспорт: скачивание и просмотр различаются") as row:
            if record is None:
                raise NotTried("нет готового экспорта")
            file = record["video_path"].rsplit("/", 1)[-1]
            for number in (1, 2):
                answer = self.site.call(self.guard, "GET", f"/exports/{quote(file)}")
                self.want(row, "Скачивание", answer, 200)
                self.expect(
                    row,
                    f"Скачивание № {number}",
                    self.guard,
                    "download.export",
                    answer,
                    via="nginx",
                    camera=shown.camera,
                    object_id=file,
                    result="issued",
                )
            answer = self.site.call(
                self.guard,
                "GET",
                f"/exports/{quote(file)}",
                headers={"Sec-Fetch-Dest": "video", "Range": "bytes=0-"},
            )
            self.want(row, "Просмотр экспорта на странице", answer, 206)
            self.expect(
                row,
                "Просмотр экспорта на странице",
                self.guard,
                "play.export",
                answer,
                via="nginx",
                camera=shown.camera,
                object_id=file,
                result="issued",
            )
            # neither the rest of a file nor its headers are a new download
            for method, headers in (("GET", {"Range": "bytes=100-"}), ("HEAD", {})):
                self.site.call(
                    self.guard, method, f"/exports/{quote(file)}", headers=headers
                )

        case = None
        with self.table.row("Пакет экспортов и дело") as row:
            end = min(shown.end, shown.start + 5)
            items = [
                {"camera": shown.camera, "start_time": shown.start, "end_time": end},
                {
                    "camera": shown.camera,
                    "start_time": LONG_AGO,
                    "end_time": LONG_AGO + 5,
                },
            ]
            answer = self.site.call(
                self.admin,
                "POST",
                "/api/exports/batch",
                {"items": items, "new_case_name": f"{self.run} case"},
            )
            self.want(row, "Пакет", answer, 202)
            found = answer.json() or {}
            case = found.get("export_case_id")
            if case:
                self.made_cases.append(case)
            for export_id in found.get("export_ids", []):
                self.made_exports.append(export_id)
                made, until = self._finished_export(export_id)
                self.expect(
                    row,
                    "Экспорт в пакете",
                    self.admin,
                    "export.create",
                    answer,
                    pair=True,
                    until_ms=until,
                    camera=shown.camera,
                    object_id=export_id,
                    range_ms=(shown.start * 1000, end * 1000),
                    details={"case": case},
                    end_result="ok" if made else "error",
                )
            if answer.ok:
                self.expect(
                    row,
                    "Невыполнимая часть пакета",
                    self.admin,
                    "export.create",
                    answer,
                    result="error",
                    camera=shown.camera,
                    range_ms=(LONG_AGO * 1000, (LONG_AGO + 5) * 1000),
                )
            if case is None:
                raise NotTried("дело не создано")
            for export_id in found.get("export_ids", []):
                row.checks += 1
                path = f"/api/exports/{quote(export_id)}"
                read = self.site.call(self.admin, "GET", path)
                if not read.ok or (read.json() or {}).get("export_case") != case:
                    row.problems.append(f"экспорт из дела не читается: {read.status}")
            answer = self.change(
                row,
                "Скачивание дела ZIP",
                self.admin,
                "download.case",
                "GET",
                f"/api/cases/{quote(case)}/download",
                object_id=case,
                end_details={"total": 1, "cameras": [shown.camera]},
            )
            self.change(
                row,
                "Переименование дела",
                self.admin,
                "other.change",
                "PATCH",
                f"/api/cases/{quote(case)}",
                {"name": f"{self.run} case 2"},
                object_id=case,
                details={"resource": "/cases/{case_id}", "method": "PATCH"},
            )

        with self.table.row("Чужая камера: экспорт и файл не отдаются") as row:
            hidden = self.other_camera()
            path = f"/start/{hidden.start}/end/{hidden.start + 5}"
            for title, action, method, address in (
                (
                    "Экспорт чужой камеры",
                    "export.create",
                    "POST",
                    f"/api/export/{quote(hidden.camera)}{path}",
                ),
                (
                    "Клип чужой камеры",
                    "download.clip",
                    "GET",
                    f"/api/{quote(hidden.camera)}{path}/clip.mp4",
                ),
            ):
                self.change(
                    row,
                    title,
                    self.guard,
                    action,
                    method,
                    address,
                    {} if method == "POST" else None,
                    wanted=403,
                    camera=hidden.camera,
                    range_ms=(hidden.start * 1000, (hidden.start + 5) * 1000),
                )
            foreign = self._export(
                row,
                "Экспорт второй камеры",
                self.admin,
                hidden,
                {"name": f"{self.run} b"},
            )
            if foreign:
                file = foreign["video_path"].rsplit("/", 1)[-1]
                answer = self.site.call(self.guard, "GET", f"/exports/{quote(file)}")
                self.want(row, "Файл чужой камеры", answer, 403)
                self.expect(
                    row,
                    "Файл чужой камеры",
                    self.guard,
                    "access.denied",
                    answer,
                    result="denied",
                    via="nginx",
                    camera=hidden.camera,
                    object_id=file,
                    details={"resource": "/exports"},
                )

    def try_downloads(self) -> None:
        shown = self.camera()
        end = min(shown.end, shown.start + 5)
        with self.table.row("Скачивание клипа, камера и отрезок верны") as row:
            for who in (self.viewer, self.guard):
                self.change(
                    row,
                    f"Клип, {who}",
                    who,
                    "download.clip",
                    "GET",
                    f"/api/{quote(shown.camera)}/start/{shown.start}/end/{end}/clip.mp4",
                    camera=shown.camera,
                    range_ms=(shown.start * 1000, end * 1000),
                )

        with self.table.row("Файлы записей и списки файлов") as row:
            hour = datetime.fromtimestamp(shown.start, UTC).strftime("%Y-%m-%d/%H")
            folder = f"/recordings/{hour}/{shown.camera}"
            answer = self.site.call(self.admin, "GET", f"{quote(folder)}/")
            self.want(row, "Список файлов", answer, 200)
            files = [
                item["name"]
                for item in answer.json() or []
                if item["name"].endswith(".mp4")
            ][:2]
            if not answer.ok or not files:
                raise NotTried("в этом часе нет файлов")
            self.expect(
                row,
                "Список файлов",
                self.admin,
                "view.files",
                answer,
                via="nginx",
                camera=shown.camera,
                any_object=True,
            )
            answers = [
                self.site.call(self.viewer, "GET", quote(f"{folder}/{file}"))
                for file in files
            ]
            self.want(row, "Файл записи", answers[0], 200)
            begin = int(shown.start) // 3600 * HOUR_MS
            item = self.expect(
                row,
                "Файл записи",
                self.viewer,
                "download.recording",
                answers[0],
                via="nginx",
                camera=shown.camera,
                object_id=f"{hour}/{shown.camera}/{files[0]}",
                range_ms=(begin, begin + HOUR_MS),
                result="issued",
                end_result="issued",
                end_details={"files": len(files)},
            )
            self.grouped(item, answers[-1], len(files))

    def try_settings(self) -> None:
        def camera_settings() -> dict[str, Any]:
            return {
                "friendly_name": self.camera_name,
                "enabled": False,
                "ffmpeg": {
                    "inputs": [{"path": "rtsp://127.0.0.1:1/x", "roles": ["detect"]}]
                },
                "detect": {"enabled": False, "width": 640, "height": 360, "fps": 5},
            }

        with self.table.row("Настройки и камеры: добавить, изменить, убрать") as row:
            for camera in (self.camera_one, self.camera_two):
                answer = self.config_set(
                    row,
                    "Добавление камеры",
                    {"cameras": {camera: camera_settings()}},
                    end_details={"fields": [f"cameras.{camera}"]},
                )
                if not answer.ok:
                    raise NotTried(f"камера не добавлена: ответ {answer.status}")
                self.made_cameras.append(camera)
                self._camera_entry(row, answer, "camera.add", camera)
            changed = f"cameras.{self.camera_one}.detect.fps"
            answer = self.config_set(
                row,
                "Изменение камеры",
                {"cameras": {self.camera_one: {"detect": {"fps": 6}}}},
                end_details={"fields": [changed]},
            )
            self._camera_entry(row, answer, "camera.change", self.camera_one, [changed])

        with self.table.row("Запрещённая настройка: отказ и запись") as row:
            answer = self.config_set(
                row,
                "Чужая программа вместо FFmpeg",
                {"cameras": {self.camera_one: {"ffmpeg": {"path": "/config/x"}}}},
                wanted=400,
            )
            # refused by a rule, not by a mistake in the request
            self.expected[-1].end_result = "denied"

        with self.table.row("Просмотр сырых настроек с паролями") as row:
            for _ in range(2):
                answer = self.site.call(self.admin, "GET", "/api/config/raw")
            self.want(row, "Сырые настройки", answer, 200)
            text = answer.json()
            if answer.ok and isinstance(text, str):
                self.raw_settings = text
            answer.begin_ms -= 5000
            self.expect(
                row,
                "Сырые настройки",
                self.admin,
                "config.read",
                answer,
                details={"resource": "/config/raw"},
            )

    def _camera_entry(
        self,
        row: Row,
        answer: Answer,
        action: str,
        camera: str,
        fields: list[str] | None = None,
    ) -> None:
        if answer.ok:
            self.expect(
                row,
                f"{action} {camera}",
                self.owner,
                action,
                answer,
                camera=camera,
                details={"fields": fields or [f"cameras.{camera}"]},
            )

    def try_commands(self) -> None:
        camera = self.camera_one
        with self.table.row("Команды камере из программы и через WebSocket") as row:
            if camera not in self.made_cameras:
                raise NotTried("нет пробной камеры")
            self.change(
                row,
                "Команда через API",
                self.admin,
                "camera.command",
                "PUT",
                f"/api/camera/{camera}/set/improve_contrast",
                {"value": "ON"},
                camera=camera,
                details={"function": "improve_contrast", "value": "ON"},
            )
            answer = self.site.websocket(
                self.admin,
                "/ws",
                (
                    (f"{camera}/improve_contrast/set", "OFF"),
                    (f"{self.run}_none/detect/set", "ON"),
                    (f"{camera}/ptz", "STOP"),
                    (f"{camera}/ptz", "STOP"),
                ),
            )
            self.want(row, "WebSocket", answer, 101)
            self.expect(
                row,
                "Команда через WebSocket",
                self.admin,
                "camera.command",
                answer,
                via="ws",
                camera=camera,
                details={"function": "improve_contrast", "value": "OFF"},
            )
            self.expect(
                row,
                "Команда неизвестной камере",
                self.admin,
                "camera.command",
                answer,
                via="ws",
                result="error",
                details={"function": "detect", "unknown_camera": True},
            )
            item = self.expect(
                row,
                "Движение камеры (PTZ)",
                self.admin,
                "camera.command",
                answer,
                via="ws",
                camera=camera,
                details={"function": "ptz", "value": "STOP"},
            )
            item.end_ms = answer.begin_ms
            self.grouped(item, answer, 2)
            item.end_ms = answer.end_ms

        with self.table.row("Команды без прав: отказ и запись") as row:
            for who in (self.viewer, self.guard):
                answer = self.site.websocket(
                    who, "/ws", ((f"{camera}/detect/set", "ON"),)
                )
                self.expect(
                    row,
                    f"Команда, {who}",
                    who,
                    "camera.command",
                    answer,
                    via="ws",
                    result="denied",
                    camera=camera,
                    details={"function": "detect"},
                )

        with self.table.row("Команда через MQTT: без имени") as row:
            if not self.options.mqtt:
                raise NotTried("адрес брокера не задан (--mqtt)")
            prefix = self.settings["mqtt"].get("topic_prefix") or "frigate"
            begin = self.site.now_ms()
            publish_mqtt(
                self.options.mqtt, f"{prefix}/{camera}/improve_contrast/set", "ON"
            )
            answer = Answer(0, {}, b"", {}, begin, self.site.now_ms(), 0)
            self.expect(
                row,
                "Команда через MQTT",
                MQTT,
                "camera.command",
                answer,
                via="mqtt",
                camera=camera,
                details={"function": "improve_contrast", "value": "ON"},
            )

    def try_probes(self) -> None:
        with self.table.row("Проверка камеры: адрес и пароль не пишутся") as row:
            password = secrets.token_hex(8)
            self.secrets.append(password)
            for route, body in (
                ("/ffprobe", {"paths": f"rtsp://acc:{password}@127.0.0.1:1/x"}),
                (
                    "/onvif/probe",
                    {
                        "host": "127.0.0.1",
                        "port": 1,
                        "username": "acc",
                        "password": password,
                    },
                ),
            ):
                answer = self.site.call(self.admin, "POST", f"/api{route}", body)
                self.expect(
                    row,
                    f"Проверка {route}",
                    self.admin,
                    "camera.probe",
                    answer,
                    result=result_of(answer),
                    details={"resource": route, "method": "POST"},
                )

        with self.table.row("Шаги мастера камеры: проверка, а не изменение") as row:
            stream = f"wizard_{self.run}"
            for method in ("PUT", "DELETE"):
                self.change(
                    row,
                    f"Пробный поток, {method}",
                    self.admin,
                    "camera.probe",
                    method,
                    f"/api/go2rtc/streams/{stream}",
                    {"src": "rtsp://127.0.0.1:1/x"} if method == "PUT" else None,
                    object_id=stream,
                    details={"method": method},
                )

    def try_deletions(self) -> None:
        shown = self.camera()
        with self.table.row("Удаление видео: начало, конец, число") as row:
            begin, end = LONG_AGO, LONG_AGO + 60
            deleted: int | None = 0
            if self.options.delete_video:
                begin, end, deleted = int(shown.start), int(shown.start) + 1, None
            else:
                row.notes.append("на пустом отрезке 2001 года, видео не тронуто")
            answer = self.change(
                row,
                "Удаление записей",
                self.admin,
                "video.delete",
                "DELETE",
                f"/api/recordings/start/{begin}/end/{end}"
                f"?cameras={quote(shown.camera)}",
                range_ms=(begin * 1000, end * 1000),
                details={"cameras": shown.camera},
                end_details={
                    "cameras": [shown.camera],
                    **({} if deleted is None else {"deleted": deleted}),
                },
            )
            self.change(
                row,
                "Удаление просмотров",
                self.admin,
                "video.delete",
                "POST",
                "/api/reviews/delete",
                {"ids": [f"{self.run}-none"]},
                details={"ids": [f"{self.run}-none"], "total": 1},
                end_details={"deleted": 0},
            )

        with self.table.row("Удаление без прав: отказ и запись") as row:
            for who in (self.viewer, self.guard):
                self.change(
                    row,
                    f"Удаление записей, {who}",
                    who,
                    "video.delete",
                    "DELETE",
                    f"/api/recordings/start/{LONG_AGO}/end/{LONG_AGO + 60}",
                    wanted=403,
                    range_ms=(LONG_AGO * 1000, (LONG_AGO + 60) * 1000),
                )
                self.change(
                    row,
                    f"Настройки, {who}",
                    who,
                    "config.change",
                    "PUT",
                    "/api/config/set",
                    {"config_data": {"ui": {"time_format": "24hour"}}},
                    wanted=403,
                )
                self.change(
                    row,
                    f"Новый пользователь, {who}",
                    who,
                    "user.create",
                    "POST",
                    "/api/users",
                    {"username": f"{self.run}_no", "password": "x", "role": "admin"},
                    wanted=403,
                )

        with self.table.row("Очистка потерянных файлов (пробный запуск)") as row:
            answer = self.change(
                row,
                "Очистка",
                self.admin,
                "media.sync",
                "POST",
                "/api/media/sync",
                {"dry_run": True, "media_types": ["exports"]},
                wanted=202,
                details={"dry_run": True, "media_types": ["exports"]},
            )
            job = ((answer.json() or {}).get("job") or {}).get("id")
            for _ in range(60):
                path = f"/api/media/sync/status/{job}"
                state = (self.site.call(self.admin, "GET", path).json() or {}).get(
                    "job"
                )
                if not state or state.get("status") not in ("queued", "running"):
                    break
                time.sleep(0.5)
            self.expected[-1].until_ms = self.site.now_ms()

        with self.table.row("Прочие изменения") as row:
            self.change(
                row,
                "Отметка просмотра",
                self.viewer,
                "other.change",
                "POST",
                "/api/reviews/viewed",
                {"ids": [f"{self.run}-none"], "reviewed": True},
                details={"resource": "/reviews/viewed", "reviewed": True, "total": 1},
            )

    def try_without_sign_in(self) -> None:
        with self.table.row("Без входа: файлы и живое видео, отказ и запись") as row:
            for resource, call in (
                (
                    "/exports",
                    lambda: self.site.call(None, "GET", "/exports/x.mp4"),
                ),
                (
                    "/recordings",
                    lambda: self.site.call(None, "GET", "/recordings/x.mp4"),
                ),
                ("/clips", lambda: self.site.call(None, "GET", "/clips/x.jpg")),
                (
                    "/live/mse",
                    lambda: self.site.websocket(None, "/live/mse/api/ws?src=x"),
                ),
                (
                    "/live/jsmpeg",
                    lambda: self.site.websocket(None, "/live/jsmpeg/x"),
                ),
            ):
                self._refused_stranger(row, resource, call(), via="nginx")

        with self.table.row("Без входа: архив и картинка камеры закрыты") as row:
            shown = self.camera()
            name = quote(shown.camera)
            for title, path in (
                (
                    "Архив",
                    f"/vod/{name}/start/{shown.start}/end/{shown.end}/master.m3u8",
                ),
                ("Картинка", f"/api/{name}/latest.jpg"),
            ):
                row.checks += 1
                self.want(row, title, self.site.call(None, "GET", path), 401)
            row.notes.append(
                "по документу такой отказ не пишется, только файлы и живое видео"
            )

        with self.table.row("Внутренний порт: без имени, журнал закрыт") as row:
            if self.internal is None:
                raise NotTried("адрес внутреннего порта не задан (--internal)")
            camera = self.camera().camera
            answer = self.internal.call(None, "GET", f"/api/{quote(camera)}/latest.jpg")
            self.want(row, "Картинка через внутренний порт", answer, 200)
            self.expect(
                row,
                "Картинка через внутренний порт",
                INTERNAL,
                "view.live",
                answer,
                camera=camera,
                details={"kind": "latest"},
                result=("ok", "error"),
                shared=True,
            )
            for path in ("", "/status", "/export"):
                answer = self.internal.call(None, "GET", f"/api/action_log{path}")
                self.want(row, f"Журнал{path} через внутренний порт", answer, 403)
                self.expect(
                    row,
                    "Журнал через внутренний порт",
                    INTERNAL,
                    "access.denied",
                    answer,
                    result="denied",
                    details={"resource": f"/action_log{path}"},
                    shared=True,
                )

    def _refused_stranger(
        self, row: Row, resource: str, answer: Answer, via: str
    ) -> None:
        self.want(row, f"{resource} без входа", answer, 401)
        self.expect(
            row,
            f"{resource} без входа",
            None,
            "access.denied",
            answer,
            result="denied",
            via=via,
            details={"resource": resource},
            # one entry per address and kind, also of an earlier run
            shared=True,
        )

    def try_reading(self) -> None:
        with self.table.row("Журнал читает только администратор", core=True) as row:
            for who in self.refused:
                for path in ("", "/status", "/export"):
                    route = f"/action_log{path}"
                    self.denied(
                        row,
                        f"Журнал{path}, {who}",
                        who,
                        self.site.call(who, "GET", f"/api{route}"),
                        route,
                        None,
                    )
            for path in ("", "/status", "/export"):
                answer = self.site.call(None, "GET", f"/api/action_log{path}")
                row.checks += 1
                self.want(row, f"Журнал{path} без входа", answer, 401)
            row.checks += 1
            # soon after another run nothing new may be written, so not only new ones
            if not self.entries(self.admin, self.first_seq - 1):
                row.problems.append("администратор не видит записей")

        with self.table.row("Журнал нельзя изменить или удалить") as row:
            seq = self.status()["head"]["seq"]
            before = [
                e for e in self.entries(self.admin, self.first_seq) if e["seq"] <= seq
            ]
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                for path in ("", f"/{seq}", "/status", "/export"):
                    answer = self.site.call(
                        self.admin, method, f"/api/action_log{path}", {}
                    )
                    row.checks += 1
                    if answer.status not in (404, 405):
                        row.problems.append(
                            f"{method} /action_log{path}: ответ {answer.status}"
                        )
            after = {e["seq"]: e for e in self.entries(self.admin, self.first_seq)}
            row.checks += 1
            if any(_plain(after.get(e["seq"])) != _plain(e) for e in before):
                row.problems.append("старые записи изменились")

        with self.table.row("Файл CSV равен журналу", core=True) as row:
            self._compare_csv(row)

        with self.table.row("Отборы: кто, действие, камера, итог, время") as row:
            everything = self.entries(self.admin, self.first_seq)
            last = everything[-1]["seq"]
            camera = self.camera().camera
            who = next(iter(self.refused), self.owner)
            for query, accepts in (
                ({"actor": who}, lambda e: e["actor"] == who),
                (
                    {"action": "download.*"},
                    lambda e: e["action"].startswith("download."),
                ),
                ({"camera": camera}, lambda e: e["camera"] == camera),
                ({"result": "denied"}, lambda e: e["result"] == "denied"),
            ):
                answer = self.site.call(
                    self.admin,
                    "GET",
                    f"/api/action_log?{urlencode({**query, 'limit': 200})}",
                )
                self.read_log(self.admin, answer)
                page = [e["seq"] for e in answer.json()["entries"] if e["seq"] <= last]
                wanted = [e["seq"] for e in everything[::-1] if accepts(e)]
                wanted = wanted[: len(page)] if len(page) >= 200 else wanted
                row.checks += 1
                if [seq for seq in page if seq > self.first_seq][
                    : len(wanted)
                ] != wanted:
                    row.problems.append(f"отбор {query} дал другие записи")

    def _compare_csv(self, row: Row) -> None:
        begin = self.site.now_ms()
        since = begin - 24 * HOUR_MS
        query = {"from": since, "to": begin - 5000}
        entries: list[dict[str, Any]] = []
        before = None
        while True:
            page_query = {**query, "limit": 200}
            if before:
                page_query["before_seq"] = before
            answer = self.site.call(
                self.admin, "GET", f"/api/action_log?{urlencode(page_query)}"
            )
            self.read_log(self.admin, answer)
            page = answer.json()
            entries += page["entries"]
            before = page["next_before_seq"]
            if before is None:
                break
        entries.reverse()

        for separator, sign in (("semicolon", ";"), ("comma", ",")):
            answer = self.site.call(
                self.admin,
                "GET",
                f"/api/action_log/export?{urlencode({**query, 'separator': separator})}",
            )
            self.want(row, "Выгрузка", answer, 200)
            self.expect(
                row,
                "Выгрузка журнала",
                self.admin,
                "log.export",
                answer,
                result="issued",
                details={"rows": len(entries)},
            )
            row.checks += 3
            if not answer.body.startswith(b"\xef\xbb\xbf"):
                row.problems.append("нет метки UTF-8 для Excel")
            lines = list(
                csv.reader(io.StringIO(answer.body.decode("utf-8-sig")), delimiter=sign)
            )
            body = [line for line in lines[1:] if not line[0].startswith("# ")]
            closing = {line[0][2:]: line[1] for line in lines if line[0][:2] == "# "}
            if lines[0] != CSV_COLUMNS:
                row.problems.append("другие столбцы")
            if len(body) != len(entries) or closing.get("rows") != str(len(entries)):
                row.problems.append(f"строк {len(body)}, в журнале {len(entries)}")
            head = closing.get("log_head_seq", ""), closing.get("log_head_hash", "")
            if not head[0].isdigit() or len(head[1]) != 64:
                row.problems.append("в конце нет номера и хеша последней записи")
            else:
                self.chain.see(int(head[0]), head[1])
            wrong = [
                entry["seq"]
                for entry, line in zip(entries, body)
                if csv_line(entry) != line
            ]
            if wrong:
                row.problems.append(f"строки не совпали: {wrong[:5]}")
        if not entries:
            raise NotTried("за последние сутки записей ещё нет")
        row.notes.append(f"сверено строк: {len(entries)}, дважды")

    def wait_for_groups(self) -> None:
        self.table.rows.append(self.late)
        if not self.last_grouped:
            self.late.skipped.append("нечего ждать")
            return
        if self.options.quick:
            self.late.skipped.append("пропущено (--quick)")
            for item in self.expected:
                item.late = None if item.late is None else Row("")
            return
        until = self.last_grouped + self.options.window + SWEEP_SECONDS
        while (left := until - time.monotonic()) > 0:
            print(f"... жду тишину группы, ещё {left:.0f} с", flush=True)
            time.sleep(min(60, left))

    # -- failures of the real container ----------------------------------------

    def strict(self) -> Answer:
        """Something harmless that must not happen without an entry."""
        return self.site.call(
            self.admin, "POST", "/api/reviews/viewed", {"ids": [f"{self.run}-none"]}
        )

    def expect_strict(self, row: Row, answer: Answer) -> None:
        self.expect(
            row,
            "Строгое действие",
            self.admin,
            "other.change",
            answer,
            pair=True,
            details={"resource": "/reviews/viewed"},
        )

    def try_locked(self) -> None:
        container = self.options.container
        with self.table.row("Журнал занят недолго (1,5 с): действие ждёт") as row:
            with locked_log(container, 1.5):
                answer = self.strict()
            self.want(row, "Действие", answer, 200)
            self.expect_strict(row, answer)

        with self.table.row("Журнал занят долго: отказ 503, просмотр идёт") as row:
            shown = self.camera()
            with locked_log(container, 12):
                refused = [self.strict() for _ in range(2)]
                viewed = self.site.call(
                    self.owner, "GET", f"/api/{quote(shown.camera)}/latest.jpg"
                )
                signed = self.site.sign_in(self.viewer, self.passwords[self.viewer])
            for answer, limit in zip(refused, (4.5, 1.5)):
                self.want(row, "Действие при занятом журнале", answer, 503)
                row.checks += 1
                if answer.seconds > limit:
                    row.problems.append(f"отказ только через {answer.seconds:.1f} с")
            self.want(row, "Просмотр при занятом журнале", viewed, 200)
            self.expect(
                row,
                "Просмотр при занятом журнале",
                self.owner,
                "view.live",
                viewed,
                camera=shown.camera,
                details={"kind": "latest"},
                result=("ok", "error"),
            )
            self.want(row, "Вход при занятом журнале", signed, 200)
            self.expect(
                row, "Вход при занятом журнале", self.viewer, "auth.login", signed
            )
            answer = self._strict_again(row)
            gaps = [
                entry
                for entry in self.entries(after=self.first_seq)
                if entry["action"] == "log.gap"
                and entry["ts_ms"] >= refused[0].begin_ms
            ]
            row.checks += 1
            if not gaps:
                row.problems.append("нет записи log.gap о сбое")

    def _strict_again(self, row: Row, seconds: float = 90) -> Answer:
        deadline = time.monotonic() + seconds
        while True:
            answer = self.strict()
            if answer.ok:
                self.expect_strict(row, answer)
                return answer
            if time.monotonic() > deadline:
                raise Trouble("журнал не заработал сам после сбоя")
            time.sleep(1)

    def _since(self, entries: list[dict[str, Any]], action: str, ms: int) -> bool:
        return any(
            e["action"] == action and e["ts_ms"] >= ms - SLACK_MS for e in entries
        )

    def try_restart(self) -> None:
        with self.table.row("Перезапуск из программы: стоп и старт в журнале") as row:
            begin = self.site.now_ms()
            answer = self.site.call(self.admin, "POST", "/api/restart")
            self.want(row, "Перезапуск", answer, 200)
            self.expect(row, "Перезапуск", self.admin, "system.restart", answer)
            time.sleep(5)
            self._start_container()
            entries = self.entries(after=self.first_seq)
            for action in ("system.stop", "system.start"):
                row.checks += 1
                if not self._since(entries, action, begin):
                    row.problems.append(f"нет записи {action}")

    def _start_container(self) -> None:
        container = self.options.container
        for _ in range(60):
            state = docker("inspect", "-f", "{{.State.Status}}", container).strip()
            if state in ("exited", "created", "dead"):
                docker("start", container)
                break
            if state == "running" and _ >= 20:
                break
            time.sleep(1)
        self.wait_until_up()

    def try_kill(self) -> None:
        container = self.options.container
        with self.table.row("Жёсткое отключение: подтверждённое не пропало") as row:
            answers = [self.strict() for _ in range(5)]
            for answer in answers:
                self.want(row, "Действие перед отключением", answer, 200)
                self.expect_strict(row, answer)
            # long enough for the finishes, which may wait in memory
            time.sleep(2)
            before = self.entries(after=self.first_seq)
            begin = self.site.now_ms()
            docker("kill", "--signal", "KILL", container)
            time.sleep(1)
            docker("start", container)
            self.wait_until_up()
            after = {e["seq"]: e for e in self.entries(after=self.first_seq)}
            lost = [
                e["seq"] for e in before if _plain(after.get(e["seq"])) != _plain(e)
            ]
            row.checks += 3
            if lost:
                row.problems.append(f"пропали или изменились записи {lost[:5]}")
            later = list(after.values())
            if not self._since(later, "system.start", begin):
                row.problems.append("нет записи system.start")
            if any(e["action"] == "system.stop" and e["ts_ms"] >= begin for e in later):
                row.problems.append("есть system.stop, хотя программа не остановилась")
            row.notes.append(f"сверено записей: {len(before)}")

    # -- the end ----------------------------------------------------------------

    def try_integrity(self) -> None:
        with self.table.row("Проверка цепочки самой программой") as row:
            asked = self.site.now_ms()
            found = self.status(check="true")
            for _ in range(240):
                last = found["check"]["last"]
                if (
                    not found["check"]["running"]
                    and last
                    and last["checked_ms"] >= asked - SLACK_MS
                ):
                    break
                time.sleep(0.5)
                # a check is not repeated within 30 seconds, so ask again
                found = self.status(
                    **({} if found["check"]["running"] else {"check": "true"})
                )
            else:
                raise NotTried("проверка не закончилась за 2 минуты")
            row.checks += 1
            if last["status"] != "intact":
                row.problems.append(f"итог проверки: {last['status']}")
            if found["state"] != "ok":
                row.notes.append(f"состояние журнала: {found['state']}")

    @contextmanager
    def part(self, row: Row, what: str) -> Iterator[None]:
        """One thing to remove; the others follow also when it fails."""
        try:
            yield
        except Exception as err:  # noqa: BLE001
            row.notes.append(f"{what}: {reason(err)}")

    def clean_up(self) -> None:
        """Remove everything the script has made; that is logged as well."""
        with self.table.row("Уборка: экспорты, дело, камеры, пользователи") as row:
            with self.part(row, "Программа не отвечает"):
                if not self.site.call(self.owner, "GET", "/api/profile").ok:
                    self.wait_until_up()
            # a second time for what was busy or not reachable at first
            for again in (False, True):
                self._remove_all(row)
                left = self.find_left(rf"{self.run}(_\w+| .+)")
                if not any(left.values()):
                    break
                if not again:
                    time.sleep(3)
                    self._take(left)
            else:
                names = ", ".join(n for found in left.values() for n in found.values())
                row.problems.append(f"осталось: {names}; уберите запуском с --clean")
            row.checks += 1

    def find_left(self, pattern: str) -> dict[str, dict[str, str]]:
        """What of that name there is on the system: id and name, by kind."""
        made = re.compile(pattern)

        def read(path: str) -> Any:
            answer = self.site.call(self.owner, "GET", path)
            if not answer.ok:
                raise Trouble(f"{path}: ответ {answer.status}")
            return answer.json()

        config = read("/api/config")
        cases = {
            case["id"]: case["name"]
            for case in read("/api/cases")
            if made.fullmatch(case["name"])
        }
        return {
            "events": {
                event: f"событие {event}"
                for event in self.made_events
                if self.site.call(self.owner, "GET", f"/api/events/{event}").ok
            },
            "exports": {
                item["id"]: item["name"]
                for item in read("/api/exports")
                if made.fullmatch(item["name"])
                or item.get("export_case_id", item.get("export_case")) in cases
                or item["id"] in self.made_exports
            },
            "cases": cases,
            "cameras": {n: n for n in config["cameras"] if made.fullmatch(n)},
            "roles": {n: n for n in config["auth"]["roles"] if made.fullmatch(n)},
            "users": {
                user["username"]: user["username"]
                for user in read("/api/users")
                if made.fullmatch(user["username"])
            },
        }

    def _take(self, left: dict[str, dict[str, str]]) -> None:
        self.made_events, self.made_exports, self.made_cases = (
            list(left[kind]) for kind in ("events", "exports", "cases")
        )
        self.made_cameras, self.made_roles, self.made_users = (
            list(left[kind]) for kind in ("cameras", "roles", "users")
        )

    def _remove_all(self, row: Row) -> None:
        who = self.owner
        if self.made_events:
            with self.part(row, "Удаление событий"):
                self.change(
                    row,
                    "Удаление событий",
                    who,
                    "event.delete",
                    "DELETE",
                    "/api/events/",
                    {"event_ids": self.made_events},
                    details={"total": len(self.made_events)},
                )
        if self.made_exports:
            with self.part(row, "Удаление экспортов"):
                self.change(
                    row,
                    "Удаление экспортов",
                    who,
                    "export.delete",
                    "POST",
                    "/api/exports/delete",
                    {"ids": self.made_exports},
                    details={"ids": self.made_exports, "total": len(self.made_exports)},
                )
        for case in self.made_cases:
            with self.part(row, "Удаление дела"):
                self.change(
                    row,
                    "Удаление дела",
                    who,
                    "case.delete",
                    "DELETE",
                    f"/api/cases/{quote(case)}",
                    object_id=case,
                )
        for number, camera in enumerate(self.made_cameras):
            with self.part(row, f"Удаление камеры {camera}"):
                if number == 0:
                    self.change(
                        row,
                        "Удаление камеры",
                        who,
                        "camera.delete",
                        "DELETE",
                        f"/api/cameras/{camera}",
                        camera=camera,
                    )
                    continue
                answer = self.config_set(
                    row,
                    "Камера убрана в настройках",
                    {"cameras": {camera: ""}},
                    end_details={"fields": [f"cameras.{camera}"]},
                )
                self._camera_entry(row, answer, "camera.delete", camera)
        for role in self.made_roles:
            with self.part(row, f"Удаление роли {role}"):
                self.config_set(
                    row,
                    "Удаление роли",
                    {"auth": {"roles": {role: ""}}},
                    "config/auth",
                )
        if self.role in self.made_roles and self.guard in self.made_users:
            with self.part(row, "Вход с удалённой ролью"):
                self._sign_in_without_role(row)
        for name in list(self.made_users):
            with self.part(row, f"Удаление пользователя {name}"):
                self.change(
                    row,
                    f"Удаление пользователя {name}",
                    who,
                    "user.delete",
                    "DELETE",
                    f"/api/users/{name}",
                    object_id=name,
                )

    def _sign_in_without_role(self, row: Row) -> None:
        answer = self.site.call(
            None,
            "POST",
            "/api/login",
            {"user": self.guard, "password": self.passwords[self.guard]},
        )
        if answer.status == 429:
            return
        self.want(row, "Вход с удалённой ролью", answer, 401)
        self.expect(
            row,
            "Вход с удалённой ролью",
            Person("user", self.guard),
            "auth.login_failed",
            answer,
            result="denied",
            details={"reason": "role_not_allowed"},
        )

    def judge(self) -> None:
        """Compare everything that was done with everything that was written."""
        whole = Row("Цепочка записей пересчитана этим скриптом", core=True)
        losses = Row("Программа не теряла записей", core=True)
        address = Row("Адрес человека в записях верен", core=True)
        extra = Row("Лишних записей нет")
        order = Row("Номера подряд, без пропусков; время показано верно")
        names_row = Row("Рядом с номером камеры есть её название")
        secret = Row(
            "Паролей, адресов камер и ключей в журнале нет"
            if self.raw_settings is not None
            else "Паролей этого запуска и адресов камер в журнале нет"
        )
        self.table.rows += [whole, losses, address, extra, order, names_row, secret]
        # reading begins a group, and finishes and views follow the answer
        next(self.pages())
        time.sleep(3)
        expected = list(self.expected)
        status = self.status()
        known_names = {
            name
            for kind in ("actors", "cameras")
            for name in status.get("filters", {}).get(kind) or []
        }
        passwords = passwords_in(self.raw_settings or "")
        searched = {
            value
            for value in passwords
            if can_be_searched(value) and value not in known_names
        }
        self.secrets += searched
        entries, history = self._read_all(whole, losses, order, secret)
        if len(passwords) > len(searched):
            secret.notes.append(
                f"слишком простых паролей в настройках: "
                f"{len(passwords) - len(searched)}, их не искали"
            )

        losses.checks += 1
        if status.get("lost_entries"):
            losses.problems.append(f"потеряно сейчас: {status['lost_entries']}")

        self._judge_address(entries, address)
        found = compare(
            expected,
            entries,
            set(self.people),
            self.ip,
            history,
            self.options.window * 1000,
        )
        self.table.rows[-7:-7] = [r for r in (self.signing, self.reading) if r.checks]
        extra.checks += 1
        extra.problems += [describe(entry) for entry in found.invented]
        if found.others:
            # only these people know whether they did that
            extra.core = True
            extra.skipped.append(
                f"записей не от этого скрипта: {len(found.others)}, сверьте их сами: "
                + ", ".join(describe(entry) for entry in found.others[:5])
            )
        if found.system:
            names = sorted({entry["action"] for entry in found.system})
            extra.notes.append(f"сама программа: {', '.join(names)}")

        order.checks += 1
        numbers = [entry["seq"] for entry in entries]
        if numbers != list(
            range(self.first_seq + 1, self.first_seq + 1 + len(numbers))
        ):
            order.problems.append("в номерах есть пропуск")
        order.notes.append(f"записей: {len(entries)}")

        self._check_names(names_row, entries)

    def _check_names(self, row: Row, entries: list[dict[str, Any]]) -> None:
        names = {
            camera: settings.get("friendly_name")
            for camera, settings in self.settings["cameras"].items()
        }
        names |= dict.fromkeys(self.made_cameras, self.camera_name)
        for entry in entries:
            name = names.get(entry["camera"])
            # after its removal nobody knows the name; the start entry has it
            if not name or (entry["action"], entry["phase"]) == (
                "camera.delete",
                "finish",
            ):
                continue
            row.checks += 1
            shown = name if len(name) <= 100 else f"{name[:99]}…"
            if any(rule.search(name) for rule in (_ADDRESS, _LOGIN, _NUMBERS)):
                shown = "[removed]"
            if (entry["details"] or {}).get("camera_name") != shown:
                row.problems.append(describe(entry))
        if not row.checks:
            row.skipped.append("ни у одной камеры нет отдельного названия")

    def _judge_address(self, entries: list[dict[str, Any]], row: Row) -> None:
        """Compare the address in our entries with what is known without the log."""
        own = [e for e in entries if e["actor"] in self.people and e["via"] == "web"]
        if not own:
            return
        row.checks += 1
        found = {entry["ip"] for entry in own}
        self.ip = own[0]["ip"]
        empty = [entry["seq"] for entry in own if not entry["ip"]]
        if empty:
            row.problems.append(f"адреса нет в записях: {len(empty)}, № {empty[0]}")
            return
        given = self.options.my_address
        # a container on this computer sees the gateway of its network instead
        mine = {given} if given else {self.site.own_ip, *self._gateways()}
        names = ", ".join(sorted(found))
        if found <= mine:
            row.notes.append(names)
        elif given or len(found) > 1:
            row.problems.append(f"в записях {names}, ожидали {given or 'один адрес'}")
        else:
            row.skipped.append(
                f"в записях {names}, а у этого компьютера {self.site.own_ip}; "
                "между ними может стоять другое устройство. Если адрес верный, "
                f"запустите с --my-address {names}"
            )

    def _gateways(self) -> set[str]:
        if not self.options.container:
            return set()
        networks = json.loads(docker("inspect", self.options.container))[0][
            "NetworkSettings"
        ]["Networks"]
        return {network["Gateway"] for network in networks.values()} - {""}

    def _read_all(
        self, whole: Row, losses: Row, order: Row, secret: Row
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Look at the whole log: chain, losses, times, and secrets.

        Returns:
            The entries since the start of the run, and those of the hour before.
        """
        links: list[Link] = []
        recent: list[dict[str, Any]] = []
        since = self.began_ms - GROUP_MAX_MS - 60_000
        cookies = [
            part.partition("=")[2]
            for line in self.site.cookies.values()
            for part in line.split("; ")
        ]
        values = {value for value in (*self.secrets, *cookies) if value}
        leaks: dict[str, list[int]] = {}
        for number, page in enumerate(self.pages()):
            # a log can hold hundreds of thousands of entries
            if number % 100 == 99:
                print(f"... читаю журнал, записей: {len(links)}", flush=True)
            for entry in page:
                ours = entry["seq"] > self.first_seq
                links.append(link(entry))
                if ours or entry["ts_ms"] >= since:
                    recent.append(entry)
                if text := loss(entry):
                    # an old loss is no fault of this run, but never "passed"
                    (losses.problems if ours else losses.skipped).append(text)
                kind = leak(entry, values)
                if kind == "web" and ours:
                    kind = "address"
                if kind:
                    leaks.setdefault(kind, []).append(entry["seq"])
                shown = datetime.fromisoformat(entry["time"]).timestamp() * 1000
                if abs(shown - entry["ts_ms"]) >= 1000 and not order.problems:
                    order.problems.append(
                        f"у записи № {entry['seq']} показано другое время"
                    )
        secret.checks += 1
        # the value itself must not get into the report either
        for kind, what in (
            ("secret", "пароль, ключ или набранный текст"),
            ("address", "адрес"),
        ):
            if found := leaks.get(kind):
                secret.problems.append(
                    f"в журнале найден {what}: записей {len(found)}, № {min(found)}"
                )
        if found := leaks.get("web"):
            secret.notes.append(
                f"веб-адреса в старых записях: {len(found)}, № {min(found)}"
            )
        secret.notes.append(f"просмотрено записей: {len(links)}")
        links.reverse()
        recent.reverse()
        self.chain.check(links, whole)
        return (
            [entry for entry in recent if entry["seq"] > self.first_seq],
            [entry for entry in recent if entry["seq"] <= self.first_seq],
        )


def loss(entry: dict[str, Any]) -> str | None:
    """Say what the program itself recorded as lost, None for other entries."""
    if entry["actor_kind"] != "system":
        return None
    details = entry["details"] or {}
    when = entry["time"][:16].replace("T", " ")
    if entry["action"] == "log.integrity_failed":
        first, last = details.get("lost_from"), details.get("lost_to")
        which = f", пропали № {first}-{last}" if first and last else ""
        return f"№ {entry['seq']} ({when}): {details.get('reason')}{which}"
    if entry["action"] == "log.gap" and details.get("lost"):
        return f"№ {entry['seq']} ({when}): при сбое потеряно {details['lost']}"
    return None


def _plain(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """An entry without its other half, which can be added later."""
    if entry is None:
        return None
    return {name: value for name, value in entry.items() if name != "pair"}


# as in Excel: a cell that begins like a formula is shown, not calculated
_FORMULA = re.compile(r"^\s*[=+\-@\uff1d\uff0b\uff0d\uff20]")
_INNER_FORMULA = re.compile(r"([;,][\s\"']*)(?=[=+\-@\uff1d\uff0b\uff0d\uff20])")


def csv_line(entry: dict[str, Any]) -> list[str]:
    """What the file must hold for an entry of the API."""
    moment = datetime.fromisoformat(entry["time"])

    def local(ms: int | None) -> str:
        if ms is None:
            return ""
        zone = moment.tzinfo
        return datetime.fromtimestamp(ms / 1000, zone).strftime("%Y-%m-%d %H:%M:%S")

    def cell(value: Any) -> str:
        if value is None:
            return ""
        text = _INNER_FORMULA.sub(r"\1'", str(value))
        return f"'{text}" if _FORMULA.match(text) else text

    details = entry["details"]
    values = {
        **entry,
        "details": None if details is None else json.dumps(details, ensure_ascii=False),
    }
    made = {
        "seq": str(entry["seq"]),
        "time": local(entry["ts_ms"]),
        "utc_offset": f"UTC{moment.isoformat()[-6:]}",
        "range_start": local(entry["range_start"]),
        "range_end": local(entry["range_end"]),
    }
    return [made.get(name, cell(values.get(name))) for name in CSV_COLUMNS]


_LOCK = """
import sqlite3, sys, time
c = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=20)
c.execute("BEGIN IMMEDIATE")
print("locked", flush=True)
time.sleep(float(sys.argv[2]))
c.execute("ROLLBACK")
"""


@contextmanager
def locked_log(container: str, seconds: float) -> Iterator[None]:
    """Hold the write lock of the log, like another program would."""
    process = subprocess.Popen(
        ["docker", "exec", "-i", container, "python3", "-", LOG_PATH, str(seconds)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(_LOCK)
    process.stdin.close()
    line = process.stdout.readline().strip()
    if line != "locked":
        raise Trouble("журнал не удалось занять")
    try:
        yield
    finally:
        process.wait(60)


class Copy:
    """The same program a second time, with an empty log, all in memory.

    A small helper container holds the two memory disks, because Docker drops
    them as soon as nobody uses them. No setting, camera, or entry of the first
    system gets in here, only the image and the read-only program files.
    """

    # any free port of this computer, not reachable from outside
    PORT = "127.0.0.1::8971"
    CONFIG = """\
mqtt:
  enabled: false
record:
  enabled: true
  continuous:
    days: 30
cameras:
  acceptance:
    enabled: false
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:1/x
          roles: [detect, record]
    detect:
      enabled: false
      width: 640
      height: 360
      fps: 5
"""

    def __init__(self, source: str, memory: str) -> None:
        self.name = f"action-log-copy-{secrets.token_hex(3)}"
        self.keeper = f"{self.name}-disk"
        self.volumes = {
            "/config": (f"{self.name}-config", "150m"),
            "/media/frigate": (f"{self.name}-media", "50m"),
        }
        self.source = json.loads(docker("inspect", source))[0]
        self.memory = memory
        self.password = ""
        self.site = Site("https://localhost")

    def begin(self) -> None:
        image = self.source["Image"]
        for name, size in self.volumes.values():
            options = ("type=tmpfs", "device=tmpfs", f"o=size={size}")
            docker(
                "volume", "create", *(p for o in options for p in ("--opt", o)), name
            )
        mounts = [
            part
            for path, (name, _) in self.volumes.items()
            for part in ("-v", f"{name}:{path}")
        ]
        # what it writes to a memory disk counts as its own memory
        limits = ("--memory", "300m", "--memory-swap", "300m", "--network", "none")
        docker(
            *("run", "-d", "--name", self.keeper, *limits, *mounts),
            *("--entrypoint", "sleep", image, "infinity"),
        )
        self.shell("cat > /config/config.yml", self.CONFIG)
        program = [
            part
            for mount in self.source["Mounts"]
            if mount["Type"] == "bind"
            and mount["Destination"].startswith(("/opt/frigate/", "/usr/", "/etc/s6"))
            for part in ("-v", f"{mount['Source']}:{mount['Destination']}:ro")
        ]
        docker(
            *("run", "-d", "--name", self.name, "--shm-size", "128m"),
            *("--memory", self.memory, "--memory-swap", self.memory),
            *("--tmpfs", "/tmp:exec,size=200m", "-p", self.PORT),
            *(*mounts, *program, image),
        )
        self.wait()
        self.change_password()

    def change_password(self) -> None:
        """Replace the printed password: with it the program can refuse the rest."""
        new = f"Zq7-{secrets.token_hex(12)}"
        answer = self.site.call(
            "admin",
            "PUT",
            "/api/users/admin/password",
            {"password": new, "old_password": self.password},
        )
        if not answer.ok:
            raise Trouble(f"вторая копия: пароль не сменён, ответ {answer.status}")
        self.password = new
        if not self.site.sign_in("admin", new).ok:
            raise Trouble("вторая копия: вход с новым паролем не удался")

    def shell(self, script: str, text: str | None = None) -> str:
        """Run a script beside the program, on its disks."""
        result = subprocess.run(
            ["docker", "exec", "-i", self.keeper, "sh", "-c", script],
            input=text or "",
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode:
            print(result.stderr.strip()[-300:], file=sys.stderr)
            raise Trouble(
                f"вторая копия: команда не выполнена, код {result.returncode}"
            )
        return result.stdout

    def wait(self) -> None:
        """Wait for the program and sign in with the password it has printed."""
        port = ""
        for _ in range(20):
            port = docker("port", self.name, "8971", check=False).strip()
            if port.rpartition(":")[2].isdigit():
                break
            time.sleep(0.5)
        self.site = Site(f"https://127.0.0.1:{port.rpartition(':')[2]}")
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            time.sleep(2)
            state = docker("inspect", "-f", "{{.State.Status}}", self.name).strip()
            if state != "running":
                raise NotTried(f"вторая копия программы остановилась ({state})")
            if not self.password:
                found = re.search(
                    r"Password: (\S+)", docker("logs", self.name, timeout=30)
                )
                self.password = found[1] if found else ""
                continue
            try:
                if self.site.sign_in("admin", self.password).ok:
                    return
            except (OSError, http.client.HTTPException):
                continue
        raise NotTried("вторая копия программы не запустилась за 4 минуты")

    def restart(self, between: str = "true", text: str | None = None) -> None:
        docker("stop", "-t", "60", self.name)
        self.shell(between, text)
        docker("start", self.name)
        self.wait()

    def strict(self) -> Answer:
        return self.site.call(
            "admin", "POST", "/api/reviews/viewed", {"ids": ["acceptance"]}
        )

    def entries(self, action: str) -> list[dict[str, Any]]:
        query = urlencode({"action": action, "limit": 200})
        answer = self.site.call("admin", "GET", f"/api/action_log?{query}")
        return list(answer.json()["entries"])

    def end(self) -> None:
        for name in (self.name, self.keeper):
            docker("rm", "-f", name, check=False)
        for name, _ in self.volumes.values():
            docker("volume", "rm", "-f", name, check=False)


def try_copy(table: Table, options: argparse.Namespace) -> None:
    """The failures that must not be tried on a real archive."""
    titles = (
        "Журнал не пишется (диск полон): отказ, вход и просмотр идут",
        "Журнал заработал сам, пропуск записан",
        "Возвращена старая копия журнала: замечено",
        "Диск архива полон: стирается старое видео, не журнал",
    )
    if options.no_copy:
        for title in titles:
            table.note_not_tried(title, "пропущено (--no-copy)")
        return
    copy = Copy(options.container, options.copy_memory)
    try:
        with table.row(titles[0]) as row:
            copy.begin()
            for _ in range(3):
                Acceptance.want(row, "Действие до сбоя", copy.strict(), 200)
            # takes every free byte again and again, also what the log gives back
            copy.shell(
                "nohup sh -c 'while [ ! -e /media/frigate/stop ]; do"
                " head -c 1M /dev/zero >> /config/fill; sleep 0.02; done'"
                " >/dev/null 2>&1 &"
            )
            deadline = time.monotonic() + 120
            while (answer := copy.strict()).ok and time.monotonic() < deadline:
                time.sleep(0.5)
            row.checks += 3
            Acceptance.want(row, "Действие при полном диске", answer, 503)
            for what, path in (
                ("Картинка", "/api/acceptance/latest.jpg"),
                ("Сырые настройки", "/api/config/raw"),
            ):
                Acceptance.want(row, what, copy.site.call("admin", "GET", path), 200)
            Acceptance.want(row, "Вход", copy.site.sign_in("admin", copy.password), 200)
            if copy.site.call("admin", "GET", "/api/action_log").status != 200:
                row.problems.append("журнал при полном диске не читается")

        with table.row(titles[1]) as row:
            copy.shell("touch /media/frigate/stop; sleep 1; rm -f /config/fill")
            deadline = time.monotonic() + 90
            while not (answer := copy.strict()).ok and time.monotonic() < deadline:
                time.sleep(1)
            row.checks += 2
            Acceptance.want(row, "Действие после сбоя", answer, 200)
            gaps = copy.entries("log.gap")
            if not gaps:
                row.problems.append("нет записи log.gap")
            else:
                row.notes.append(f"в log.gap: {gaps[0]['details']}")

        with table.row(titles[2]) as row:
            log = LOG_PATH
            copy.restart(f"cp {log} /config/old.db")
            for _ in range(5):
                Acceptance.want(row, "Новые действия", copy.strict(), 200)
            # the checkpoint follows once a minute and at the stop
            top = max(entry["seq"] for entry in copy.entries("other.change"))
            copy.restart(f"rm -f {log}-wal {log}-shm; cp /config/old.db {log}")
            found = copy.entries("log.integrity_failed")
            row.checks += 2
            if not found:
                row.problems.append("нет записи log.integrity_failed")
            else:
                row.notes.append(
                    f"причина: {(found[0]['details'] or {}).get('reason')}"
                )
                if found[0]["seq"] <= top:
                    row.problems.append("номера пропавших записей использованы снова")

        with table.row(titles[3]) as row:
            _fill_archive(copy, row)
    finally:
        copy.end()


# thirty pieces of video of 10 minutes and 1 MB each, the newest two hours old
_FOOTAGE = """
import os, sqlite3, time
folder = "/media/frigate/recordings/acceptance"
os.makedirs(folder, exist_ok=True)
# the program has its own user and must be able to delete the files
owner = os.stat("/media/frigate/recordings")
os.chown(folder, owner.st_uid, owner.st_gid)
log = sqlite3.connect("/config/frigate.db", timeout=30)
known = {row[1] for row in log.execute("PRAGMA table_info(recordings)")}
first = int(time.time()) - 7 * 3600
for number in range(30):
    path = f"{folder}/{number:02}.mp4"
    with open(path, "wb") as file:
        file.write(bytes(2**20))
    os.chown(path, owner.st_uid, owner.st_gid)
    begin = first + number * 600
    row = dict(
        id=f"{begin}.0-accept", camera="acceptance", path=path, start_time=begin,
        end_time=begin + 600, duration=600, motion=1, objects=1, segment_size=1.0,
        dBFS=0, regions=0, stream_type="main",
    )
    row = {name: value for name, value in row.items() if name in known}
    marks = ",".join("?" * len(row))
    log.execute(
        f"INSERT INTO recordings ({','.join(row)}) VALUES ({marks})",
        list(row.values()),
    )
log.commit()
"""


def _fill_archive(copy: Copy, row: Row) -> None:
    """Fill the disk of the archive: old video must go, and only that."""
    copy.restart(
        "sed -i 's/^    enabled: false/    enabled: true/' /config/config.yml"
        " && python3 -",
        _FOOTAGE,
    )

    def videos() -> list[str]:
        return copy.shell("ls /media/frigate/recordings/acceptance").split()

    before = videos()
    if len(before) != 30:
        raise NotTried("пробное видео не создано или стёрто раньше времени")
    Acceptance.want(row, "Действие до заполнения", copy.strict(), 200)
    chain = Chain()
    head = copy.site.call("admin", "GET", "/api/action_log/status").json()["head"]
    chain.see(head["seq"], head["hash"])
    copy.shell("head -c 200M /dev/zero > /media/frigate/fill 2>/dev/null; true")
    row.checks += 3
    # the free space is looked at every ten seconds
    deadline = time.monotonic() + 90
    while len(left := videos()) == len(before) and time.monotonic() < deadline:
        time.sleep(2)
    time.sleep(3)
    left = videos()
    if left == before:
        row.problems.append("старое видео не стёрто за 90 секунд")
    elif not left or left != before[-len(left) :]:
        row.problems.append("стёрто не самое старое видео")
    Acceptance.want(row, "Действие при полном архиве", copy.strict(), 200)
    links = [link(entry) for page in read_pages(copy.site, "admin") for entry in page][
        ::-1
    ]
    chain.check(links, row)
    row.notes[:] = [
        f"стёрто кусков видео: {len(before) - len(left)} из {len(before)}, "
        f"записей журнала на месте: {len(links)}",
        "журнал лежит на другом диске, чем архив",
    ]


# the names the script gives to what it makes
LEFT_BEHIND = (
    r"acc[0-9a-f]{1,7}(_(admin|viewer|guard|guest|role|cam1|cam2)"
    r"| (one|custom|case|case 2|b))"
)


def clean_old(run: Acceptance, options: argparse.Namespace) -> int:
    """Remove what interrupted runs have left behind, after a question."""
    left = run.find_left(LEFT_BEHIND)
    copies = []
    if options.container:
        own = (options.container, f"{options.container}-disk")
        copies = [
            name
            for name in docker("ps", "-a", "--format", "{{.Names}}").split()
            if re.fullmatch(r"action-log-copy-[0-9a-f]{6}(-disk)?", name)
            and name not in own
        ]
    names = [name for found in left.values() for name in found.values()] + copies
    if not names:
        print("От прошлых запусков ничего не осталось.")
        return 0
    print("Осталось от прошлых запусков:\n  " + "\n  ".join(names))
    if input("Удалить всё это? Напишите «да»: ").strip().lower() != "да":
        print("Ничего не удалено.")
        return 2
    row = Row("Уборка")
    run._take(left)
    run._remove_all(row)
    for name in copies:
        docker("rm", "-f", name, check=False)
        for disk in ("config", "media"):
            docker("volume", "rm", "-f", f"{name}-{disk}", check=False)
    still = [n for found in run.find_left(LEFT_BEHIND).values() for n in found.values()]
    for text in (*row.problems, *row.skipped, *row.notes):
        print(text)
    print(f"Осталось: {', '.join(still)}" if still else "Убрано.")
    return 1 if still else 0


def known_head(text: str) -> tuple[int, str]:
    """Read a number and a hash given by the operator."""
    number, _, value = text.partition(":")
    if not number.isdigit() or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("нужно НОМЕР:ХЕШ, хеш из 64 знаков")
    return int(number), value


def parse_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Приёмка журнала действий")
    parser.add_argument("address", help="адрес программы, https://сервер:8971")
    parser.add_argument("--user", default="admin", help="имя администратора")
    parser.add_argument(
        "--password", help="пароль; лучше переменная ACCEPTANCE_PASSWORD или вопрос"
    )
    parser.add_argument("--container", help="имя контейнера: проверить и сбои")
    parser.add_argument("--internal", help="адрес внутреннего порта, http://...:5000")
    parser.add_argument("--mqtt", help="адрес брокера MQTT без пароля, сервер:1883")
    parser.add_argument("--camera", help="камера для пробной роли")
    parser.add_argument(
        "--delete-video",
        action="store_true",
        help="удалить один настоящий кусок архива (только на пробной системе)",
    )
    parser.add_argument(
        "--quick", action="store_true", help="не ждать 11 минут конца просмотра"
    )
    parser.add_argument(
        "--no-copy", action="store_true", help="не запускать вторую копию программы"
    )
    parser.add_argument(
        "--reading",
        action="store_true",
        help="только чтение журнала, ничего не создавать и не менять",
    )
    parser.add_argument(
        "--refused",
        action="append",
        default=[],
        metavar="ИМЯ",
        help="для --reading: кому журнал закрыт; пароль спросит или возьмёт из "
        "переменной ACCEPTANCE_PASSWORD_ИМЯ",
    )
    parser.add_argument(
        "--my-address",
        metavar="АДРЕС",
        help="какой адрес этого компьютера видит сервер, если между ними есть "
        "другое устройство",
    )
    parser.add_argument(
        "--known",
        action="append",
        default=[],
        type=known_head,
        metavar="НОМЕР:ХЕШ",
        help="запись и её хеш из прошлого отчёта или CSV: заметить, что журнал "
        "переписан до этого запуска",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="только убрать то, что осталось от прерванного запуска",
    )
    parser.add_argument("--copy-memory", default="3g", help="память второй копии")
    parser.add_argument("--report", help="файл отчёта, иначе в текущей папке")
    parser.add_argument(
        "--window", type=float, default=GROUP_SECONDS, help=argparse.SUPPRESS
    )
    options = parser.parse_args()
    options.password = (
        options.password
        or os.environ.get("ACCEPTANCE_PASSWORD")
        or getpass.getpass(f"Пароль {options.user}: ")
    )
    return options


STEPS = {
    "try_known_people": "Вход людей без права читать журнал",
    "try_users": "Пользователи и роли",
    "try_sign_in": "Вход и выход",
    "try_live": "Просмотр вживую",
    "try_archive": "Просмотр архива",
    "try_images": "Снимки и события",
    "try_exports": "Экспорты",
    "try_downloads": "Скачивания",
    "try_settings": "Настройки",
    "try_commands": "Команды камере",
    "try_probes": "Проверка камеры",
    "try_deletions": "Удаления и прочие изменения",
    "try_without_sign_in": "Запросы без входа",
    "try_reading": "Чтение журнала",
    "wait_for_groups": "Конец групп",
    "try_locked": "Занятый журнал",
    "try_restart": "Перезапуск",
    "try_kill": "Жёсткое отключение",
}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    options = parse_options()
    table = Table()
    run = Acceptance(options, table)
    began = datetime.now()
    run.prepare()
    if options.clean:
        return clean_old(run, options)

    steps: list[Callable[[], None]] = [
        run.try_users,
        run.try_sign_in,
        run.try_live,
        run.try_archive,
        run.try_images,
        run.try_exports,
        run.try_downloads,
        run.try_settings,
        run.try_commands,
        run.try_probes,
        run.try_deletions,
        run.try_without_sign_in,
        run.try_reading,
        run.wait_for_groups,
    ]
    if options.reading:
        steps = [run.try_known_people, run.try_without_sign_in, run.try_reading]
        options.container = None
    if options.container:
        steps += [run.try_locked, run.try_restart, run.try_kill]
    try:
        with table.row("Камеры с архивом найдены", core=not options.reading) as row:
            run.find_footage()
            row.checks += 1
        for step in steps:
            try:
                step()
            except NotTried as err:
                table.note_not_tried(STEPS[step.__name__], str(err))
            except Exception as err:  # noqa: BLE001
                text = f"проверка прервана: {reason(err)}"
                table.rows.append(Row(STEPS[step.__name__], problems=[text]))
            # the newest entry between two steps: nothing before it may change
            with contextlib.suppress(Exception):
                run.status()
        if options.reading:
            table.note_not_tried(
                "Все действия и сбои", "включено только чтение (--reading)"
            )
        else:
            table.note_not_tried(
                "Помощник AI: наблюдение, экспорт и кадры из чата",
                "скрипт не отправляет кадры внешней службе",
            )
            for title, why in UNCHECKED:
                table.note_not_tried(title, why)
            if not options.container:
                table.note_not_tried(
                    "Сбои: занятый журнал, отключение, полный диск, старая копия",
                    "имя контейнера не задано (--container)",
                )
    finally:
        if not options.reading:
            run.clean_up()
    run.try_integrity()
    try:
        run.judge()
    except Exception as err:  # noqa: BLE001
        table.rows.append(Row("Сравнение с журналом", problems=[reason(err)]))
    if options.container:
        try_copy(table, options)

    print(f"\n{table.show()}")
    name = options.report or f"action-log-{began:%Y-%m-%d_%H%M}.md"
    with open(name, "w", encoding="utf-8") as file:
        head = f"{began:%d.%m.%Y %H:%M}, адрес {run.site.host}:{run.site.port}."
        file.write(table.markdown(head))
        if run.chain.heads:
            seq = max(run.chain.heads)
            file.write(
                "\nПоследняя известная запись. Сохраните её не на сервере и дайте "
                "следующему запуску:\n\n"
                f"`--known {seq}:{run.chain.heads[seq]}`\n"
            )
    print(f"Отчёт: {name}")
    code = table.verdict()
    if code == 2:
        print("Главное не проверено: этот запуск ничего не доказывает.")
    return code


if __name__ == "__main__":
    sys.exit(main())
