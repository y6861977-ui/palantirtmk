"""Every fault made on purpose has to be noticed, and nothing unmeasured passes.

Run on Linux: python3 -m unittest discover -s installer/tests/check
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.environ.get("SITE_CHECK") or f"{HERE}/../../offline"]

import fake_site  # noqa: E402
import site_check as sc  # noqa: E402

SIGN_IN = [fake_site.USER, fake_site.PASSWORD]
# hours, cameras, phone
ANSWERS = ["24", "2", "да"]
PORTS = ["open", "closed", "closed"]
PERSON = ["да"] * len(sc.QUESTIONS)


class Base(unittest.TestCase):
    """A healthy server and computer."""

    def setUp(self) -> None:
        # the clock stands still, or a slow computer would change the results
        clock = mock.patch("time.time", return_value=float(int(time.time())))
        clock.start()
        self.addCleanup(clock.stop)
        self.server, self.world = fake_site.serve()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state, self.archive = f"{folder.name}/state", f"{folder.name}/archive"
        os.mkdir(self.state)
        os.mkdir(self.archive)
        now = int(time.time())
        self.facts = {
            "VERSION": "1.2.3",
            "CONTAINER": "running healthy",
            "ARCHIVE": "yes",
            "BOOT_ID": "first",
            "BOOT_TIME": str(now - 90000),
            "FIRST_LOGIN": str(now - 80000),
            "ZONE": "Asia/Ashgabat",
            "CONTAINER_ZONE": "+0500",
            "RTC_OFFSET": "-1",
            "NTP": "no",
            "CLOCK_SINCE": str(now - 40 * 86400),
            "CLOCK_LAST": "1000.0",
            "CLOCK_STEPS": "",
            "PUBLISHED": "8555/tcp 8555/udp 8971/tcp ",
            "LISTEN": "22 8555 8971 ",
            "LEAKS": "0",
            "UNIT_SYSTEM": "enabled",
            "UNIT_DOCKER": "enabled",
            "UNIT_BACKUP": "enabled",
            "BACKUP": "ok",
            "BACKUP_HOURS": "5",
            "SECOND": "none",
            "DB": "ok",
            "LOG": "120:abc:1",
            "WAL_MB": "4",
            "INTERNET": "no",
        }
        # one recording since the start of the computer
        for name, spans in self.world.spans.items():
            self.world.spans[name] = [
                (spans[0][0], now - 90100.0),
                (now - 89950.0, spans[0][1]),
            ]
        self.offset = 1000.0
        offset = mock.patch.object(sc, "clock_offset", lambda: self.offset)
        offset.start()
        self.addCleanup(offset.stop)
        self.cpu = iter([(0, 0), (20, 100)] * 50)
        self.memory = {"MemTotal": 16000.0, "MemAvailable": 9000.0}
        self.speed: tuple[float, float] | str = (150.0, 180.0)

    def run_tool(
        self, *command: str, answers: list[str] | None = None
    ) -> tuple[int, str]:
        """Run a command with typed answers; returns the code and the screen."""
        facts = "".join(f"{key}={value}\n" for key, value in self.facts.items())
        sc.write_text(f"{self.state}/facts.env", facts)
        typed = io.StringIO("".join(f"{line}\n" for line in answers or []))
        screen = io.StringIO()
        with (
            mock.patch("sys.stdin", typed),
            mock.patch.object(sc, "cpu_times", lambda: next(self.cpu)),
            mock.patch.object(sc, "memory", lambda: self.memory),
            mock.patch.object(sc, "disk_speed", lambda _: self.speed),
            redirect_stdout(screen),
        ):
            code = sc.main(
                [
                    *command,
                    "--state",
                    self.state,
                    "--archive",
                    self.archive,
                    "--port",
                    str(self.server.server_address[1]),
                    "--no-tls",
                    "--seconds",
                    "0",
                    "--log-wait",
                    "0",
                    "--address",
                    "192.168.1.50",
                ]
            )
        return code, screen.getvalue()

    def check(self, *faults: str, answers: list[str] | None = None) -> dict[str, dict]:
        """A full check; returns the rows by title."""
        self.world.faults.update(faults)
        if answers is None:
            answers = SIGN_IN + ANSWERS + PORTS + PERSON
        self.code, self.screen = self.run_tool("check", answers=answers)
        with open(f"{self.state}/last.json", encoding="utf-8") as file:
            rows = json.load(file)["rows"]
        self.rows = {row["title"]: row for row in rows}
        return self.rows

    def page(self) -> str:
        with open(f"{self.state}/report.html", encoding="utf-8") as file:
            return file.read()

    def results(self, result: str) -> list[str]:
        return [title for title, row in self.rows.items() if row["result"] == result]


class TestCheck(Base):
    """The measurements of one moment."""

    def test_good_system(self) -> None:
        rows = self.check()
        self.assertEqual(self.results("failed"), [], self.screen)
        # a day is not a week, and that is said
        self.assertEqual(self.results("not_checked"), ["Семь дней непрерывно"])
        self.assertEqual(self.code, 0)
        self.assertIn("архива хватит на", rows["Место и срок архива"]["found"][1])
        self.assertIn("не проводилось", self.page())
        self.assertIn("Камера «Касса &lt;1&gt;»", self.page())
        self.assertIn("<h1>Palantirmk: ", self.page())
        self.assertIn("порты UDP команда не проверяет", self.page())

    def test_week(self) -> None:
        now = time.time()
        self.facts["BOOT_TIME"] = str(int(now - 9 * 86400))
        self.facts["FIRST_LOGIN"] = str(int(now - 8 * 86400))
        for name in self.world.spans:
            self.world.spans[name] = [(now - 9 * 86400 + 90, now + 999)]
        rows = self.check(answers=SIGN_IN + ["168"] + ANSWERS[1:] + PORTS + PERSON)
        self.assertEqual(rows["Семь дней непрерывно"]["result"], "passed", self.screen)
        self.assertEqual(self.results("not_checked"), [])

    def test_faults_of_a_camera(self) -> None:
        for fault, title, word in (
            ("dead-stream", "потоки", "не отвечает"),
            ("one-stream", "потоки", "один и тот же поток"),
            ("wrong-size", "потоки", "1280x720, камера отдаёт 640x360"),
            ("slow-stream", "потоки", "камера отдаёт 2"),
            ("few-frames", "кадры", "2.0 кадра/с из 5"),
            ("skipped", "кадры", "пропущено 30.0 %"),
            ("dropped", "кадры", "отброшено 30.0 %"),
            ("record-off", "запись без пропусков за 24 ч", "выключена"),
            ("record-error", "запись без пропусков за 24 ч", "не идёт"),
            ("archive-broken", "архив открывается", "не открылась"),
        ):
            with self.subTest(fault):
                self.world.faults.clear()
                rows = self.check(fault)
                row = rows[f"Камера «sklad»: {title}"]
                self.assertEqual(row["result"], "failed")
                self.assertIn(word, " ".join(row["problems"]))
                self.assertTrue(row["advice"])
                self.assertEqual(self.code, 1)
                # the other camera is not blamed
                blamed = [t for t in self.results("failed") if "Касса" in t]
                self.assertEqual(blamed, [])

    def test_faults_of_the_system(self) -> None:
        for fault, title, word in (
            ("safe-mode", "Программа работает", "безопасном режиме"),
            ("camera-off", "Число камер", "включено 1, по договору 2"),
            ("small-disk", "Место и срок архива", "в настройках 14 дн."),
            ("retention", "Место и срок архива", "раньше срока"),
            ("small-shm", "Процессор и память", "память для кадров 64 МБ"),
            ("log-unavailable", "Журнал действий", "не открывается"),
            ("log-not_writing", "Журнал действий", "не пишется"),
            ("log-tampered", "Журнал действий", "изменены"),
            ("log-losses", "Журнал действий", "потеря"),
            ("log-zone", "Часовой пояс", "UTC"),
        ):
            with self.subTest(fault):
                self.world.faults.clear()
                row = self.check(fault)[title]
                self.assertEqual(row["result"], "failed")
                self.assertIn(word, " ".join(row["problems"]))

    def test_faults_of_the_computer(self) -> None:
        good = dict(self.facts)
        for key, value, title in (
            ("CONTAINER", "running unhealthy", "Программа работает"),
            ("ARCHIVE", "no", "Программа работает"),
            ("ZONE", "Europe/Moscow", "Часовой пояс"),
            ("CONTAINER_ZONE", "+0000", "Часовой пояс"),
            ("RTC_OFFSET", "-18000", "Часы компьютера"),
            ("UNIT_SYSTEM", "disabled", "Запуск без входа пользователя"),
            ("UNIT_DOCKER", "disabled", "Запуск без входа пользователя"),
            ("UNIT_BACKUP", "disabled", "Копия настроек"),
            ("BACKUP", "none", "Копия настроек"),
            ("BACKUP", "broken", "Копия настроек"),
            ("BACKUP", "damaged", "Копия настроек"),
            ("SECOND", "bad", "Копия настроек"),
            ("BACKUP_HOURS", "70", "Копия настроек"),
            ("DB", "damaged", "Базы данных целы"),
            ("LOG", "damaged", "Базы данных целы"),
            ("WAL_MB", "900", "Базы данных целы"),
            ("LEAKS", "3", "Пароли камер не попадают в журнал программы"),
        ):
            with self.subTest(f"{key}={value}"):
                self.facts = {**good, key: value}
                self.assertEqual(self.check()[title]["result"], "failed")

    def test_unknown_facts_never_pass(self) -> None:
        for key in list(self.facts):
            self.facts[key] = ""
        rows = self.check()
        for title in (
            "Часовой пояс",
            "Часы компьютера",
            "Запуск без входа пользователя",
            "Копия настроек",
            "Базы данных целы",
            "Пароли камер не попадают в журнал программы",
            "Камера «sklad»: запись без пропусков за 24 ч",
        ):
            self.assertEqual(rows[title]["result"], "not_checked", title)
        self.assertEqual(rows["Программа работает"]["result"], "failed")

    def test_open_ports(self) -> None:
        good = dict(self.facts)
        for change in (
            {"LISTEN": "22 5000 8971"},
            {"LISTEN": "8554 8971"},
            {"PUBLISHED": "8971/tcp 5000/tcp"},
            # also under another number on the outside
            {"PUBLISHED": "8971/tcp 1984/tcp", "LISTEN": "8971 11984"},
            {"PUBLISHED": "", "LISTEN": "5000"},
        ):
            with self.subTest(change):
                self.facts = {**good, **change}
                self.check()
                self.assertIn(
                    "НЕ ПРОЙДЕНО  Закрытые порты, на самом сервере", self.screen
                )

    def test_unknown_ports_do_not_pass(self) -> None:
        for change in ({"LISTEN": ""}, {"PUBLISHED": ""}, {"PUBLISHED": "8555/tcp"}):
            row = sc.check_ports({**self.facts, **change}, {})[0]
            self.assertEqual(row.result, "not_checked", change)

    def test_ports_from_a_second_computer(self) -> None:
        for typed, result in (
            (["open", "open", "closed"], "failed"),
            (["open", "closed", "closed"], "passed"),
            # 8971 is closed as well: wrong address or no cable
            (["closed", "closed", "closed"], "not_checked"),
            (["open", "closed", ""], "not_checked"),
        ):
            with self.subTest(typed):
                self.run_tool("ports", answers=typed)
                answers = sc.read_json(f"{self.state}/answers.json", {})
                self.assertEqual(sc.check_ports(self.facts, answers)[1].result, result)
        with open(f"{self.state}/ptmk-ports.cmd", encoding="ascii") as file:
            self.assertIn("192.168.1.50", file.read())

    def test_load_and_disk(self) -> None:
        self.cpu = iter([(0, 0), (97, 100)])
        self.memory = {"MemTotal": 16000.0, "MemAvailable": 300.0}
        self.speed = (12.0, 90.0)
        rows = self.check()
        self.assertEqual(len(rows["Процессор и память"]["problems"]), 2)
        self.assertEqual(rows["Скорость диска записей"]["result"], "failed")
        self.cpu = iter([(0, 0), (1, 100)])
        self.speed = "мало места"
        self.assertEqual(
            self.check()["Скорость диска записей"]["result"], "not_checked"
        )

    def test_gap_is_measured(self) -> None:
        now = time.time()
        begin, end = self.world.spans["sklad"][-1]
        self.world.spans["sklad"][-1:] = [(begin, now - 7200), (now - 7110, end)]
        row = self.check()["Камера «sklad»: запись без пропусков за 24 ч"]
        self.assertEqual(row["result"], "failed")
        self.assertIn("пропусков 1", row["problems"][0])
        self.assertIn(", 90 с", row["problems"][0])

    def test_clock_that_was_set_hides_a_gap(self) -> None:
        title = "Камера «sklad»: запись без пропусков за 24 ч"
        now = int(time.time())
        good = dict(self.facts)
        for change, offset, result in (
            # longer ago than the hours that are checked
            ({"CLOCK_STEPS": f"{now - 90000}:-300 "}, 1000, "passed"),
            ({"CLOCK_STEPS": f"{now - 7200}:-300 "}, 1000, "not_checked"),
            # set back from a day that is over, or forward from a wrong one
            ({"CLOCK_STEPS": f"{now - 90000}:80000 "}, 1000, "not_checked"),
            ({"CLOCK_STEPS": "nonsense"}, 1000, "not_checked"),
            # after the last line of the journal
            ({}, 700, "not_checked"),
            ({}, 1001, "passed"),
            # the journal is shorter than the recording
            ({"CLOCK_SINCE": str(now - 3600)}, 1000, "not_checked"),
            ({"CLOCK_SINCE": ""}, 1000, "not_checked"),
        ):
            with self.subTest(change=change, offset=offset):
                self.facts, self.offset = {**good, **change}, offset
                self.assertEqual(self.check()[title]["result"], result)

    def test_recording_that_has_stopped(self) -> None:
        begin, _ = self.world.spans["sklad"][-1]
        self.world.spans["sklad"][-1] = (begin, time.time() - 1000)
        row = self.check()["Камера «sklad»: запись без пропусков за 24 ч"]
        self.assertEqual(row["result"], "failed")

    def test_short_archive_is_not_a_full_day(self) -> None:
        now = time.time()
        self.world.spans["sklad"] = [(now - 7200, now + 999)]
        rows = self.check()
        row = rows["Камера «sklad»: запись без пропусков за 24 ч"]
        self.assertEqual(row["result"], "not_checked")
        self.assertEqual(rows["Место и срок архива"]["result"], "not_checked")

    def test_what_cannot_be_measured(self) -> None:
        for fault, title in (
            ("motion-only", "Камера «sklad»: запись без пропусков за 24 ч"),
            ("no-coverage", "Камера «sklad»: запись без пропусков за 24 ч"),
            ("no-coverage", "Камера «sklad»: архив открывается"),
            ("no-coverage", "Запуск без входа пользователя"),
            ("no-fps", "Камера «sklad»: потоки"),
            ("log-busy", "Журнал действий"),
            ("log-check_error", "Журнал действий"),
        ):
            with self.subTest(fault):
                self.world.faults.clear()
                self.assertEqual(self.check(fault)[title]["result"], "not_checked")

    def test_answers_of_another_form(self) -> None:
        """Nothing stops, and the camera with the good answers is still checked."""
        streams = "Камера «sklad»: потоки"
        gaps = "Камера «sklad»: запись без пропусков за 24 ч"
        good = "Камера «Касса <1>»: запись без пропусков за 24 ч"
        now = time.time()
        stats, whole = self.world.stats(), {"start_time": now - 90000, "end_time": now}
        for part, body, title in (
            ("sklad/recordings/coverage", {"spans": [{"start_time": now}]}, gaps),
            ("sklad/recordings/coverage", {"spans": [whole, None]}, gaps),
            ("sklad/recordings/coverage", {"spans": [{**whole, "end_time": []}]}, gaps),
            ("sklad/recordings/coverage", ["spans"], gaps),
            ("sklad/recordings/summary", [], gaps),
            ("sklad/recordings/summary", [{"hours": []}], gaps),
            ("sklad/recordings/summary", [{"day": "2027-01-02"}], gaps),
            ("sklad/recordings/summary", [None], gaps),
            ("paths=camera:sklad", [None, None], streams),
            ("paths=camera:sklad", [{"return_code": 0, "stdout": "x"}] * 2, streams),
            ("/api/stats", {}, "Место и срок архива"),
            ("/api/stats", {"service": None, "cameras": {}}, "Место и срок архива"),
            (
                "/api/stats",
                {**stats, "service": {"storage": {"/dev/shm": 5}}},
                "Процессор и память",
            ),
            ("/api/stats", {**stats, "cameras": []}, gaps),
            ("/api/recordings/storage", {"sklad": 5}, "Место и срок архива"),
            ("/api/recordings/storage", {"sklad": 5}, "Скорость диска записей"),
            ("/api/action_log/status", {"check": None}, "Журнал действий"),
            ("/api/config", {"cameras": None}, "Камеры и потоки"),
            ("/api/config", {"cameras": {"sklad": None}}, "Запись и архив"),
        ):
            with self.subTest(part=part, body=body):
                self.world.odd = {part: body}
                rows = self.check()
                self.assertEqual(rows[title]["result"], "not_checked", rows[title])
                self.assertIn("Итог", self.page())
                if "sklad" in part:
                    self.assertEqual(rows[good]["result"], "passed")
                self.assertEqual(self.results("failed"), [])

    def test_damaged_notes(self) -> None:
        self.check()
        last = sc.read_json(f"{self.state}/last.json", {})
        row = dict(last["rows"][0])
        run = {"kind": "disk", "began": time.time(), "row": row}
        for name, content, word in (
            ("last", {"at": 5, "hours": 24}, "сохранённые результаты повреждены"),
            ("last", {**last, "rows": [{}]}, "сохранённые результаты повреждены"),
            ("last", {**last, "at": "x"}, "сохранённые результаты повреждены"),
            (
                "last",
                {**last, "rows": [{**row, "result": "failed"}]},
                "сохранённые результаты повреждены",
            ),
            ("last", [], "сохранённые результаты повреждены"),
            ("tests", {"kind": "disk"}, "прошлых испытаний повреждена"),
            ("tests", [run, {**run, "row": {}}], "прошлых испытаний повреждена"),
            ("tests", [run, 5], "прошлых испытаний повреждена"),
            ("answers", [], "никто не ответил"),
            ("answers", {"live": 5, "ports": {"at": 5}}, "никто не ответил"),
            ("answers", {"live": {"at": None, "value": True}}, "никто не ответил"),
        ):
            with self.subTest(name=name, content=content):
                path = f"{self.state}/{name}.json"
                held = sc.read_json(path, [])
                sc.write_text(path, json.dumps(content))
                self.run_tool("report")
                self.assertIn(word, self.page())
                self.assertNotIn("Все проверки пройдены", self.page())
                sc.write_text(path, json.dumps(held))

    def test_start_without_sign_in(self) -> None:
        title = "Запуск без входа пользователя"
        boot = int(self.facts["BOOT_TIME"])
        # somebody was faster than the program
        self.facts["FIRST_LOGIN"] = str(boot + 20)
        self.assertEqual(self.check()[title]["result"], "not_checked")
        # an hour without recording, until somebody came
        for name, spans in self.world.spans.items():
            self.world.spans[name] = [spans[0], (boot + 3700.0, spans[1][1])]
        self.facts["FIRST_LOGIN"] = str(boot + 3600)
        self.assertEqual(self.check()[title]["result"], "failed")

    def test_without_sign_in(self) -> None:
        wrong = ["admin", "wrong"] * 3
        rows = self.check(answers=wrong + ANSWERS + PORTS + PERSON)
        self.assertEqual(rows["Программа работает"]["result"], "not_checked")
        self.assertEqual(rows["Запись и архив"]["result"], "not_checked")
        self.assertEqual(sum("login" in line for line in self.world.seen), 3)
        self.assertEqual(self.code, 3)

    def test_only_an_administrator(self) -> None:
        self.world.role = "viewer"
        self.check(answers=SIGN_IN + [""] + ANSWERS + PORTS + PERSON)
        self.assertIn("не администратор", self.screen)

    def test_closed_input_is_no_answer(self) -> None:
        self.check(answers=SIGN_IN)
        answers = sc.read_json(f"{self.state}/answers.json", None)
        self.assertEqual(answers, {})
        self.assertIn("никто не ответил", self.page())

    def test_answers_are_marked_and_kept(self) -> None:
        self.check(answers=SIGN_IN + ANSWERS + PORTS + ["нет"] + PERSON[1:])
        self.assertIn("НЕ ПРОЙДЕНО  Живая картинка", self.screen)
        self.check(answers=SIGN_IN + ANSWERS)
        self.assertIn("ответ «нет»", self.page())
        self.assertIn("<td>человек</td>", self.page())

    def test_only_reads_and_no_secrets(self) -> None:
        self.check()
        self.assertEqual(
            {line for line in self.world.seen if not line.startswith("GET ")},
            {"POST /api/login"},
        )
        self.assertEqual(self.world.seen[-1], "GET /api/logout")
        for name in os.listdir(self.state):
            with open(f"{self.state}/{name}", encoding="utf-8") as file:
                text = file.read()
            self.assertNotIn(fake_site.PASSWORD, text)
            self.assertNotIn("secret-token", text)
        self.assertNotIn(fake_site.PASSWORD, self.screen)
        self.assertNotIn("192.168.1.50", self.page())

    def test_real_disk_speed(self) -> None:
        result = sc.disk_speed(self.archive, 8)
        self.assertEqual(os.listdir(self.archive), [])
        if isinstance(result, tuple):
            self.assertGreater(min(result), 0)


class TestBeforeAfter(Base):
    """The tests with a state before and after."""

    def setUp(self) -> None:
        super().setUp()
        beat = mock.patch.object(sc, "heartbeat")
        self.heartbeat = beat.start()
        # the real one never comes back: the power is gone
        self.heartbeat.side_effect = KeyboardInterrupt
        self.addCleanup(beat.stop)

    def begin(self, kind: str, ago: float) -> None:
        """Start a test, then move its beginning into the past."""
        self.offset = 1000.0
        code, screen = self.run_tool("before", kind, answers=SIGN_IN)
        self.assertEqual(code, 130 if kind == "power" else 0, screen)
        path = f"{self.state}/before-{kind}.json"
        pending = sc.read_json(path, {})
        self.at = pending["at"] = time.time() - ago
        sc.write_text(path, json.dumps(pending))

    def finish(self, kind: str, answers: list[str] | None = None) -> dict:
        """End the test; returns its row."""
        self.code, self.screen = self.run_tool(
            "after", kind, answers=(answers or []) + SIGN_IN
        )
        runs = sc.read_json(f"{self.state}/tests.json", [])
        self.run_result = runs[-1] if runs else {}
        return self.run_result.get("row", {})

    def power_cut(
        self, lost: float = 12, start: float = 90, name: str = "sklad"
    ) -> None:
        """The plug was pulled; "name" lost that much before, started that late."""
        cut, boot = self.at + 20, self.at + 100
        for camera in self.world.spans:
            mine = camera == name
            self.world.spans[camera] = [
                (self.at - 5000, cut - (lost if mine else 5)),
                (boot + (start if mine else 60), time.time() + 999),
            ]
        sc.write_text(f"{self.state}/heartbeat", f"{cut:.1f} 1000.0\n")
        self.offset = 2000.0
        self.facts.update(
            BOOT_ID="second",
            BOOT_TIME=str(int(boot)),
            CLEAN_STOP="no",
            LOG="130:def:1",
            CLOCK_LAST="2000.0",
        )

    def test_power(self) -> None:
        self.begin("power", 2000)
        self.heartbeat.assert_called_once()
        self.power_cut()
        row = self.finish("power")
        self.assertEqual(row["result"], "passed", row)
        # 12 before the cut, 80 without power, 90 until the cameras were back
        self.assertAlmostEqual(
            self.run_result["missing_seconds"]["sklad"], 182, delta=2
        )
        self.assertIn("не хватает всего 182 с", self.screen)
        self.assertIn("проведено 1 из 3", self.page())
        self.assertFalse(os.path.exists(f"{self.state}/before-power.json"))
        self.assertFalse(os.path.exists(f"{self.state}/heartbeat"))

    def test_plug_that_was_never_pulled(self) -> None:
        self.heartbeat.side_effect = None
        code, screen = self.run_tool("before", "power", answers=SIGN_IN)
        self.assertEqual(code, 1)
        self.assertIn("испытание отменено", screen)
        self.assertEqual(os.listdir(self.state), ["facts.env"])

    def test_power_three_times(self) -> None:
        for _ in range(3):
            self.facts["BOOT_ID"] = "first"
            self.begin("power", 2000)
            self.power_cut()
            self.finish("power")
        runs = sc.read_json(f"{self.state}/tests.json", [])
        self.assertEqual(sc.test_rows(runs, set())[0].result, "passed")
        runs[1]["row"]["problems"] = ["плохо"]
        self.assertEqual(sc.test_rows(runs, set())[0].result, "failed")

    def test_power_faults(self) -> None:
        for change, word in (
            ({"lost": 200.0}, "до отключения потеряно 200 с"),
            ({"start": 900.0}, "запись пошла через 900 с"),
            ({"start": 1e6}, "запись не пошла"),
        ):
            with self.subTest(word):
                self.facts["BOOT_ID"] = "first"
                self.facts["DB"] = "ok"
                now = time.time()
                for name in self.world.spans:
                    self.world.spans[name] = [(now - 90000, now + 999)]
                self.begin("power", 2000)
                self.power_cut(**change)
                row = self.finish("power")
                self.assertEqual(row["result"], "failed")
                self.assertIn(word, " ".join(row["problems"]))
                self.assertFalse(any("Касса" in text for text in row["problems"]))

    def test_power_databases(self) -> None:
        for key, value, word in (
            ("DB", "damaged", "база данных повреждена"),
            ("LOG", "damaged", "журнала действий повреждён"),
            ("LOG", "7:abc:1", "было 120 записей, осталось 7"),
        ):
            with self.subTest(word):
                self.facts.update(BOOT_ID="first", DB="ok", LOG="120:abc:1")
                self.begin("power", 2000)
                self.power_cut()
                self.facts[key] = value
                row = self.finish("power")
                self.assertEqual(row["result"], "failed")
                self.assertIn(word, " ".join(row["problems"]))

    def test_power_archive_does_not_open(self) -> None:
        self.begin("power", 2000)
        self.power_cut()
        self.world.unplayable = [(self.at, self.at + 20)]
        row = self.finish("power")
        self.assertEqual(row["result"], "failed")
        self.assertIn("не открывается", " ".join(row["problems"]))

    def test_power_by_the_button_proves_nothing(self) -> None:
        for stop in ("yes", ""):
            with self.subTest(stop):
                self.facts["BOOT_ID"] = "first"
                self.begin("power", 2000)
                self.power_cut()
                self.facts["CLEAN_STOP"] = stop
                self.assertEqual(self.finish("power")["result"], "not_checked")

    def test_clock_set_back_during_a_test(self) -> None:
        """A real hole of 300 seconds, closed by a clock that went back as much."""
        self.space(500_000, 0)
        for kind, ago, said in (("offline", 87000, ["да"]), ("disk", 7200, [])):
            with self.subTest(kind):
                self.begin(kind, ago)
                self.delete_oldest()
                self.space(2_000, 499_000)
                self.assertEqual(self.finish(kind, said)["result"], "passed")
                self.space(500_000, 0)
                self.begin(kind, ago)
                self.delete_oldest()
                self.space(2_000, 499_000)
                self.offset = 700.0
                row = self.finish(kind, said)
                self.assertEqual(row["result"], "not_checked")
                self.assertIn("часы переводили назад на 300 с", self.screen)
                self.space(500_000, 0)

    def test_clock_over_a_restart(self) -> None:
        good = dict(self.facts)
        for kind, said in (("power", []), ("zone", ["да"])):
            for case in ("good", "journal", "later", "board", "unknown", "beat"):
                if (kind, case) == ("zone", "beat"):
                    continue
                with self.subTest(kind=kind, case=case):
                    self.facts = dict(good)
                    if case == "board":
                        self.facts["RTC_OFFSET"] = ""
                    self.begin(kind, 2000)
                    self.power_cut()
                    at = int(self.at)
                    self.facts.update(ZONE_CHANGES=f"{at + 5} ", RTC_OFFSET="0")
                    if case == "journal":
                        self.facts["CLOCK_STEPS"] = f"{at + 500}:-300 "
                    if case == "later":
                        self.offset -= 300
                    if case == "unknown":
                        self.facts["CLOCK_SINCE"] = ""
                    if case == "beat":
                        sc.write_text(f"{self.state}/heartbeat", f"{at + 20} 700.0\n")
                    row = self.finish(kind, said)
                    wanted = "passed" if case == "good" else "not_checked"
                    self.assertEqual(row["result"], wanted, row)

    def test_started_with_an_earlier_time(self) -> None:
        self.begin("power", 2000)
        self.power_cut()
        sc.write_text(f"{self.state}/heartbeat", f"{self.at + 130:.1f} 1000.0\n")
        self.finish("power")
        self.assertIn("время до отключения", self.screen)

    def test_board_has_to_be_right_before_a_restart(self) -> None:
        self.facts["RTC_OFFSET"] = "-40"
        for kind, code in (("power", 1), ("zone", 1), ("disk", 0)):
            result, screen = self.run_tool("before", kind, answers=SIGN_IN)
            self.assertEqual(result, code, kind)
            self.assertEqual("hwclock --systohc" in screen, code == 1)

    def test_too_early(self) -> None:
        self.begin("power", 2000)
        self.assertEqual(self.finish("power"), {})
        self.assertIn("не перезапускался", self.screen)
        self.power_cut()
        self.facts["BOOT_TIME"] = str(int(time.time() - 300))
        self.assertEqual(self.finish("power"), {})
        self.assertTrue(os.path.exists(f"{self.state}/before-power.json"))
        self.assertEqual(self.code, 1)
        self.run_tool("report")
        self.assertIn("начато и не закончено", self.page())

    def test_damaged_state_before_a_test(self) -> None:
        self.begin("disk", 7200)
        path = f"{self.state}/before-disk.json"
        whole = sc.read_json(path, {})
        for key in ("at", "space", "cameras", "log"):
            for content in (
                {k: v for k, v in whole.items() if k != key},
                {**whole, key: "x"},
            ):
                with self.subTest(key=key, there=key in content):
                    sc.write_text(path, json.dumps(content))
                    self.assertEqual(self.finish("disk"), {})
                    self.assertEqual(self.code, 1)
                    self.assertIn("повреждена. Начните снова", self.screen)
        # without the clock the rest is still compared
        sc.write_text(path, json.dumps({**whole, "clock": None}))
        self.assertEqual(self.finish("disk")["result"], "not_checked")

    def test_damaged_history_is_kept(self) -> None:
        self.space(500_000, 0)
        sc.write_text(f"{self.state}/tests.json", "{ not json")
        self.begin("disk", 7200)
        self.space(2_000, 499_000)
        self.delete_oldest()
        self.assertEqual(self.finish("disk")["result"], "passed")
        self.assertIn("прошлых испытаний повреждена", self.page())

    def test_answers_of_another_form(self) -> None:
        for part, body in (
            ("sklad/recordings/coverage", {"spans": [{}]}),
            ("sklad/recordings/summary", [{}]),
        ):
            with self.subTest(part):
                self.space(500_000, 0)
                self.world.odd = {}
                self.begin("disk", 7200)
                self.space(2_000, 499_000)
                self.delete_oldest()
                self.world.odd = {part: body}
                row = self.finish("disk")
                self.assertEqual(row["problems"], [])
                self.assertIn("Касса", " ".join(row["found"]))

    def test_after_without_before(self) -> None:
        self.assertEqual(self.finish("disk"), {})
        self.assertIn("check before disk", self.screen)

    def test_before_needs_a_working_system(self) -> None:
        now = time.time()
        self.world.spans = {n: [(now - 9000, now - 900)] for n in self.world.spans}
        code, screen = self.run_tool("before", "power", answers=SIGN_IN)
        self.assertEqual(code, 1)
        self.assertIn("не начато", screen)
        self.assertEqual(os.listdir(self.state), ["facts.env", "answers.json"][:1])

    def space(self, free: float, fill: float) -> None:
        """Space of the recordings disk from now on, in MB."""
        patch = mock.patch.object(
            sc, "disk_space", lambda _: {"total": 1e6, "free": free, "fill": fill}
        )
        patch.start()
        self.addCleanup(patch.stop)

    def delete_oldest(self) -> None:
        for name, spans in self.world.spans.items():
            self.world.spans[name] = [(spans[0][0] + 4000, spans[0][1]), *spans[1:]]

    def test_full_disk(self) -> None:
        self.space(500_000, 0)
        self.begin("disk", 7200)
        self.space(2_000, 499_000)
        self.delete_oldest()
        row = self.finish("disk")
        self.assertEqual(row["result"], "passed", row)
        self.assertIn(f"rm /mnt/ptmk-archive/{sc.FILL_FILE}", self.screen)

    def test_full_disk_faults(self) -> None:
        self.space(500_000, 0)
        self.begin("disk", 7200)
        self.space(0, 499_000)
        self.assertIn("не удалялось", " ".join(self.finish("disk")["problems"]))

        self.space(500_000, 0)
        self.begin("disk", 7200)
        self.space(0, 499_000)
        self.delete_oldest()
        begin, _ = self.world.spans["sklad"][-1]
        self.world.spans["sklad"][-1] = (begin, time.time() - 1120)
        row = self.finish("disk")
        self.assertIn("не хватает 1000 с", " ".join(row["problems"]))

        self.world.spans["sklad"][-1] = (begin, time.time() + 999)
        self.space(500_000, 0)
        self.begin("disk", 7200)
        self.assertEqual(self.finish("disk")["result"], "not_checked")

    def test_forgotten_fill_file(self) -> None:
        open(f"{self.archive}/{sc.FILL_FILE}", "w").close()
        rows = self.check()
        self.assertEqual(rows["Посторонний файл на диске записей"]["result"], "failed")

    def test_offline(self) -> None:
        self.begin("offline", 87000)
        self.world.spans = {
            n: [(self.at - 9000, time.time() + 999)] for n in self.world.spans
        }
        self.assertEqual(self.finish("offline", ["да"])["result"], "passed")
        for ago, internet, said, result in (
            (80000, "no", "да", "not_checked"),
            (87000, "yes", "да", "not_checked"),
            (87000, "no", "", "not_checked"),
            (87000, "no", "нет", "failed"),
        ):
            with self.subTest(result=result, internet=internet, said=said):
                self.facts["INTERNET"] = "no"
                self.begin("offline", ago)
                self.facts["INTERNET"] = internet
                self.assertEqual(self.finish("offline", [said])["result"], result)
        self.facts["INTERNET"] = "yes"
        code, screen = self.run_tool("before", "offline", answers=SIGN_IN)
        self.assertEqual(code, 1)
        self.assertIn("Интернет ещё есть", screen)

    def test_zone(self) -> None:
        good = dict(self.facts)
        for change, said, result in (
            ({}, "да", "passed"),
            ({}, "нет", "failed"),
            ({"ZONE": "UTC"}, "да", "failed"),
            ({"CONTAINER_ZONE": "+0000"}, "да", "failed"),
            ({"RTC_OFFSET": "7200"}, "да", "failed"),
            ({"ZONE_CHANGES": ""}, "да", "not_checked"),
            ({"INTERNET": "yes"}, "да", "not_checked"),
        ):
            with self.subTest(change=change, said=said):
                self.facts = dict(good)
                self.begin("zone", 2000)
                self.power_cut()
                self.facts["ZONE_CHANGES"] = f"{int(self.at + 5)} "
                self.facts.update(change)
                row = self.finish("zone", [said])
                self.assertEqual(row["result"], result, row)

    def test_heartbeat_belongs_to_the_test(self) -> None:
        path = f"{self.state}/heartbeat"
        sc.write_text(path, "1000.0 5.0\n")
        self.assertIsNone(sc.read_beat(path, 2000))
        sc.write_text(path, "3000.0 5.0\n")
        self.assertEqual(sc.read_beat(path, 2000), (3000.0, 5.0))
        # the power went while the line was written
        sc.write_text(path, "3000.0")
        self.assertIsNone(sc.read_beat(path, 2000))


if __name__ == "__main__":
    unittest.main()
