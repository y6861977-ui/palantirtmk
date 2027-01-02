"""Measures an installed system and writes a page for the acceptance certificate.

Runs on the server with the Python of the system image, started by check.sh, which
passes what only the host knows in <state>/facts.env. Needs no internet, changes no
settings and deletes no data. Everything the person reads is Russian.

The rule for every line: "passed" only if something was measured (or a person
answered) and nothing was wrong. What could not be measured is "not checked".
"""

from __future__ import annotations

import argparse
import getpass
import html
import http.client
import json
import math
import os
import socket
import ssl
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from functools import partial
from typing import Any
from urllib.parse import quote, urljoin

PASSED, FAILED, NOT_CHECKED = "passed", "failed", "not_checked"
WORDS = {PASSED: "пройдено", FAILED: "НЕ ПРОЙДЕНО", NOT_CHECKED: "не проверено"}
ASHGABAT = timezone(timedelta(hours=5))
ZONE = "Asia/Ashgabat"
RECORDINGS = "/media/frigate/recordings"
FILL_FILE = "ptmk-test-fill"

# the newest minutes are still on their way into the database
LAG_SECONDS = 120
# segments do not join to the millisecond; a longer hole is missing video
GAP_SECONDS = 2.0
# a clock that was set back by this much may hide a hole of the same length
CLOCK_STEP_SECONDS = 2.0
# roadmap: "not more than tens of seconds per camera"
LOSS_SECONDS = 60
# the guide promises 5 to 10 minutes after the power is back
START_SECONDS = 600
DAY_SECONDS = 86400
WEEK_HOURS = 168
POWER_RUNS = 3

MAX_CPU_PERCENT = 85
MIN_FREE_MEMORY_PERCENT = 10
MAX_LOST_FRAMES_PERCENT = 5
MIN_FPS_SHARE = 0.9
MIN_DISK_MB = 30
DISK_RESERVE = 10
DISK_TEST_MB = 256
MAX_WAL_MB = 100
MAX_RTC_SECONDS = 60
MAX_BACKUP_HOURS = 50
# what an answer of an unexpected form leads to
ODD = (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError)
OPEN_PORTS = (8971, 8555)
CLOSED_PORTS = (5000, 8554)

TESTS = {
    "power": "Отключение питания",
    "disk": "Полный диск",
    "offline": "Сутки без Интернета",
    "zone": "Смена часового пояса",
}
TEST_NUMBERS = {"power": "3", "disk": "5", "offline": "6", "zone": "14"}

QUESTIONS = (
    (
        "live",
        "1",
        "Живая картинка видна у каждой камеры",
        "Проверьте питание, кабель и пароль камеры, по которой нет картинки.",
    ),
    (
        "motion",
        "1",
        "Человек прошёл перед каждой камерой, и событие появилось",
        "Проверьте, что для камеры включён поиск объектов, и повторите днём.",
    ),
    (
        "kit",
        "2",
        "Установка прошла с накопителя без Интернета, а набор с испорченным файлом установщик не принял",
        "Сообщите в офис, на каком шаге это не получилось.",
    ),
    (
        "remote",
        "4",
        "После перезагрузки, пока никто не вошёл на сервере, система открылась с другого компьютера",
        "Наберите sudo ptmk status и проверьте адрес и кабель сети.",
    ),
    (
        "android",
        "7",
        "На телефоне с Android открываются живая картинка, архив с перемоткой и сохранение фрагмента",
        "Запишите модель телефона и браузер и сообщите в офис.",
    ),
    (
        "iphone",
        "7",
        "На iPhone открываются живая картинка, архив с перемоткой и сохранение фрагмента",
        "Запишите модель телефона и версию iOS и сообщите в офис.",
    ),
    (
        "export",
        "акт",
        "Фрагмент сохраняется файлом и открывается на другом компьютере",
        "Сохраните фрагмент ещё раз, а если не открывается, сообщите в офис.",
    ),
    (
        "users",
        "акт",
        "Каждый пользователь входит под своим именем и видит только то, что должен",
        "Исправьте роль пользователя в настройках и проверьте вход ещё раз.",
    ),
    (
        "language",
        "15",
        "Носитель языка прошёл основные экраны на туркменском (только после утверждения перевода)",
        "Запишите непонятные слова и передайте их в офис.",
    ),
    (
        "update",
        "16",
        "Обновление и возврат к прошлой версии прошли, архив на месте",
        "Сделайте sudo ptmk support-info и передайте файл в офис.",
    ),
)


@dataclass
class Row:
    """One line of the page; its result follows from what was noted."""

    number: str
    title: str
    found: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    measured: int = 0
    who: str = "программа"

    @property
    def result(self) -> str:
        """Failed beats not checked, and not checked beats passed."""
        if self.problems:
            return FAILED
        if self.skipped or not self.measured:
            return NOT_CHECKED
        return PASSED

    def good(self, text: str) -> None:
        """Note a measurement that is as it should be."""
        self.measured += 1
        self.found.append(text)

    def bad(self, text: str, advice: str) -> None:
        """Note a fault and the one sentence about what to do."""
        self.measured += 1
        self.problems.append(text)
        if advice not in self.advice:
            self.advice.append(advice)

    def skip(self, text: str) -> None:
        """Note what could not be measured and why."""
        self.skipped.append(text)

    def judge(self, right: bool, text: str, advice: str) -> None:
        """Note a measurement as good or bad."""
        if right:
            self.good(text)
        else:
            self.bad(text, advice)

    def as_dict(self) -> dict[str, Any]:
        """The row for the kept results."""
        return {**asdict(self), "result": self.result}


def measured(number_: str, title: str, measure: Callable[[], Row]) -> Row:
    """The row of a measurement; an answer nobody expected is "not checked"."""
    try:
        return measure()
    except ODD:
        row = Row(number_, title)
        row.skip("программа ответила не так, как ожидалось")
        return row


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def say(text: str = "") -> None:
    """Print for the person at the keyboard."""
    print(text, flush=True)


def local(moment: float, form: str = "%d.%m.%Y %H:%M:%S") -> str:
    """A moment in the time of Ashgabat."""
    return datetime.fromtimestamp(moment, ASHGABAT).strftime(form)


def length(seconds: float) -> str:
    """Seconds as a person says them, always with the seconds themselves."""
    whole = round(seconds)
    if whole < 120:
        return f"{whole} с"
    if whole < 7200:
        return f"{whole} с ({whole / 60:.0f} мин)"
    return f"{whole} с ({whole / 3600:.1f} ч)"


