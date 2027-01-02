"""The acceptance script of the action log must not pass a bad log."""

import argparse
import contextlib
import copy
import hashlib
import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

from frigate.action_log import storage

SCRIPT = (
    Path(__file__).parents[2] / "testing-scripts" / "action_log_acceptance.py"
).resolve()
NOW = 1_800_000_000_000
OWN_IP = "10.0.0.5"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("action_log_acceptance", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses look their module up
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def entry(seq: int, action: str, **values: Any) -> dict[str, Any]:
    ts_ms = values.pop("ts_ms", NOW + seq * 10)
    return {
        "seq": seq,
        "ts_ms": ts_ms,
        "time": datetime.fromtimestamp(ts_ms / 1000, UTC).isoformat(),
        "actor_kind": "user",
        "actor": "boss",
        "role": "admin",
        "ip": OWN_IP,
        "via": "web",
        "action": action,
        "phase": "single",
        "result": "ok",
        "camera": None,
        "object_id": None,
        "range_start": None,
        "range_end": None,
        "request_id": None,
        "details": None,
        **values,
    }


def by_system(seq: int, action: str, **values: Any) -> dict[str, Any]:
    nobody = {"actor_kind": "system", "actor": None, "role": None, "ip": None}
    return entry(seq, action, **{**nobody, "via": "system", **values})


@unittest.skipUnless(SCRIPT.exists(), "the script is not part of this copy")
class AcceptanceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.script = load()
        self.addCleanup(sys.modules.pop, "action_log_acceptance")
        quiet = patch.object(self.script.time, "sleep")
        quiet.start()
        self.addCleanup(quiet.stop)

    def judge(
        self,
        change: Callable[[list[dict[str, Any]]], Any] | None = None,
        password: str = "Right-horse-77",
        my_address: str | None = None,
        raw_settings: str | None = None,
        cameras: dict[str, Any] | None = None,
        camera: str | None = None,
    ) -> tuple[int, str]:
        """The exit code for a log after one sign-in, and the table."""
        s = self.script
        options = argparse.Namespace(
            address="http://127.0.0.1:1",
            internal=None,
            known=[],
            user="boss",
            password=password,
            reading=True,
            container=None,
            window=600,
            my_address=my_address,
        )
        table = s.Table()
        run = s.Acceptance(options, table)
        run.raw_settings = raw_settings
        run.site.own_ip = OWN_IP
        run.settings = {"cameras": cameras or {}}

        log = [
            by_system(1, "system.start", ts_ms=NOW - 50_000),
            entry(2, "auth.login", ts_ms=NOW - 40_000),
            entry(3, "auth.login"),
        ]
        if change:
            change(log)
        run.first_seq, run.began_ms = log[1]["seq"], NOW
        # written by the program itself: the chain is right
        value = s.GENESIS
        for item in log:
            value = hashlib.sha256((value + s.link(item).text).encode()).hexdigest()
        run.chain.see(log[-1]["seq"], value)

        row = s.Row("sign-in", core=True)
        table.rows.append(row)
        run.expected.append(
            s.Expected(
                row,
                "x",
                run.people["boss"],
                "auth.login",
                NOW,
                NOW + 100,
                camera=camera,
            )
        )
        with (
            patch.object(run, "pages", lambda *_: iter([log[::-1]])),
            patch.object(run, "status", lambda **_: {}),
        ):
            run.judge()
        return table.verdict(), table.show()

    def assert_code(self, code: int, **values: Any) -> str:
        found, table = self.judge(**values)
        self.assertEqual(found, code, table)
        return table


class TestJudge(AcceptanceTestCase):
    def test_a_right_log_passes(self) -> None:
        self.assert_code(0)

    def test_entries_lost_before_the_run_do_not_pass(self) -> None:
        def roll_back(log: list[dict[str, Any]]) -> None:
            details = {"reason": "rolled_back", "lost_from": 2, "lost_to": 30}
            log[1] = by_system(
                31, "log.integrity_failed", ts_ms=NOW - 40_000, details=details
            )
            log[2]["seq"] = 32

        table = self.assert_code(2, change=roll_back)
        self.assertIn("№ 2-30", table)

    def test_entries_lost_during_the_run_fail(self) -> None:
        self.assert_code(
            1,
            change=lambda log: log.append(
                by_system(4, "log.gap", result="error", details={"lost": 300})
            ),
        )

    def test_an_outage_that_lost_nothing_passes(self) -> None:
        self.assert_code(
            0,
            change=lambda log: log.append(by_system(4, "log.gap", details={"lost": 0})),
        )

    def test_the_address_of_the_person_is_compared(self) -> None:
        def address(value: str | None) -> Callable[[list[dict[str, Any]]], Any]:
            return lambda log: [e.update(ip=value) for e in log[1:]]

        self.assert_code(1, change=address(None))
        self.assert_code(1, change=address(""))
        # the same wrong address everywhere, or a device between the two
        self.assertIn("8.8.8.8", self.assert_code(2, change=address("8.8.8.8")))
        self.assert_code(0, change=address("8.8.8.8"), my_address="8.8.8.8")
        self.assert_code(1, change=address("8.8.8.8"), my_address="9.9.9.9")

    def test_no_secret_passes(self) -> None:
        settings = 'path: rtsp://admin:Kamera12345@10.0.0.9/1\npassword: "Mqtt-1#2"\n'
        for text in (
            'my Par"ol\\77 here',
            "rtsps://10.0.0.9/1",
            "RTSP://10.0.0.9/1",
            "user:Unknown99@10.0.0.9:554/1",
            "Kamera12345",
            "Mqtt-1#2",
        ):
            for place in (1, 2):
                with self.subTest(text, before_the_run=place == 1):
                    table = self.assert_code(
                        1,
                        change=lambda log: log[place].update(details={"x": [text]}),
                        password='Par"ol\\77',
                        raw_settings=settings,
                    )
                    self.assertNotIn(text, table)

    def test_a_password_that_is_a_common_word_is_no_false_alarm(self) -> None:
        table = self.assert_code(0, raw_settings="password: admin\n")
        self.assertIn("слишком простых паролей", table)

    def test_entries_of_others_do_not_pass(self) -> None:
        for code, item in (
            (2, entry(4, "video.delete", actor="petya")),
            (2, by_system(4, "camera.command", actor_kind="mqtt", via="mqtt")),
            (1, by_system(4, "video.delete")),
        ):
            with self.subTest(kind=item["actor_kind"]):
                table = self.assert_code(
                    code, change=lambda log: log.append(copy.deepcopy(item))
                )
                self.assertIn("№ 4", table)

    def test_the_name_beside_the_camera_is_compared(self) -> None:
        for name, shown, code in (
            ("Ворота", "Ворота", 0),
            ("Ворота", "Двор", 1),
            ("Ворота", None, 1),
            ("Ж" * 120, "Ж" * 99 + "…", 0),
            ("rtsp://a:b@10.0.0.9/1", "[removed]", 0),
            ("Двор 10.0.0.9", "[removed]", 0),
        ):
            with self.subTest(name=name, shown=shown):
                details = {"camera_name": shown} if shown else None
                self.assert_code(
                    code,
                    change=lambda log: log[2].update(camera="cam_1", details=details),
                    cameras={"cam_1": {"friendly_name": name}},
                    camera="cam_1",
                )

    def test_a_shown_time_that_is_not_the_stored_one_fails(self) -> None:
        self.assert_code(
            1, change=lambda log: log[2].update(time="2027-01-15T13:00:00+00:00")
        )


class TestReading(AcceptanceTestCase):
    def test_a_second_run_soon_after_the_first_is_no_false_alarm(self) -> None:
        """Reading again within ten minutes belongs to the group before."""
        s = self.script
        options = argparse.Namespace(
            address="http://127.0.0.1:1",
            internal=None,
            known=[],
            user="boss",
            password="Right-horse-77",
            reading=True,
        )
        table = s.Table()
        run = s.Acceptance(options, table)
        run.first_seq = 2
        log = [entry(1, "auth.login"), entry(2, "log.view")]
        refused = s.Answer(401, {}, b"", {}, 0, 0, 0.0)
        with (
            patch.object(run.site, "call", return_value=refused),
            patch.object(
                run,
                "entries",
                lambda _who, after: [e for e in log if e["seq"] > after],
            ),
        ):
            # the later rows need a whole server
            with contextlib.suppress(Exception):
                run.try_reading()
        self.assertEqual(table.rows[0].problems, [])


class TestChain(AcceptanceTestCase):
    def test_hidden_details_do_not_break_the_chain(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = f"{folder}/log.db"
            log = storage.ActionLog.open(path)
            for details in ({"a": 1}, {"x": "rtsp://admin:pw12345@10.0.0.9/1"}, None):
                log.append(
                    storage.NewActionLogEntry(
                        ts_ms=NOW,
                        actor_kind="user",
                        actor="boss",
                        via="web",
                        action="video.delete",
                        phase="single",
                        result="ok",
                        details=details,
                    )
                )
            self.assertEqual(log.verify().status, "intact")
            head = log.head()
            log.close()
            conn = sqlite3.connect(path)
            names = storage._HASHED_COLUMNS
            rows = conn.execute(f"SELECT {','.join(names)} FROM action_log").fetchall()
            conn.close()
        entries = [dict(zip(names, row)) for row in rows]
        for item in entries:
            item["details"] = item["details"] and json.loads(item["details"])
        self.assertEqual(entries[1]["details"], {"_redacted": True})

        chain, row = self.script.Chain(), self.script.Row("chain")
        chain.see(*head)
        chain.check([self.script.link(item) for item in entries], row)
        self.assertEqual(row.problems, [])


class TestSecondCopy(AcceptanceTestCase):
    def test_the_printed_password_is_changed_before_anything_else(self) -> None:
        """With the first password the program can refuse everything else."""
        s = self.script
        calls: list[tuple[str, str]] = []
        current = ["printed"]

        def answer(status: int) -> Any:
            return s.Answer(status, {}, b"{}", {}, 0, 0, 0.0)

        class Program:
            def call(self, who: str, method: str, path: str, body: Any = None) -> Any:
                calls.append((method, path))
                if path == "/api/users/admin/password":
                    if body.get("old_password") != current[0]:
                        return answer(400)
                    current[0] = body["password"]
                    return answer(200)
                return answer(403 if current[0] == "printed" else 200)

            def sign_in(self, who: str, password: str) -> Any:
                return answer(200 if password == current[0] else 401)

        def wait(made: Any) -> None:
            made.password = made.password or "printed"
            made.site = Program()

        source = json.dumps([{"Image": "x", "Mounts": []}])
        with (
            patch.object(s, "docker", return_value=source),
            patch.object(s.Copy, "shell", return_value=""),
            patch.object(s.Copy, "wait", wait),
        ):
            made = s.Copy("frigate", "1g")
            made.begin()
            self.assertEqual(made.strict().status, 200)
        self.assertEqual(calls[0], ("PUT", "/api/users/admin/password"))
        self.assertNotEqual(made.password, "printed")


if __name__ == "__main__":
    unittest.main()