def number(value: Any) -> float | None:
    """A finite number, or None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) else None


def read_json(path: str, default: Any) -> Any:
    """Read a kept file; a missing or broken one is the default."""
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def is_moment(value: Any) -> bool:
    """A time that can be printed."""
    moment = number(value)
    return moment is not None and 0 < moment < 1e10 and not isinstance(value, str)


def is_row(value: Any) -> bool:
    """A row as Row.as_dict() writes it."""
    return (
        isinstance(value, dict)
        and all(isinstance(value.get(k), str) for k in ("number", "title", "who"))
        and all(
            isinstance(value.get(key), list)
            and all(isinstance(text, str) for text in value[key])
            for key in ("found", "problems", "advice", "skipped")
        )
        and isinstance(value.get("measured"), int)
        and value.get("result") in WORDS
        # a failure has to say what is wrong and what to do
        and (value["result"] != FAILED or bool(value["problems"] and value["advice"]))
    )


def is_run(value: Any) -> bool:
    """A finished test as finish_test() returns it."""
    return (
        isinstance(value, dict)
        and value.get("kind") in TESTS
        and is_moment(value.get("began"))
        and is_row(value.get("row"))
    )


def read_last(state: str) -> dict[str, Any] | None:
    """The last full check; empty if there was none, None if it is damaged."""
    path = os.path.join(state, "last.json")
    if not os.path.exists(path):
        return {}
    last = read_json(path, None)
    if (
        isinstance(last, dict)
        and isinstance(last.get("rows"), list)
        and all(is_row(row) for row in last["rows"])
        and is_moment(last.get("at"))
        and number(last.get("hours")) is not None
    ):
        return last
    return None


def read_runs(state: str) -> list[Any]:
    """The finished tests; what is damaged stays in the list as it is."""
    path = os.path.join(state, "tests.json")
    runs = read_json(path, None if os.path.exists(path) else [])
    return runs if isinstance(runs, list) else [runs]


def read_answers(state: str) -> dict[str, Any]:
    """The answers of the person; a damaged one counts as not given."""
    answers = read_json(os.path.join(state, "answers.json"), {})
    if not isinstance(answers, dict):
        return {}
    return {
        key: held
        for key, held in answers.items()
        if isinstance(held, dict)
        and is_moment(held.get("at"))
        and isinstance(held.get("value"), dict if key == "ports" else bool)
    }


def read_pending(state: str, kind: str) -> dict[str, Any] | None:
    """The state before a test, or None if it is missing or damaged."""
    pending = read_json(os.path.join(state, f"before-{kind}.json"), None)
    try:
        space = pending["space"]
        whole = (
            is_moment(pending["at"])
            and all(number(space[key]) is not None for key in ("free", "fill"))
            and isinstance(pending["log"], int | None)
            and bool(pending["cameras"])
            and all(
                isinstance(camera["title"], str)
                and isinstance(camera["recording"], bool)
                and (camera["oldest"] is None or is_moment(camera["oldest"]))
                for camera in pending["cameras"].values()
            )
        )
    except ODD:
        return None
    return pending if whole else None


def write_text(path: str, text: str) -> None:
    """Write so that a power cut leaves the old or the new file."""
    new = f"{path}.new"
    with open(new, "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, path)
    folder = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def read_facts(path: str) -> dict[str, str]:
    """What check.sh found out about the computer, one KEY=value per line."""
    facts = {}
    try:
        with open(path, encoding="utf-8") as file:
            for line in file:
                key, mark, value = line.rstrip("\n").partition("=")
                if mark:
                    facts[key] = value
    except OSError:
        pass
    return facts


def clock_offset() -> float:
    """Difference of the clock people set and the one that only counts.

    It stays the same until the next start, unless somebody sets the clock.
    """
    return time.time() - time.monotonic()


def jump_text(shift: float) -> str:
    """A jump of the clock in words."""
    way = "назад" if shift < 0 else "вперёд"
    return (
        f"часы переводили {way} на {length(abs(shift))}, пропуски по ним не сосчитать"
    )


def clock_doubts(facts: dict[str, str], after: float) -> list[str]:
    """Why times since then do not prove that nothing is missing, if they do not."""
    since, last = number(facts.get("CLOCK_SINCE")), number(facts.get("CLOCK_LAST"))
    if since is None or last is None:
        return ["не видно, переводили ли за это время часы"]
    doubts = []
    if since > after:
        doubts.append(
            f"до {local(since)} не видно, переводили ли часы: журнал компьютера короче"
        )
    steps = [(since, clock_offset() - last)]
    for text in facts.get("CLOCK_STEPS", "").split():
        moment, shift = (number(part) for part in text.partition(":")[::2])
        if moment is None or shift is None:
            return ["не видно, переводили ли за это время часы"]
        # seen from either side of the jump
        if max(moment, moment + shift) > after:
            steps.append((moment, shift))
    return doubts + [
        jump_text(shift) for _, shift in steps if abs(shift) > CLOCK_STEP_SECONDS
    ]


def ask(question: str) -> str:
    """Ask the person; closed input is an empty answer."""
    print(f"{question}: ", end="", flush=True)
    try:
        return input().strip()
    except EOFError:
        say()
        return ""


def ask_yes(question: str) -> bool | None:
    """Yes, no, or None when the person leaves it open."""
    while True:
        answer = ask(f"{question} (да / нет / Enter: не проверяли)").lower()
        if answer in ("да", "д", "yes", "y"):
            return True
        if answer in ("нет", "н", "no", "n"):
            return False
        if not answer:
            return None
        say("  Ответьте «да» или «нет», можно латинскими буквами: yes, no.")


# ---------------------------------------------------------------------------
# the program, as a browser sees it
# ---------------------------------------------------------------------------
class Site:
    """One session of the administrator; the password is used once and forgotten."""

    def __init__(self, host: str, port: int, tls: bool = True) -> None:
        self.host, self.port, self.tls = host, port, tls
        self.cookie = ""
        # the certificate of a server is its own, and this is the same computer
        self.context = ssl.create_default_context()
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE

    def call(
        self, method: str, path: str, body: Any = None, timeout: float = 60
    ) -> tuple[int, bytes]:
        """Send one request; status 0 means there was no answer."""
        headers = {"X-CSRF-TOKEN": "1", "X-Cache-Bypass": "1"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        connection: http.client.HTTPConnection
        if self.tls:
            connection = http.client.HTTPSConnection(
                self.host, self.port, timeout=timeout, context=self.context
            )
        else:
            connection = http.client.HTTPConnection(
                self.host, self.port, timeout=timeout
            )
        try:
            connection.request(method, path, data, headers)
            answer = connection.getresponse()
            content = answer.read()
            held = [
                line.partition(";")[0]
                for line in answer.headers.get_all("Set-Cookie") or []
            ]
            # an answer may renew the session
            held = [pair for pair in held if pair.partition("=")[2]]
            if held and answer.status < 400:
                self.cookie = "; ".join(held)
            return answer.status, content
        except (OSError, http.client.HTTPException):
            return 0, b""
        finally:
            connection.close()

    def get(self, path: str, timeout: float = 60) -> Any:
        """The JSON of an address, or None."""
        status, content = self.call("GET", path, timeout=timeout)
        if status != 200:
            return None
        try:
            return json.loads(content)
        except ValueError:
            return None

    def sign_in(self, user: str, password: str) -> int:
        """Open the session and return the status."""
        return self.call("POST", "/api/login", {"user": user, "password": password})[0]


def sign_in(site: Site) -> bool:
    """Ask for name and password, three times at most."""
    say("Нужен вход администратора. Пароль не показывается и не сохраняется.")
    for _ in range(3):
        user = ask("Имя администратора")
        if not user:
            return False
        if sys.stdin.isatty():
            password = getpass.getpass("Пароль: ")
        else:
            password = sys.stdin.readline().rstrip("\r\n")
        status = site.sign_in(user, password)
        del password
        if status == 200:
            profile = site.get("/api/profile") or {}
            if profile.get("role") == "admin":
                return True
            site.cookie = ""
            say("  Этот пользователь не администратор.")
        elif status == 0:
            say("  Программа не отвечает. Наберите sudo ptmk status.")
            return False
        elif status == 429:
            say("  Слишком много попыток. Подождите минуту.")
            return False
        else:
            say("  Имя или пароль не подошли.")
    return False


# ---------------------------------------------------------------------------
# recordings
# ---------------------------------------------------------------------------
def holes(
    spans: list[tuple[float, float]], after: float, before: float
) -> list[tuple[float, float]]:
    """Times without video between after and before, longer than GAP_SECONDS."""
    found, end = [], after
    for begin, stop in sorted(spans):
        if begin >= before:
            break
        if begin - end > GAP_SECONDS:
            found.append((end, begin))
        end = max(end, stop)
    if before - end > GAP_SECONDS:
        found.append((end, before))
    return found


def coverage(
    site: Site, camera: str, after: float, before: float
) -> list[tuple[float, float]] | None:
    """Recorded times of a camera, asked day by day; None if there is no answer."""
    spans: list[tuple[float, float]] = []
    while after < before:
        until = min(after + DAY_SECONDS, before)
        content = site.get(
            f"/api/{quote(camera)}/recordings/coverage?after={after}&before={until}"
        )
        if not isinstance(content, dict) or not isinstance(content.get("spans"), list):
            return None
        for span in content["spans"]:
            held = span if isinstance(span, dict) else {}
            begin, end = number(held.get("start_time")), number(held.get("end_time"))
            if begin is None or end is None:
                return None
            spans.append((begin, end))
        after = until
    return spans


def hours_recorded(site: Site, camera: str) -> dict[float, float] | None:
    """Recorded seconds for each hour of the archive, by the beginning of the hour."""
    days = site.get(f"/api/{quote(camera)}/recordings/summary?timezone=UTC")
    if not isinstance(days, list):
        return None
    hours = {}
    try:
        for day in days:
            midnight = datetime.fromisoformat(day["day"]).replace(tzinfo=UTC)
            for hour in day["hours"]:
                begin = midnight.timestamp() + int(hour["hour"]) * 3600
                hours[begin] = float(hour["duration"])
    except ODD:
        return None
    return hours


def oldest(site: Site, camera: str) -> float | None:
    """The beginning of the archive of a camera."""
    hours = hours_recorded(site, camera)
    if not hours:
        return None
    first = min(hours)
    spans = coverage(site, camera, first, first + 3600)
    return min(begin for begin, _ in spans) if spans else first


def opens(site: Site, camera: str, begin: float, end: float) -> bool:
    """Does the player get a playlist and real video for this time?"""
    path = f"/vod/{quote(camera)}/start/{begin:.0f}/end/{end:.0f}/master.m3u8"
    for _ in range(3):
        status, content = site.call("GET", path)
        if status != 200 or not content.startswith(b"#EXTM3U"):
            return False
        names = [
            line.strip()
            for line in content.decode("utf-8", "replace").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        if not names:
            return False
        following = urljoin(path, names[0])
        # the address may be a full one with the name of the server
        if "://" in following:
            following = "/" + following.split("://", 1)[1].partition("/")[2]
        path = following
        if ".m3u8" not in path:
            status, content = site.call("GET", path)
            return status == 200 and len(content) > 1000
    return False


# ---------------------------------------------------------------------------
# measurements of the computer
# ---------------------------------------------------------------------------
def cpu_times() -> tuple[int, int]:
    """Busy and total time of all processors since the start."""
    with open("/proc/stat", encoding="ascii") as file:
        times = [int(value) for value in file.readline().split()[1:9]]
    idle = times[3] + times[4]
    return sum(times) - idle, sum(times)


def memory() -> dict[str, float]:
    """Memory in MB."""
    values = {}
    with open("/proc/meminfo", encoding="ascii") as file:
        for line in file:
            name, _, value = line.partition(":")
            values[name] = int(value.split()[0]) / 1024
    return values


def disk_speed(folder: str, size_mb: int = DISK_TEST_MB) -> tuple[float, float] | str:
    """Write and read speed in MB/s, or why it was not measured.

    The file never has a name, so nothing stays behind, not even after a power cut.
    """
    space = os.statvfs(folder)
    if space.f_bavail * space.f_frsize < (size_mb + 1024) * 1048576:
        return "на диске записей мало места для измерения"
    try:
        file = os.open(folder, os.O_TMPFILE | os.O_RDWR, 0o600)
    except OSError as err:
        return f"диск записей не принял временный файл ({err.strerror})"
    try:
        block = os.urandom(4 * 1048576)
        began = time.monotonic()
        for _ in range(size_mb // 4):
            os.write(file, block)
        os.fsync(file)
        written = time.monotonic() - began
        os.posix_fadvise(file, 0, 0, os.POSIX_FADV_DONTNEED)
        os.lseek(file, 0, os.SEEK_SET)
        began = time.monotonic()
        while os.read(file, len(block)):
            pass
        read = time.monotonic() - began
        return size_mb / max(written, 1e-6), size_mb / max(read, 1e-6)
    except OSError as err:
        return f"диск записей не принял временный файл ({err.strerror})"
    finally:
        os.close(file)


# ---------------------------------------------------------------------------
# the check
# ---------------------------------------------------------------------------
@dataclass
class Look:
    """What the program said, collected once for all rows."""

    config: dict[str, Any]
    samples: list[dict[str, Any]]
    usages: dict[str, Any]
    cpu: float | None
    memory: dict[str, float] | None

    @property
    def cameras(self) -> dict[str, Any]:
        """Settings of the cameras that are switched on."""
        return {
            name: camera
            for name, camera in sorted(self.config.get("cameras", {}).items())
            if camera.get("enabled")
        }

    def values(self, camera: str, key: str) -> list[float]:
        """One reading of a camera in all samples."""
        found = [
            number(sample.get("cameras", {}).get(camera, {}).get(key))
            for sample in self.samples
        ]
        return [value for value in found if value is not None]


def read_config(site: Site) -> dict[str, Any] | None:
    """The settings, or None if they do not name the cameras."""
    config = site.get("/api/config")
    cameras = config.get("cameras") if isinstance(config, dict) else None
    if not isinstance(cameras, dict):
        return None
    if not all(isinstance(camera, dict) for camera in cameras.values()):
        return None
    return config


def title_of(name: str, camera: dict[str, Any]) -> str:
    """The name people see."""
    return f"Камера «{camera.get('friendly_name') or name}»"


def look(site: Site, seconds: int) -> Look | None:
    """Collect settings, and the load over some time."""
    config = read_config(site)
    if config is None:
        return None
    say(f"Измеряю нагрузку и кадры, {seconds} секунд...")
    samples = []
    try:
        before = cpu_times()
    except (OSError, ValueError, IndexError):
        before = None
    end = time.monotonic() + seconds
    while True:
        stats = site.get("/api/stats")
        if isinstance(stats, dict):
            samples.append(stats)
        left = end - time.monotonic()
        if left <= 0:
            break
        time.sleep(min(left, 15))
    load = None
    if before is not None:
        busy, total = cpu_times()
        if total > before[1]:
            load = (busy - before[0]) / (total - before[1]) * 100
    try:
        free = memory()
    except (OSError, ValueError, IndexError):
        free = None
    usages = site.get("/api/recordings/storage")
    return Look(config, samples, usages if isinstance(usages, dict) else {}, load, free)


def rate(text: Any) -> float | None:
    """Frames per second from "25/1"."""
    above, _, below = str(text or "").partition("/")
    top, bottom = number(above), number(below or 1)
    if not top or not bottom:
        return None
    return top / bottom


def check_streams(site: Site, name: str, camera: dict[str, Any]) -> Row:
    """Both streams answer, and are what the settings say."""
    row = Row("1", f"{title_of(name, camera)}: потоки")
    inputs = camera.get("ffmpeg", {}).get("inputs", [])
    roles = [set(entry.get("roles", [])) for entry in inputs]
    probes = site.get(f"/api/ffprobe?paths=camera:{quote(name)}&detailed=true", 90)
    if not isinstance(probes, list) or not probes or len(probes) != len(inputs):
        row.skip("программа не ответила, какие потоки отдаёт камера")
        return row
    if not any("record" in have and "detect" not in have for have in roles):
        row.bad(
            "запись и поиск берут один и тот же поток",
            "Добавьте второй, малый поток камеры для поиска.",
        )
    detect = camera.get("detect", {})
    for have, probe in zip(roles, probes):
        label = "+".join(
            word
            for role, word in (
                ("record", "запись"),
                ("detect", "поиск"),
                ("audio", "звук"),
            )
            if role in have
        )
        label = f"поток «{label or 'без назначения'}»"
        output = probe.get("stdout") or {}
        video = next(
            (s for s in output.get("streams", []) if s.get("codec_type") == "video"),
            None,
        )
        if probe.get("return_code") != 0 or video is None:
            row.bad(
                f"{label}: камера не отвечает",
                "Проверьте питание, кабель, адрес и пароль камеры.",
            )
            continue
        width, height = video.get("width"), video.get("height")
        fps = rate(video.get("avg_frame_rate")) or rate(video.get("r_frame_rate"))
        codec = str(video.get("codec_name") or "?").upper()
        text = f"{label}: {codec}, {width}x{height}"
        text += f", {fps:.0f} кадров/с" if fps else ", частота кадров не названа"
        if not width or not height:
            row.skip(f"{label}: размер картинки не определился")
            continue
        row.good(text)
        if "detect" not in have:
            continue
        wanted = (detect.get("width"), detect.get("height"))
        if all(wanted) and wanted != (width, height):
            row.bad(
                f"в настройках поиска стоит {wanted[0]}x{wanted[1]}, камера отдаёт {width}x{height}",
                "Поставьте в настройках поиска тот размер, который отдаёт камера.",
            )
        asked = number(detect.get("fps"))
        if not fps or not asked:
            row.skip("частоту кадров потока «поиск» сравнить не с чем")
        else:
            row.judge(
                fps >= asked * MIN_FPS_SHARE,
                f"в настройках поиска {asked:.0f} кадров/с, камера отдаёт {fps:.0f}",
                "Поднимите частоту малого потока в камере или уменьшите её в настройках поиска.",
            )
    return row


def check_frames(name: str, camera: dict[str, Any], seen: Look) -> Row:
    """Frames that arrive and frames that are thrown away."""
    row = Row("1", f"{title_of(name, camera)}: кадры")
    arrived = seen.values(name, "camera_fps")
    if not arrived:
        row.skip("программа не сообщила о кадрах")
        return row
    wanted = number(camera.get("detect", {}).get("fps"))
    average = sum(arrived) / len(arrived)
    if wanted:
        row.judge(
            average >= wanted * MIN_FPS_SHARE,
            f"приходит {average:.1f} кадра/с из {wanted:.0f}",
            "Проверьте кабель, коммутатор и частоту кадров в самой камере.",
        )
    else:
        row.skip("в настройках нет частоты кадров")
    lost = seen.values(name, "skipped_pct")
    dropped = seen.values(name, "dropped_pct")
    if not lost:
        row.skip("программа не сообщила о потерянных кадрах")
    for values, word in ((lost, "пропущено"), (dropped, "отброшено")):
        if values:
            share = sum(values) / len(values)
            row.judge(
                share <= MAX_LOST_FRAMES_PERCENT,
                f"{word} {share:.1f} % кадров",
                "Компьютер не успевает: уменьшите частоту поиска до 5 кадров/с или размер малого потока.",
            )
    return row


def check_recording(
    site: Site,
    name: str,
    camera: dict[str, Any],
    seen: Look,
    now: float,
    hours: float,
    facts: dict[str, str],
) -> tuple[Row, list[tuple[float, float]]]:
    """Gaps in the recording over the chosen time."""
    row = Row("13", f"{title_of(name, camera)}: запись без пропусков за {hours:g} ч")
    record = camera.get("record", {})
    if not record.get("enabled"):
        row.bad("запись выключена", "Включите запись этой камеры в настройках.")
        return row, []
    state = (
        seen.samples[-1].get("cameras", {}).get(name, {}).get("record", {})
        if seen.samples
        else {}
    )
    status = state.get("status")
    if status in ("error", "offline", "off"):
        row.bad(
            "прямо сейчас запись не идёт",
            "Проверьте камеру и диск записей, причина написана в уведомлениях программы.",
        )
    days = number(record.get("continuous", {}).get("days")) or 0
    if days <= 0:
        row.skip("настроена запись только по движению, пропуски не отличить от покоя")
        return row, []
    before = now - LAG_SECONDS
    after = before - hours * 3600
    spans = coverage(site, name, after, before)
    known = hours_recorded(site, name)
    if spans is None or known is None:
        row.skip("программа не ответила о записях")
        return row, []
    if not spans:
        row.bad(
            "за это время нет ни одной записи",
            "Проверьте камеру и диск записей, потом подождите пять минут и повторите.",
        )
        return row, []
    first = min(begin for begin, _ in spans)
    started = after
    if not known:
        row.skip("программа не назвала, с какого времени есть архив")
    # no older video at all: the camera was added later, that is not a hole
    if first - after > GAP_SECONDS and min(known, default=after) > after - 3600:
        older = coverage(site, name, after - 7200, after)
        if older is None or not older:
            started = first
            row.skip(
                f"архив начинается {local(first)}, проверено только {length(before - first)}"
            )
    if days * 24 < hours:
        row.skip(f"сплошная запись хранится только {days:g} дн.")
        started = max(started, now - days * DAY_SECONDS + 7200)
    for doubt in clock_doubts(facts, started):
        row.skip(doubt)
    missing = holes(spans, started, before)
    if missing:
        total = sum(end - begin for begin, end in missing)
        worst = sorted(missing, key=lambda hole: hole[0] - hole[1])[:5]
        where = "; ".join(
            f"{local(begin)}, {length(end - begin)}" for begin, end in sorted(worst)
        )
        row.bad(
            f"не хватает {length(total)}, пропусков {len(missing)}: {where}",
            "Сравните время пропусков с отключениями света и перезагрузками, а если их не было, проверьте кабель и питание камеры.",
        )
    else:
        row.good(f"пропусков длиннее {GAP_SECONDS:g} с нет")
    return row, spans


def check_archive(
    site: Site, name: str, camera: dict[str, Any], spans: list[tuple[float, float]]
) -> Row:
    """One piece of every recorded day really opens."""
    row = Row("13", f"{title_of(name, camera)}: архив открывается")
    days: dict[str, tuple[float, float]] = {}
    for begin, end in spans:
        # a span over midnight belongs to every day it touches
        while begin < end:
            midnight = (
                math.floor((begin + 18000) / DAY_SECONDS) + 1
            ) * DAY_SECONDS - 18000
            stop = min(end, midnight)
            day = local(begin, "%d.%m.%Y")
            held = days.get(day, (0.0, 0.0))
            if stop - begin > held[1] - held[0]:
                days[day] = (begin, stop)
            begin = stop
    tried = 0
    for day, (begin, end) in days.items():
        if end - begin < 20:
            continue
        tried += 1
        middle = (begin + end) / 2
        if not opens(site, name, middle - 10, middle + 10):
            row.bad(
                f"запись за {day} не открылась",
                "Откройте этот день в программе, а если он не открывается и там, позвоните в офис.",
            )
    if not tried:
        row.skip("нет записи, которую можно открыть")
    elif not row.problems:
        row.good(f"открыт отрывок за каждый из дней: {tried}")
    return row


def check_space(site: Site, seen: Look) -> Row:
    """How many days fit on the disk, from what the cameras really write."""
    row = Row("13", "Место и срок архива")
    storage = (
        seen.samples[-1].get("service", {}).get("storage", {}).get(RECORDINGS, {})
        if seen.samples
        else {}
    )
    total, used, free = (number(storage.get(key)) for key in ("total", "used", "free"))
    if total is None or used is None or free is None:
        row.skip("программа не сообщила о диске записей")
        return row
    row.found.append(f"диск {total / 1024:.0f} ГБ, свободно {free / 1024:.0f} ГБ")
    per_hour, archive, short, wanted = 0.0, 0.0, False, 0.0
    for name, camera in seen.cameras.items():
        record = camera.get("record", {})
        if not record.get("enabled"):
            continue
        usage = seen.usages.get(name, {})
        size = number(usage.get("usage")) or 0.0
        recent = number(usage.get("bandwidth")) or 0.0
        archive += size
        main = number(usage.get("streams", {}).get("main", {}).get("usage")) or 0.0
        sub = (
            number(usage.get("streams", {}).get("sub", {}).get("bandwidth"))
            if usage.get("streams", {}).get("sub")
            else 0.0
        )
        recorded = sum((hours_recorded(site, name) or {}).values()) / 3600
        average = main / recorded + (sub or 0.0) if recorded > 1 and main else 0.0
        if recorded < 24:
            # day and night differ, so less than a day is an estimate
            short = True
            average = max(average, recent)
        if not average:
            row.skip(f"{title_of(name, camera)}: ещё не известно, сколько она пишет")
            continue
        per_hour += average
        kept = number(record.get("continuous", {}).get("days")) or 0.0
        if kept <= 0:
            row.skip(
                f"{title_of(name, camera)}: запись только по движению, срок зависит от движения"
            )
        wanted = max(wanted, kept)
    if not per_hour:
        row.skip("камеры ещё ничего не записали")
        return row
    others = max(used - archive, 0.0)
    # the program keeps an hour free, the nightly copies two GB
    room = total - others - per_hour - 2048
    days = max(room, 0.0) / per_hour / 24
    text = f"камеры пишут {per_hour / 1024:.1f} ГБ в час, архива хватит на {days:.1f} дн., в настройках {wanted:g} дн."
    row.judge(
        days >= wanted,
        text,
        "Поставьте меньший срок хранения, уменьшите поток камер или поставьте диск больше, и впишите в акт настоящий срок.",
    )
    if short:
        row.skip("записано меньше суток, это только оценка: повторите через день")
    if seen.samples[-1].get("service", {}).get("retention_unmet"):
        row.bad(
            "программа уже удаляла видео раньше срока, чтобы освободить место",
            "Поставьте меньший срок хранения или диск больше.",
        )
    return row


def check_disk(folder: str, seen: Look | None) -> Row:
    """Speed of the recordings disk while the cameras record."""
    row = Row("13", "Скорость диска записей")
    say("Измеряю скорость диска записей...")
    speed = disk_speed(folder)
    if isinstance(speed, str):
        row.skip(speed)
        return row
    usages = seen.usages.values() if seen else []
    needed = sum(number(usage.get("bandwidth")) or 0 for usage in usages) / 3600
    least = max(MIN_DISK_MB, needed * DISK_RESERVE)
    row.judge(
        min(speed) >= least,
        f"запись {speed[0]:.0f} МБ/с, чтение {speed[1]:.0f} МБ/с, камерам нужно {needed:.1f} МБ/с, требуется не меньше {least:.0f} МБ/с",
        "Проверьте кабель SATA и состояние диска, а если скорость не выросла, замените диск.",
    )
    return row


def check_load(seen: Look) -> Row:
    """Processor and memory of the whole computer."""
    row = Row("13", "Процессор и память")
    if seen.cpu is None:
        row.skip("загрузка процессора не измерена")
    else:
        row.judge(
            seen.cpu <= MAX_CPU_PERCENT,
            f"процессор занят на {seen.cpu:.0f} %, ядер {os.cpu_count()}",
            "Уменьшите частоту и размер малых потоков или поставьте компьютер мощнее.",
        )
    total = (seen.memory or {}).get("MemTotal")
    free = (seen.memory or {}).get("MemAvailable")
    if not total or free is None:
        row.skip("память не измерена")
    else:
        row.judge(
            free / total * 100 >= MIN_FREE_MEMORY_PERCENT,
            f"памяти {total / 1024:.1f} ГБ, доступно {free / 1024:.1f} ГБ",
            "Добавьте память или закройте лишние программы на сервере.",
        )
    shared = (
        seen.samples[-1].get("service", {}).get("storage", {}).get("/dev/shm", {})
        if seen.samples
        else {}
    )
    have, need = number(shared.get("total")), number(shared.get("min_shm"))
    if have is not None and need is not None:
        row.judge(
            have >= need,
            f"память для кадров {have:.0f} МБ, нужно {need:.0f} МБ",
            "Запустите установку с накопителя ещё раз и назовите верное число камер.",
        )
    return row


def check_program(facts: dict[str, str], signed_in: bool) -> Row:
    """The program runs and lets the administrator in."""
    row = Row("2", "Программа работает")
    state = facts.get("CONTAINER", "")
    row.judge(
        state == "running healthy",
        f"версия {facts.get('VERSION') or '?'}"
        if state == "running healthy"
        else f"программа не работает ({state or 'не запущена'})",
        "Наберите sudo ptmk status и сделайте то, что там написано.",
    )
    if facts.get("ARCHIVE") != "yes":
        row.bad(
            "диск записей не подключён",
            "Выключите компьютер, проверьте кабели диска и включите снова.",
        )
    if not signed_in:
        row.skip("администратор не вошёл, камеры и записи не проверены")
    return row


def check_count(seen: Look, expected: int | None) -> Row:
    """As many cameras as in the contract."""
    row = Row("1", "Число камер")
    found = len(seen.cameras)
    if expected is None:
        row.found.append(f"включено {found}")
        row.skip("не названо, сколько камер должно быть")
    else:
        row.judge(
            found == expected,
            f"включено {found}, по договору {expected}",
            "Добавьте или включите недостающую камеру в настройках.",
        )
    return row


def check_clock(
    facts: dict[str, str], zone: str | None, phone: bool | None
) -> list[Row]:
    """Time zone, the clock of the board and the time on a phone."""
    row = Row("14", "Часовой пояс")
    host, inside = facts.get("ZONE"), facts.get("CONTAINER_ZONE")
    for value, wanted, place in (
        (host, ZONE, "компьютер"),
        (inside, "+0500", "программа"),
        (zone, ZONE, "журнал действий"),
    ):
        if not value:
            row.skip(f"{place}: часовой пояс не определился")
        else:
            row.judge(
                value == wanted,
                f"{place}: {value}",
                f"Наберите sudo timedatectl set-timezone {ZONE} и перезагрузите компьютер.",
            )
    board = Row("14", "Часы компьютера")
    offset = number(facts.get("RTC_OFFSET"))
    if offset is None:
        board.skip("часы на плате не читаются")
    else:
        board.judge(
            abs(offset) <= MAX_RTC_SECONDS,
            f"часы на плате отличаются от системных на {abs(offset):.0f} с",
            "Наберите sudo hwclock --systohc, а если часы снова сбились, замените батарейку на плате.",
        )
    if facts.get("NTP") == "no":
        board.found.append(
            "время по сети не сверяется, раз в месяц сравнивайте с телефоном"
        )
    human = Row("14", "Время сервера совпадает с телефоном", who="человек")
    if phone is None:
        human.skip("никто не сравнил")
    else:
        human.judge(
            phone,
            "совпадает до минуты" if phone else "время отличается",
            "Поставьте верное время командой sudo timedatectl set-time и повторите.",
        )
    return [row, board, human]


def check_ports(facts: dict[str, str], answers: dict[str, Any]) -> list[Row]:
    """Ports as the computer has them, and as a second computer sees them."""
    row = Row("акт", "Закрытые порты, на самом сервере")
    advice = "Уберите этот порт из настроек запуска: через 5000 и 8554 входят без пароля. Оставлять систему так нельзя."
    listening = {int(p) for p in facts.get("LISTEN", "").split() if p.isdigit()}
    inside = {
        int(p.partition("/")[0])
        for p in facts.get("PUBLISHED", "").split()
        if p.partition("/")[0].isdigit()
    }
    open_now = sorted((listening & set(CLOSED_PORTS)) | (inside - set(OPEN_PORTS)))
    if open_now:
        row.bad(f"открыты наружу: {', '.join(map(str, open_now))}", advice)
    elif 8971 not in inside or 8971 not in listening:
        # the port that has to be open proves that both lists are real
        row.skip("список открытых портов не получен, или программа не запущена")
    else:
        row.good("5000 и 8554 наружу не открыты")
    row.found.append("проверены порты TCP, порты UDP команда не проверяет")
    far = Row("акт", "Закрытые порты, с другого компьютера", who="человек")
    held = answers.get("ports")
    if not held:
        far.skip("никто не проверил, команда: sudo ptmk check ports")
        return [row, far]
    far.found.append(f"проверено {local(held['at'], '%d.%m.%Y %H:%M')}")
    if not held["value"].get("8971"):
        far.skip(
            "с того компьютера не открывался и 8971, значит, проверка ничего не доказала"
        )
    for port in CLOSED_PORTS:
        state = held["value"].get(str(port))
        if state is None:
            far.skip(f"о порте {port} не ответили")
        else:
            far.judge(not state, f"{port} {'ОТКРЫТ' if state else 'закрыт'}", advice)
    return [row, far]


def check_start(
    facts: dict[str, str], site: Site | None, cameras: dict[str, Any], now: float
) -> Row:
    """Recording after the last start began before anybody signed in."""
    row = Row("4", "Запуск без входа пользователя")
    for key, what in (
        ("UNIT_SYSTEM", "запуск системы"),
        ("UNIT_DOCKER", "запуск Docker"),
    ):
        state = facts.get(key)
        if not state:
            row.skip(f"{what}: не определился")
        elif state != "enabled":
            row.bad(
                f"{what} при включении компьютера выключен",
                "Запустите установку с накопителя ещё раз, она включит автозапуск.",
            )
    boot, login = number(facts.get("BOOT_TIME")), number(facts.get("FIRST_LOGIN"))
    recording = [n for n, c in cameras.items() if c.get("record", {}).get("enabled")]
    if boot is None or login is None:
        row.skip("не известно, когда после включения вошёл первый пользователь")
        return row
    if site is None or not recording:
        row.skip("записи не проверены")
        return row
    for name in recording:
        who = title_of(name, cameras[name])
        spans = coverage(site, name, boot - 60, min(boot + 7200, now))
        if spans is None:
            row.skip(f"{who}: программа не ответила о записях")
            continue
        began = [begin for begin, _ in spans if begin >= boot]
        if began and min(began) < login:
            row.good(f"{who}: запись пошла через {length(min(began) - boot)}")
        elif login - boot < START_SECONDS:
            row.skip(
                "кто-то вошёл раньше, чем пошла запись: перезагрузите, не входите 10 минут и повторите"
            )
            break
        else:
            row.bad(
                f"{who}: за {length(login - boot)} до первого входа запись не пошла",
                "Наберите sudo ptmk status сразу после перезагрузки и сделайте то, что там написано.",
            )
    return row


def check_backup(facts: dict[str, str]) -> Row:
    """Age and soundness of the last copy of the settings."""
    row = Row("акт", "Копия настроек")
    state, hours = facts.get("BACKUP"), number(facts.get("BACKUP_HOURS"))
    advice = (
        "Наберите sudo ptmk backup, а если копия не получилась, проверьте диск записей."
    )
    if state == "none":
        row.bad("копии нет", advice)
    elif state == "broken":
        row.bad("последняя копия не читается или изменена", advice)
    elif state == "damaged":
        row.bad("в последней копии повреждён журнал действий", "Позвоните в офис.")
    elif state != "ok" or hours is None:
        row.skip("о копии ничего не известно")
    else:
        row.judge(
            hours < MAX_BACKUP_HOURS,
            f"последняя проверенная копия сделана {hours:.0f} ч назад",
            advice,
        )
    second = facts.get("SECOND")
    if second == "none":
        row.found.append("второе место для копии не выбрано")
    elif second == "ok":
        row.good("копии на обоих местах целые и свежие")
    elif second == "bad":
        row.bad(
            "на одном из двух мест нет целой и свежей копии",
            "Наберите sudo ptmk copies и сделайте то, что там написано.",
        )
    else:
        row.skip("вторая копия не проверена")
    timer = facts.get("UNIT_BACKUP")
    if not timer:
        row.skip("ночная копия: включена ли, не определилось")
    elif timer != "enabled":
        row.bad(
            "ночная копия выключена",
            "Запустите установку с накопителя ещё раз, она включит ночную копию.",
        )
    return row


def check_databases(facts: dict[str, str], number_: str = "13") -> Row:
    """Integrity of both SQLite files, and a journal that does not grow."""
    row = Row(number_, "Базы данных целы")
    advice = "Ничего не удаляйте, сделайте sudo ptmk support-info и позвоните в офис."
    state = facts.get("DB")
    if state in (None, "", "none"):
        row.skip("база данных не проверена")
    else:
        row.judge(
            state == "ok",
            "база данных цела" if state == "ok" else "база данных повреждена",
            advice,
        )
    log = facts.get("LOG")
    if log in (None, "", "none"):
        row.skip("файл журнала действий не найден")
    else:
        row.judge(
            log != "damaged",
            "файл журнала действий повреждён"
            if log == "damaged"
            else "файл журнала действий цел",
            advice,
        )
    size = number(facts.get("WAL_MB"))
    if size is not None:
        row.judge(
            size <= MAX_WAL_MB,
            f"временный журнал базы {size:.0f} МБ",
            "Перезагрузите компьютер, а если через день журнал снова вырос, позвоните в офис.",
        )
    return row


def check_action_log(site: Site, wait: int) -> tuple[Row, str | None]:
    """The program's own full check of the action log; returns its time zone too."""
    row = Row("акт", "Журнал действий")
    status = site.get("/api/action_log/status?check=true")
    end = time.monotonic() + wait
    while isinstance(status, dict) and time.monotonic() < end:
        if not status.get("check", {}).get("running"):
            break
        time.sleep(2)
        status = site.get("/api/action_log/status")
    if not isinstance(status, dict):
        row.skip("программа не ответила о журнале")
        return row, None
    state, zone = status.get("state"), status.get("timezone")
    if status.get("check", {}).get("running"):
        row.skip("проверка журнала ещё идёт, повторите позже")
    advice = "Ничего не удаляйте и позвоните в офис."
    faults = {
        "unavailable": "журнал не открывается",
        "not_writing": "журнал не пишется",
        "tampered": "записи журнала изменены или повреждены",
        "losses": "в журнале отмечена потеря записей",
    }
    if state in faults:
        row.bad(faults[state], advice)
    elif state == "ok":
        row.good(
            f"цел, записей {(status.get('head') or {}).get('seq', 0)}, пишется без потерь"
        )
    else:
        row.skip("проверка журнала не закончилась")
    if status.get("lost_entries"):
        row.bad(f"потеряно записей: {status['lost_entries']}", advice)
    return row, zone


def check_secrets(facts: dict[str, str]) -> Row:
    """No camera password in the log of the program."""
    row = Row("1", "Пароли камер не попадают в журнал программы")
    found = number(facts.get("LEAKS"))
    if found is None:
        row.skip("журнал программы не прочитан")
    else:
        row.judge(
            found == 0,
            f"строк с открытым паролем: {found:.0f}",
            "Смените пароль этой камеры и сообщите в офис, журнал никому не отправляйте.",
        )
    return row


def check_week(rows: list[Row], hours: float) -> Row:
    """Seven days in a row follow from the rows that were measured over them."""
    row = Row("13", "Семь дней непрерывно")
    parts = [r for r in rows if r.number == "13"]
    if hours < WEEK_HOURS:
        row.skip(
            f"проверено {hours:g} ч, нужно {WEEK_HOURS}: через неделю наберите sudo ptmk check --hours {WEEK_HOURS}"
        )
    elif any(r.result == FAILED for r in parts):
        row.bad("часть строк с номером 13 не пройдена", "Исправьте их и повторите.")
    elif not parts or any(r.result == NOT_CHECKED for r in parts):
        row.skip("часть строк с номером 13 не проверена")
    else:
        row.good("запись, архив, место, нагрузка и базы проверены за всю неделю")
    return row


# ---------------------------------------------------------------------------
# before and after
# ---------------------------------------------------------------------------
BEFORE_TEXT = {
    "power": """Сейчас выдерните вилку сервера из розетки. Кнопкой не выключайте.
Эта программа каждую секунду отмечает время, поэтому не закрывайте её.
Через минуту вставьте вилку, подождите 15 минут и наберите: sudo ptmk check after power""",
    "disk": """Заполните диск записей посторонним файлом. Команда (записи она не трогает):
  sudo fallocate -l {fill} /mnt/ptmk-archive/{file}
Подождите два часа и, не удаляя файл, наберите: sudo ptmk check after disk""",
    "offline": """Оставьте сервер без Интернета на сутки: отключите роутер от Интернета, но не от сети.
За эти сутки посмотрите живую картинку и архив с другого компьютера.
Потом, не включая Интернет, наберите: sudo ptmk check after offline""",
    "zone": """Отключите Интернет и наберите по очереди:
  sudo timedatectl set-timezone UTC
  sudo timedatectl set-timezone Asia/Ashgabat
  sudo reboot
Через 15 минут наберите: sudo ptmk check after zone""",
}


def disk_space(folder: str) -> dict[str, float]:
    """Space of the recordings disk in MB, and what other files hold of it."""
    space = os.statvfs(folder)
    unit = space.f_frsize / 1048576
    try:
        # blocks and not length: a file full of holes fills nothing
        fill = os.stat(os.path.join(folder, FILL_FILE)).st_blocks * 512 / 1048576
    except OSError:
        fill = 0.0
    return {
        "total": space.f_blocks * unit,
        "free": space.f_bavail * unit,
        "fill": fill,
    }


def log_head(facts: dict[str, str]) -> int | None:
    """Number of the newest entry of the action log on the disk."""
    first = facts.get("LOG", "").partition(":")[0]
    return int(first) if first.isdigit() else None


def begin_test(
    kind: str, site: Site, facts: dict[str, str], state: str, archive: str
) -> int:
    """Keep the state before a test and tell the person what to do."""
    config = read_config(site)
    if config is None:
        say("Программа не ответила, испытание не начато.")
        return 1
    now = time.time()
    cameras: dict[str, Any] = {}
    for name, camera in Look(config, [], {}, None, None).cameras.items():
        spans = coverage(site, name, now - 600, now)
        recent = bool(spans) and max(end for _, end in spans or []) > now - 180
        cameras[name] = {
            "title": title_of(name, camera),
            "recording": recent,
            "oldest": oldest(site, name),
        }
        if not recent:
            say(
                f"  ВНИМАНИЕ: {cameras[name]['title']} сейчас не записывает, для неё испытание ничего не покажет."
            )
    if not any(camera["recording"] for camera in cameras.values()):
        say("Ни одна камера не записывает, испытание не начато.")
        return 1
    if facts.get("DB") != "ok" or facts.get("LOG", "damaged") in ("damaged", ""):
        say(
            "База или журнал не в порядке уже сейчас. Сначала наберите sudo ptmk check."
        )
        return 1
    if kind == "offline" and facts.get("INTERNET") != "no":
        say("Интернет ещё есть. Отключите его и наберите эту команду снова.")
        return 1
    board = number(facts.get("RTC_OFFSET"))
    if kind in ("power", "zone") and board and abs(board) > CLOCK_STEP_SECONDS:
        # after the start the computer has the time of the board
        say(
            f"Часы на плате отличаются от системных на {length(abs(board))}. Наберите sudo hwclock --systohc и начните снова."
        )
        return 1
    space = disk_space(archive)
    pending = {
        "kind": kind,
        "at": now,
        "boot": facts.get("BOOT_ID"),
        "clock": clock_offset(),
        "board": board,
        "internet": facts.get("INTERNET"),
        "log": log_head(facts),
        "space": space,
        "cameras": cameras,
    }
    path = os.path.join(state, f"before-{kind}.json")
    write_text(path, json.dumps(pending, ensure_ascii=False))
    say(f"Состояние до испытания «{TESTS[kind]}» сохранено.")
    say()
    # a little stays free: the cameras write while the person types, and then
    # fallocate would refuse. They fill the rest within minutes.
    fill = max(int(space["free"] - min(1024, space["free"] * 0.05)), 1)
    say(BEFORE_TEXT[kind].format(fill=f"{fill}M", file=FILL_FILE))
    if kind == "power":
        say()
        beat = os.path.join(state, "heartbeat")
        heartbeat(beat)
        # the power is still there: this test has never taken place
        for left in (path, beat):
            if os.path.exists(left):
                os.unlink(left)
        say(
            "За полчаса питание не отключили, испытание отменено. Начните снова: sudo ptmk check before power"
        )
        return 1
    return 0


def heartbeat(path: str, limit: float = 1800) -> None:
    """Write the time every second until the power is gone; returns if it stays."""
    end = time.monotonic() + limit
    with open(path, "wb", buffering=0) as file:
        while time.monotonic() < end:
            file.seek(0)
            file.write(f"{time.time():.1f} {clock_offset():.1f}\n".encode())
            os.fsync(file.fileno())
            print(
                f"\r  {local(time.time(), '%H:%M:%S')}  жду отключения ",
                end="",
                flush=True,
            )
            time.sleep(1)
    say()


def read_beat(path: str, at: float) -> tuple[float, float] | None:
    """The last second before the power cut and its clock_offset().

    None if it does not belong to this test.
    """
    try:
        with open(path, encoding="ascii") as file:
            beat, _, offset = file.readline().strip().partition(" ")
    except (OSError, UnicodeDecodeError):
        return None
    moment, held = number(beat), number(offset)
    if moment is None or held is None or moment < at:
        return None
    return moment, held


def doubts_of_test(
    facts: dict[str, str],
    pending: dict[str, Any],
    restarted: bool,
    beat: tuple[float, float] | None,
) -> list[str]:
    """Is the clock after the test the clock from before it?"""
    began = number(pending.get("clock"))
    if began is None:
        return ["не видно, переводили ли за это время часы"]
    if not restarted:
        shift = clock_offset() - began
        return [jump_text(shift)] if abs(shift) > CLOCK_STEP_SECONDS else []
    doubts = clock_doubts(facts, pending["at"])
    # the last lines of the journal are lost with the power, the beat is not
    if beat is not None and abs(beat[1] - began) > CLOCK_STEP_SECONDS:
        doubts.append(jump_text(beat[1] - began))
    boot = number(facts.get("BOOT_TIME"))
    if beat is not None and boot is not None and boot < beat[0]:
        doubts.append("часы после включения показывали время до отключения")
    board = number(pending.get("board"))
    if board is None:
        doubts.append("часы на плате не читались, время после включения не доказано")
    elif abs(board) > CLOCK_STEP_SECONDS:
        doubts.append(
            f"до перезапуска часы на плате отличались от системных на {length(abs(board))}"
        )
    return doubts


def finish_test(
    kind: str,
    site: Site | None,
    facts: dict[str, str],
    state: str,
    archive: str,
    human: bool | None,
) -> dict[str, Any] | None:
    """Compare with the state before; None if it is too early to judge."""
    pending = read_pending(state, kind)
    if pending is None:
        say(
            f"Запись о начале испытания повреждена. Начните снова: sudo ptmk check before {kind}"
        )
        return None
    now, at = time.time(), float(pending["at"])
    row = Row(TEST_NUMBERS[kind], TESTS[kind])
    boot = number(facts.get("BOOT_TIME"))
    restarted = bool(facts.get("BOOT_ID")) and facts["BOOT_ID"] != pending.get("boot")
    before = now - LAG_SECONDS
    cut: float | None = None
    beat: tuple[float, float] | None = None
    if kind in ("power", "zone"):
        if not restarted or boot is None:
            say("Компьютер после начала испытания не перезапускался.")
            return None
        if now - boot < START_SECONDS + LAG_SECONDS and site is not None:
            say("Подождите: после включения должно пройти 12 минут.")
            return None
    if kind == "power":
        beat = read_beat(os.path.join(state, "heartbeat"), at)
        cut = beat[0] if beat else None
        if facts.get("CLEAN_STOP") == "yes":
            row.skip("компьютер выключили кнопкой или командой, а не вилкой")
        elif facts.get("CLEAN_STOP") != "no":
            row.skip("не видно, выключили ли компьютер вилкой")
        if cut is None:
            row.skip("момент отключения не отмечен")
    if kind == "offline":
        lasted = now - at
        row.found.append(f"прошло {length(lasted)}")
        if lasted < DAY_SECONDS:
            row.skip("сутки ещё не прошли")
        if facts.get("INTERNET") != "no" or pending.get("internet") != "no":
            row.skip("в начале или в конце испытания Интернет был")
        if human is None:
            row.skip("никто не смотрел живую картинку и архив без Интернета")
        elif not human:
            row.bad(
                "со слов человека, живая картинка или архив не открывались",
                "Запишите, что именно не открылось, и сообщите в офис.",
            )
    if kind == "zone":
        changes = [number(v) for v in facts.get("ZONE_CHANGES", "").split()]
        if not any(change is not None and change > at for change in changes):
            row.skip("смена часового пояса в журнале компьютера не найдена")
        if facts.get("INTERNET") != "no":
            row.skip("Интернет был, часы могли взять время из сети")
        for part in check_clock(facts, None, human):
            row.found += part.found
            row.measured += part.measured
            row.problems += part.problems
            row.advice += [a for a in part.advice if a not in row.advice]
            row.skipped += [s for s in part.skipped if "журнал действий" not in s]

    for doubt in doubts_of_test(facts, pending, restarted, beat):
        row.skip(doubt)
    losses = {}
    for name, camera in pending["cameras"].items():
        if not camera["recording"]:
            row.skip(f"{camera['title']}: не записывала и до испытания")
            continue
        spans = coverage(site, name, at - 600, before) if site else None
        if spans is None:
            row.skip(f"{camera['title']}: программа не ответила о записях")
            continue
        losses[name] = judge_camera(row, kind, camera, spans, at, before, boot, cut)
        last = [span for span in spans if span[1] - span[0] >= 20 and span[0] < before]
        if site and last:
            # the last piece before the test and the newest one
            for begin, end in {last[0], last[-1]}:
                if not opens(site, name, end - 20, end):
                    row.bad(
                        f"{camera['title']}: запись за {local(end)} не открывается",
                        "Откройте это время в программе, а если не открывается и там, позвоните в офис.",
                    )
        if kind == "disk" and site:
            first = oldest(site, name)
            camera["moved"] = (
                first is not None
                and camera["oldest"] is not None
                and first > camera["oldest"] + GAP_SECONDS
            )
    if kind == "disk":
        judge_disk(row, pending, disk_space(archive))

    bases = check_databases(facts)
    row.problems += bases.problems
    row.found += bases.found
    row.measured += bases.measured
    row.advice += [a for a in bases.advice if a not in row.advice]
    row.skipped += bases.skipped
    head = log_head(facts)
    if head is not None and pending.get("log") is not None and head < pending["log"]:
        row.bad(
            f"в журнале действий было {pending['log']} записей, осталось {head}",
            "Ничего не удаляйте и позвоните в офис.",
        )
    return {
        "kind": kind,
        "began": at,
        "ended": now,
        "cut": cut,
        "missing_seconds": losses,
        "row": row.as_dict(),
    }


def judge_camera(
    row: Row,
    kind: str,
    camera: dict[str, Any],
    spans: list[tuple[float, float]],
    at: float,
    before: float,
    boot: float | None,
    cut: float | None,
) -> float:
    """Missing seconds of one camera, and whether that is allowed."""
    who = camera["title"]
    missing = holes(spans, at, before)
    total = sum(end - begin for begin, end in missing)
    if kind in ("disk", "offline"):
        row.judge(
            not missing,
            f"{who}: не хватает {length(total)}",
            "Посмотрите причину в уведомлениях программы и сообщите в офис.",
        )
        return total
    assert boot is not None
    later = [begin for begin, _ in spans if begin >= boot]
    if not later:
        row.bad(
            f"{who}: не хватает {length(total)}, после включения запись не пошла",
            "Наберите sudo ptmk status и сделайте то, что там написано.",
        )
        return total
    start = min(later) - boot
    row.judge(
        start <= START_SECONDS,
        f"{who}: не хватает всего {length(total)}, запись пошла через {length(start)} после включения",
        "Наберите sudo ptmk status сразу после включения и сообщите в офис, что он пишет.",
    )
    if cut is not None:
        ended = [end for begin, end in spans if begin < cut]
        lost = max(cut - max(ended), 0.0) if ended else cut - at
        row.judge(
            lost <= LOSS_SECONDS,
            f"{who}: до отключения потеряно {length(lost)}",
            "Проверьте кабель и питание диска записей, повторите и сообщите в офис.",
        )
    after_start = [hole for hole in missing if hole[0] >= min(later)]
    if after_start:
        row.bad(
            f"{who}: и после включения пропущено {length(sum(e - b for b, e in after_start))}",
            "Посмотрите причину в уведомлениях программы.",
        )
    return total


def judge_disk(row: Row, pending: dict[str, Any], space: dict[str, float]) -> None:
    """Was the disk full, and did the oldest video make room?"""
    was = pending["space"]
    added = space["fill"] - was["fill"]
    row.found.append(
        f"посторонний файл {added / 1024:.1f} ГБ, свободно {space['free'] / 1024:.1f} ГБ"
    )
    if added < was["free"] * 0.9:
        row.skip("диск не был заполнен посторонним файлом")
        return
    moved = [camera.get("moved") for camera in pending["cameras"].values()]
    row.judge(
        any(moved),
        "самое старое видео удалено, чтобы освободить место"
        if any(moved)
        else "самое старое видео не удалялось, хотя места нет",
        "Подождите ещё час, повторите, а если ничего не изменилось, позвоните в офис.",
    )


def test_rows(runs: list[Any], pending: set[str]) -> list[Row]:
    """The rows of the before and after tests for the page."""
    rows = []
    # a damaged note may have been a failure, so it is said where it belongs
    lost = [run for run in runs if not is_run(run)]
    kinds = [run.get("kind") if isinstance(run, dict) else None for run in lost]
    runs = [run for run in runs if is_run(run)]
    for kind, title in TESTS.items():
        row = Row(TEST_NUMBERS[kind], title)
        mine = [run for run in runs if run.get("kind") == kind]
        need = POWER_RUNS if kind == "power" else 1
        # a repaired system is judged by its last runs, the page lists them all
        for run in mine[-need:]:
            held = run["row"]
            when = local(run["began"], "%d.%m.%Y %H:%M")
            row.found += [f"{when}: {text}" for text in held["found"]]
            row.problems += [f"{when}: {text}" for text in held["problems"]]
            row.skipped += [f"{when}: {text}" for text in held["skipped"]]
            row.advice += [a for a in held["advice"] if a not in row.advice]
            row.measured += held["measured"]
        for run in mine[:-need]:
            row.found.append(
                f"раньше, {local(run['began'], '%d.%m.%Y %H:%M')}: {WORDS[run['row']['result']]}"
            )
        if len(mine) < need:
            text = f"проведено {len(mine)} из {need}" if mine else "не проводилось"
            row.skip(f"{text}, команда: sudo ptmk check before {kind}")
        if any(of == kind or of not in TESTS for of in kinds):
            row.skip("запись об одном из прошлых испытаний повреждена")
        if kind in pending:
            row.skip(f"начато и не закончено, команда: sudo ptmk check after {kind}")
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# what only a person can see
# ---------------------------------------------------------------------------
def ask_person(answers: dict[str, Any]) -> None:
    """Ask the open questions; Enter keeps the earlier answer."""
    say()
    say("Дальше то, что видит только человек. Отвечайте «да», только если проверили.")
    for key, _, text, _ in QUESTIONS:
        held = answers.get(key)
        earlier = ""
        if held:
            earlier = (
                f" [{local(held['at'], '%d.%m')}: {'да' if held['value'] else 'нет'}]"
            )
        answer = ask_yes(f"{text}{earlier}")
        if answer is not None:
            answers[key] = {"value": answer, "at": time.time()}


def person_rows(answers: dict[str, Any]) -> list[Row]:
    """Answers of the person, marked as such."""
    rows = []
    for key, where, text, advice in QUESTIONS:
        row = Row(where, text, who="человек")
        held = answers.get(key)
        if not held:
            row.skip("никто не ответил")
        else:
            row.judge(
                held["value"],
                f"ответ «{'да' if held['value'] else 'нет'}», {local(held['at'], '%d.%m.%Y %H:%M')}",
                advice,
            )
        rows.append(row)
    return rows


PORTS_CMD = r"""@echo off
rem Shows which ports of the video server answer. Start it on ANOTHER computer
rem in the same network. 8971 must be OPEN, 5000 and 8554 must be closed.
powershell -NoProfile -Command "foreach ($p in 8971,5000,8554) { $c = New-Object Net.Sockets.TcpClient; try { $o = $c.ConnectAsync('ADDRESS', $p).Wait(3000) } catch { $o = $false }; $c.Close(); if ($o) { \"$p OPEN\" } else { \"$p closed\" } }"
pause
"""


def ports_from_outside(address: str, answers: dict[str, Any], state: str) -> None:
    """Explain the check from a second computer and take its result."""
    path = os.path.join(state, "ptmk-ports.cmd")
    with open(path, "w", encoding="ascii", newline="\r\n") as file:
        file.write(PORTS_CMD.replace("ADDRESS", address))
    say(f"""
Порты проверяются с ДРУГОГО компьютера в той же сети: изнутри видно не всё.
  Windows: рядом с отчётом появится файл ptmk-ports.cmd. Перенесите его
           на накопителе и откройте двойным щелчком.
  Linux:   for p in 8971 5000 8554; do timeout 3 bash -c "</dev/tcp/{address}/$p" 2>/dev/null && echo "$p OPEN" || echo "$p closed"; done
Должно быть: 8971 OPEN, 5000 closed, 8554 closed.
""")
    value: dict[str, bool] = {}
    for port in (8971, *CLOSED_PORTS):
        while True:
            answer = ask(
                f"Порт {port} на том компьютере: open или closed (Enter: не проверяли)"
            ).lower()
            if answer in ("open", "o", "открыт", "closed", "c", "закрыт", ""):
                break
            say("  Введите open или closed.")
        if answer:
            value[str(port)] = answer in ("open", "o", "открыт")
    if value:
        answers["ports"] = {"value": value, "at": time.time()}


# ---------------------------------------------------------------------------
# the page
# ---------------------------------------------------------------------------
STYLE = """
body{font:14px/1.45 sans-serif;color:#111;max-width:60rem;margin:1.5rem auto;padding:0 1rem}
h1{font-size:1.4rem}h2{font-size:1.1rem;margin-top:1.6rem}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #999;padding:.35rem .5rem;text-align:left;vertical-align:top}
tr{break-inside:avoid}.failed td:nth-child(3){font-weight:bold;color:#a00}.passed td:nth-child(3){color:#060}
p.do{margin:.3rem 0 0;font-weight:bold}.blank{line-height:2.2}
"""


def page(
    rows: list[dict[str, Any]], made: float, version: str, hours: float | None
) -> str:
    """The Russian page; prints on paper and needs nothing but a browser."""
    count = {result: sum(row["result"] == result for row in rows) for result in WORDS}
    if count[FAILED]:
        verdict = "Сдавать систему нельзя: есть непройденные проверки."
    elif count[NOT_CHECKED]:
        verdict = "Не всё проверено. Непроверенное обещать клиенту нельзя."
    else:
        verdict = "Все проверки пройдены."
    lines = []
    order = {FAILED: 0, NOT_CHECKED: 1, PASSED: 2}
    for row in sorted(rows, key=lambda r: order[r["result"]]):
        texts = [f"Плохо: {text}" for text in row["problems"]]
        texts += [f"Не проверено: {text}" for text in row["skipped"]]
        texts += row["found"]
        cell = "<br>".join(html.escape(text) for text in texts)
        if row["problems"]:
            cell += "".join(
                f'<p class="do">Что делать: {html.escape(text)}</p>'
                for text in row["advice"]
            )
        lines.append(
            f'<tr class="{row["result"]}"><td>{html.escape(row["number"])}</td>'
            f"<td>{html.escape(row['title'])}</td><td>{WORDS[row['result']]}</td>"
            f"<td>{cell}</td><td>{html.escape(row['who'])}</td></tr>"
        )
    window = f" Запись проверена за последние {hours:g} ч." if hours else ""
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Проверка системы {local(made, "%d.%m.%Y")}</title>
<style>{STYLE}</style></head><body>
<h1>Palantirmk: проверка системы видеонаблюдения</h1>
<p>Приложение к акту приёмки. Составлено {local(made, "%d.%m.%Y %H:%M")} по времени Ашхабада, версия {html.escape(version or "неизвестна")}.{window}</p>
<p class="blank">Объект: ______________________________</p>
<h2>Итог</h2>
<p><strong>{verdict}</strong></p>
<p>Пройдено: {count[PASSED]}. Не пройдено: {count[FAILED]}. Не проверено: {count[NOT_CHECKED]}.</p>
<h2>Проверки</h2>
<table><tr><th>№</th><th>Что</th><th>Результат</th><th>Что обнаружено</th><th>Кто проверил</th></tr>
{chr(10).join(lines)}
</table>
<p>№ означает номер испытания в плане, «акт» означает пункт акта приёмки. «Человек» значит, что программа это не измеряла, а записала ответ установщика.</p>
<p class="blank">Установщик: ____________________ Клиент: ____________________</p>
</body></html>
"""


def write_page(state: str, facts: dict[str, str]) -> int:
    """Put the kept results together; returns the number of failures."""
    last = read_last(state)
    runs, answers = read_runs(state), read_answers(state)
    pending = {
        kind
        for kind in TESTS
        if os.path.exists(os.path.join(state, f"before-{kind}.json"))
    }
    if last:
        rows = list(last["rows"])
    else:
        empty = Row("1", "Камеры, запись и компьютер")
        empty.skip(
            "не проверялись, команда: sudo ptmk check"
            if last is not None
            else "сохранённые результаты повреждены, повторите: sudo ptmk check"
        )
        rows, last = [empty.as_dict()], {}
    rows += [row.as_dict() for row in check_ports(facts, answers)]
    rows += [row.as_dict() for row in test_rows(runs, pending)]
    rows += [row.as_dict() for row in person_rows(answers)]
    now = time.time()
    if last and now - last["at"] > 3600:
        for row in rows[: len(last["rows"])]:
            row["found"] = [
                f"измерено {local(last['at'], '%d.%m.%Y %H:%M')}",
                *row["found"],
            ]
    text = page(rows, now, facts.get("VERSION", ""), last.get("hours"))
    write_text(os.path.join(state, "report.html"), text)
    say()
    for row in rows:
        if row["result"] == FAILED:
            say(f"НЕ ПРОЙДЕНО  {row['title']}: {row['problems'][0]}")
            say(f"             {row['advice'][0]}")
    count = [sum(row["result"] == result for row in rows) for result in WORDS]
    say(f"Пройдено: {count[0]}. Не пройдено: {count[1]}. Не проверено: {count[2]}.")
    return count[1]


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def camera_rows(
    site: Site,
    name: str,
    camera: dict[str, Any],
    seen: Look,
    now: float,
    hours: float,
    facts: dict[str, str],
) -> list[Row]:
    """All rows of one camera; a strange answer about it stops nothing else."""
    title = title_of(name, camera)
    spans: list[tuple[float, float]] = []

    def recording() -> Row:
        row, found = check_recording(site, name, camera, seen, now, hours, facts)
        spans.extend(found)
        return row

    return [
        measured("1", f"{title}: потоки", partial(check_streams, site, name, camera)),
        measured("1", f"{title}: кадры", partial(check_frames, name, camera, seen)),
        measured("13", f"{title}: запись без пропусков за {hours:g} ч", recording),
        measured(
            "13",
            f"{title}: архив открывается",
            partial(check_archive, site, name, camera, spans),
        ),
    ]


def full_check(
    site: Site,
    facts: dict[str, str],
    args: argparse.Namespace,
    answers: dict[str, Any],
) -> bool:
    """Everything that can be measured without a test of its own.

    False if the program did not let the tool look at the cameras.
    """
    signed_in = sign_in(site)
    hours, expected, phone = args.hours, None, None
    if hours is None:
        hours = number(ask("За сколько последних часов проверить запись? [24]")) or 24.0
    hours = min(max(hours, 1.0), 24.0 * 31)
    count = ask("Сколько камер должно быть по договору? (Enter: не знаю)")
    if count.isdigit():
        expected = int(count)
    phone = ask_yes(
        f"На сервере {local(time.time(), '%d.%m.%Y %H:%M')}. На телефоне столько же?"
    )
    rows = [check_program(facts, signed_in)]
    seen = look(site, args.seconds) if signed_in else None
    zone = None
    if seen is None:
        for title in ("Камеры и потоки", "Запись и архив", "Место и срок архива"):
            row = Row("1" if title.startswith("К") else "13", title)
            row.skip(
                "программа не отдала настройки камер"
                if signed_in
                else "без входа администратора не измеряется"
            )
            rows.append(row)
    else:
        now = time.time()
        if seen.config.get("safe_mode"):
            # the settings are broken: no cameras, and nothing is cleaned up
            rows[0].bad(
                "программа запущена в безопасном режиме, в настройках ошибка",
                "Исправьте ошибку в настройках, её место названо в редакторе настроек.",
            )
        rows.append(check_count(seen, expected))
        for name, camera in seen.cameras.items():
            say(f"Проверяю: {title_of(name, camera)}")
            rows += camera_rows(site, name, camera, seen, now, hours, facts)
        rows += [
            measured("13", "Место и срок архива", partial(check_space, site, seen)),
            measured("13", "Процессор и память", partial(check_load, seen)),
        ]
        try:
            row, zone = check_action_log(site, args.log_wait)
        except ODD:
            row = Row("акт", "Журнал действий")
            row.skip("программа ответила не так, как ожидалось")
        rows.append(row)
    rows.append(
        measured(
            "13", "Скорость диска записей", partial(check_disk, args.archive, seen)
        )
    )
    rows.append(check_databases(facts))
    rows += check_clock(facts, zone, phone)
    rows.append(
        measured(
            "4",
            "Запуск без входа пользователя",
            partial(
                check_start,
                facts,
                site if seen else None,
                seen.cameras if seen else {},
                time.time(),
            ),
        )
    )
    rows += [check_backup(facts), check_secrets(facts)]
    if os.path.exists(os.path.join(args.archive, FILL_FILE)):
        row = Row("5", "Посторонний файл на диске записей")
        row.bad(
            "файл для испытания полного диска ещё на месте",
            f"Наберите sudo rm /mnt/ptmk-archive/{FILL_FILE}",
        )
        rows.append(row)
    rows.append(check_week(rows, hours))
    write_text(
        os.path.join(args.state, "last.json"),
        json.dumps(
            {"at": time.time(), "hours": hours, "rows": [r.as_dict() for r in rows]},
            ensure_ascii=False,
        ),
    )
    if args.address:
        ports_from_outside(args.address, answers, args.state)
    ask_person(answers)
    return seen is not None


def after(
    kind: str, site: Site, facts: dict[str, str], args: argparse.Namespace
) -> bool:
    """The second half of a test; False if it is not over yet."""
    held = os.path.join(args.state, f"before-{kind}.json")
    if not os.path.exists(held):
        say(f"Сначала нужно: sudo ptmk check before {kind}")
        return False
    human = None
    if kind == "offline":
        human = ask_yes("Живая картинка и архив открывались без Интернета?")
    if kind == "zone":
        human = ask_yes(
            f"На сервере {local(time.time(), '%d.%m.%Y %H:%M')}. На телефоне столько же?"
        )
    if not sign_in(site):
        say("Без входа администратора испытание не закончить.")
        return False
    run = finish_test(kind, site, facts, args.state, args.archive, human)
    if run is None:
        return False
    path = os.path.join(args.state, "tests.json")
    write_text(path, json.dumps([*read_runs(args.state), run], ensure_ascii=False))
    os.unlink(held)
    if kind == "power" and os.path.exists(
        beat := os.path.join(args.state, "heartbeat")
    ):
        os.unlink(beat)
    say()
    say(f"{TESTS[kind]}: {WORDS[run['row']['result']]}")
    for text in run["row"]["problems"] + run["row"]["skipped"] + run["row"]["found"]:
        say(f"  {text}")
    if kind == "disk":
        say(f"Теперь удалите файл: sudo rm /mnt/ptmk-archive/{FILL_FILE}")
    return True


def main(argv: list[str] | None = None) -> int:
    """Run one command.

    0 means nothing has failed, 1 something has or the command was refused, 2 a
    wrong command, 3 that the cameras could not be checked at all.
    """
    parser = argparse.ArgumentParser(prog="ptmk check")
    parser.add_argument(
        "command",
        nargs="?",
        default="check",
        choices=("check", "before", "after", "ports", "report"),
    )
    parser.add_argument("kind", nargs="?", choices=tuple(TESTS))
    parser.add_argument("--hours", type=float)
    parser.add_argument("--state", required=True)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--address", default="")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--log-wait", type=int, default=300)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8971)
    parser.add_argument("--no-tls", action="store_true")
    args = parser.parse_args(argv)
    os.umask(0o077)
    facts = read_facts(os.path.join(args.state, "facts.env"))
    site = Site(args.host, args.port, not args.no_tls)
    answers_path = os.path.join(args.state, "answers.json")
    answers = read_answers(args.state)
    try:
        if args.command in ("before", "after") and not args.kind:
            say("Назовите испытание: power, disk, offline или zone.")
            return 2
        if args.command == "before":
            if not sign_in(site):
                say("Без входа администратора испытание не начать.")
                return 1
            return begin_test(args.kind, site, facts, args.state, args.archive)
        if args.command == "after" and not after(args.kind, site, facts, args):
            return 1
        looked = True
        if args.command == "check":
            looked = full_check(site, facts, args, answers)
        if args.command == "ports":
            ports_from_outside(args.address, answers, args.state)
        write_text(answers_path, json.dumps(answers, ensure_ascii=False))
        if write_page(args.state, facts):
            return 1
        return 0 if looked else 3
    except KeyboardInterrupt:
        say()
        say("Остановлено.")
        return 130
    finally:
        if site.cookie:
            site.call("GET", "/api/logout", timeout=10)


if __name__ == "__main__":
    socket.setdefaulttimeout(60)
    sys.exit(main())
