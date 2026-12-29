"""Tests for reading and exporting the action log (work plan row 7)."""

import csv
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from unittest.mock import patch

from frigate.action_log import (
    ActionLog,
    ActionLogCause,
    ActionLogUnavailable,
    NewActionLogEntry,
)
from frigate.action_log import check as check_module
from frigate.action_log import reader as reader_module
from frigate.action_log.api import ViewGrouping
from frigate.action_log.reader import ActionLogFilter, ActionLogReader
from frigate.api import action_log as api_module
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

ROUTES = ("/action_log", "/action_log/status", "/action_log/export")
ADMIN = {"remote-user": "aman", "remote-role": "admin"}


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp() * 1000)


class ActionLogHttpTestCase(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, Recordings, ReviewSegment])
        # Ashgabat is UTC+5 all year
        self.minimal_config["ui"] = {"timezone": "Asia/Ashgabat"}
        self.app = super().create_app(enforce_default_admin=True)
        folder = tempfile.mkdtemp(prefix="frigate_action_log_")
        self.addCleanup(shutil.rmtree, folder, True)
        self.db_path = os.path.join(folder, "action_log", "action_log.db")
        self.log = ActionLog.open(self.db_path)
        self.addCleanup(self.log.close)
        self.app.action_log = self.log
        self.client = AuthTestClient(self.app)

    def add(self, count: int = 1, **values) -> None:
        self.log.append_batch(
            [
                NewActionLogEntry(
                    **{
                        "ts_ms": ms("2026-12-28T12:00:00+05:00") + i,
                        "actor_kind": "user",
                        "actor": "aman",
                        "role": "admin",
                        "via": "web",
                        "action": "view.archive",
                        "phase": "single",
                        "result": "ok",
                        **values,
                    }
                )
                for i in range(count)
            ]
        )

    def edit_from_outside(self, *statements: str) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP TRIGGER action_log_refuse_update")
        for statement in statements:
            conn.execute(statement)
        conn.commit()
        conn.close()

    def get(self, path: str, status: int = 200, **params):
        response = self.client.get(path, params=params, headers=dict(ADMIN))
        self.assertEqual(response.status_code, status, response.text[:300])
        return response

    def seqs(self, **params) -> list[int]:
        return [e["seq"] for e in self.get("/action_log", **params).json()["entries"]]

    def export(self, **params) -> tuple[list[dict], dict[str, str]]:
        response = self.get("/action_log/export", **params)
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        delimiter = "," if params.get("separator") == "comma" else ";"
        rows = list(
            csv.reader(
                io.StringIO(response.content.decode("utf-8-sig")), delimiter=delimiter
            )
        )
        header, body = rows[0], rows[1:]
        closing = {row[0]: row[1] for row in body if row[0].startswith("# ")}
        entries = [
            dict(zip(header, row)) for row in body if not row[0].startswith("# ")
        ]
        return entries, closing

    def recorded(self, action: str) -> list[dict]:
        page = ActionLogReader(self.log).page(ActionLogFilter(actions=(action,)), 200)
        return page.entries


class TestRights(ActionLogHttpTestCase):
    def test_only_a_signed_in_admin_can_read(self) -> None:
        self.add()
        for route in ROUTES:
            self.assertEqual(
                self.client.get(route, headers=dict(ADMIN)).status_code, 200
            )
            for user, role in (
                ("viewer", "viewer"),
                ("guard", "operator"),
                # what /auth answers for the internal port
                ("anonymous", "admin"),
                ("", "admin"),
                ("aman", ""),
                ("", ""),
            ):
                with self.subTest(route=route, user=user, role=role):
                    response = self.client.get(
                        route, headers={"remote-user": user, "remote-role": role}
                    )
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn("entries", response.text)

    def test_refusals_are_recorded(self) -> None:
        for route in ROUTES:
            for _ in range(3):
                self.client.get(
                    route, headers={"remote-user": "guard", "remote-role": "viewer"}
                )
            self.client.get(
                route, headers={"remote-user": "anonymous", "remote-role": "admin"}
            )
        denied = self.recorded("access.denied")[::-1]
        self.assertEqual(
            [(e["actor_kind"], e["actor"], e["details"]["resource"]) for e in denied],
            [
                entry
                for route in ROUTES
                for entry in (
                    ("user", "guard", route),
                    ("internal_port", None, route),
                )
            ],
        )
        self.assertEqual(self.recorded("log.view"), [])
        self.assertEqual(self.recorded("log.export"), [])

    def test_refused_without_the_global_admin_check_too(self) -> None:
        app = super().create_app(enforce_default_admin=False)
        app.action_log = self.log
        client = AuthTestClient(app)
        for route in ROUTES:
            response = client.get(
                route, headers={"remote-user": "viewer", "remote-role": "viewer"}
            )
            self.assertEqual(response.status_code, 403)

    def test_no_method_except_get(self) -> None:
        self.add(3)
        before = self.log.head()
        for route in (*ROUTES, "/action_log/1"):
            for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
                with self.subTest(route=route, method=method):
                    response = self.client.request(method, route, headers=dict(ADMIN))
                    self.assertIn(response.status_code, (404, 405))
        self.assertEqual(self.log.head(), before)


class TestList(ActionLogHttpTestCase):
    def test_paging_is_stable_while_entries_are_added(self) -> None:
        self.add(25)
        seen: list[int] = []
        params: dict = {"limit": 10}
        while True:
            answer = self.get("/action_log", **params).json()
            seen += [entry["seq"] for entry in answer["entries"]]
            self.add(7)
            if answer["next_before_seq"] is None:
                break
            params["before_seq"] = answer["next_before_seq"]
        self.assertEqual(seen, list(range(25, 0, -1)))
        self.assertGreater(answer["head_seq"], 25)

    def test_last_full_page_has_no_next_page(self) -> None:
        self.add(10)
        answer = self.get("/action_log", limit=10).json()
        self.assertEqual(len(answer["entries"]), 10)
        self.assertIsNone(answer["next_before_seq"])

    def test_empty_log(self) -> None:
        answer = self.get("/action_log").json()
        self.assertEqual((answer["entries"], answer["head_seq"]), ([], None))

    def test_filters_give_the_same_with_and_without_an_index(self) -> None:
        self.add(3, actor="aman", camera="sklad", action="download.clip")
        self.add(3, actor="leyli", camera="kassa", action="download.export")
        self.add(3, actor="leyli", camera="kassa", action="downloads", result="denied")
        self.add(1, actor=None, actor_kind="internal_port", camera=None)
        for limit in (reader_module.INDEX_MATCH_LIMIT, -1):
            with patch.object(reader_module, "INDEX_MATCH_LIMIT", limit):
                self.assertEqual(self.seqs(actor="aman")[-3:], [3, 2, 1])
                self.assertEqual(self.seqs(camera="kassa"), [9, 8, 7, 6, 5, 4])
                self.assertEqual(self.seqs(camera=["kassa", "sklad"], limit=1), [9])
                self.assertEqual(self.seqs(action="download.*"), [6, 5, 4, 3, 2, 1])
                self.assertEqual(self.seqs(action="downloads"), [9, 8, 7])
                self.assertEqual(self.seqs(result="denied"), [9, 8, 7])
                self.assertEqual(self.seqs(actor_kind="internal_port"), [10])
                self.assertEqual(
                    self.seqs(actor="leyli", result="ok", before_seq=6), [5, 4]
                )
                self.assertEqual(self.seqs(actor="' OR 1=1 --"), [])

    def test_day_follows_the_installation_time_zone(self) -> None:
        for moment in (
            "2026-12-27T23:59:59.999+05:00",
            "2026-12-28T00:00:00+05:00",
            "2026-12-28T23:59:59.999+05:00",
            "2026-12-29T00:00:00+05:00",
        ):
            self.add(ts_ms=ms(moment))

        day = {"from": "2026-12-28", "to": "2026-12-28"}
        self.assertEqual(self.seqs(**day), [3, 2])
        self.assertEqual(self.seqs(**{"to": "2026-12-28T00:00"}), [1])
        self.assertEqual(self.seqs(**{"to": "2026-12-27T19:00Z"}), [1])
        start = ms("2026-12-29T00:00:00+05:00")
        self.assertEqual(self.seqs(**{"from": start, "to": start + 1}), [4])

        answer = self.get("/action_log", **day).json()
        self.assertEqual(answer["timezone"], "Asia/Ashgabat")
        self.assertEqual(answer["entries"][1]["time"], "2026-12-28T00:00:00.000+05:00")

        # an offset whose "+" was not escaped
        response = self.client.get(
            "/action_log?to=2026-12-28T00:00+05:00", headers=dict(ADMIN)
        )
        self.assertEqual([e["seq"] for e in response.json()["entries"]], [1])

    def test_wrong_parameters_are_refused(self) -> None:
        for params in (
            {"from": "yesterday"},
            {"from": "2026-13-01"},
            {"to": "9999-12-31"},
        ):
            self.get("/action_log", status=400, **params)
        for params in (
            {"limit": 201},
            {"limit": 0},
            {"before_seq": 0},
            {"before_seq": 2**63},
            {"result": "fine"},
            {"actor": "a" * 1001},
        ):
            self.get("/action_log", status=422, **params)

    def test_start_and_finish_are_tied_together(self) -> None:
        pair = {"action": "export.create", "request_id": "r1"}
        self.add(phase="start", **pair)
        # belongs to the same request but is an event of its own
        self.add(action="camera.change", request_id="r1")
        self.add(phase="start", action="export.create", request_id="r2")
        self.add(phase="finish", result="error", **pair)

        entries = {e["seq"]: e for e in self.get("/action_log").json()["entries"]}
        self.assertEqual(entries[4]["pair"]["seq"], 1)
        self.assertEqual(entries[1]["pair"]["result"], "error")
        self.assertNotIn("pair", entries[1]["pair"])
        self.assertIsNone(entries[2]["pair"])
        # no finish: the outcome is unknown
        self.assertIsNone(entries[3]["pair"])

        # the other half is found when it is not on the page
        (only,) = self.get("/action_log", result="error").json()["entries"]
        self.assertEqual(only["pair"]["seq"], 1)
        (last,) = self.get("/action_log", before_seq=2).json()["entries"]
        self.assertEqual(last["pair"]["seq"], 4)
        self.assertEqual(last["pair"]["time"][-6:], "+05:00")

    def test_reading_is_recorded_once_per_group(self) -> None:
        self.add(3)
        self.get("/action_log", camera="sklad")
        self.get("/action_log")
        self.get("/action_log/status")
        (entry,) = self.recorded("log.view")
        self.assertEqual((entry["actor"], entry["role"]), ("aman", "admin"))
        self.assertEqual(entry["details"], {"filters": {"cameras": ["sklad"]}})

        self.client.get(
            "/action_log", headers={"remote-user": "leyli", "remote-role": "admin"}
        )
        self.assertEqual(len(self.recorded("log.view")), 2)

        # the group is over
        self.app.state.action_log_grouping = ViewGrouping(window_seconds=-1)
        self.get("/action_log")
        self.assertEqual(len(self.recorded("log.view")), 3)

    def test_can_be_read_while_it_cannot_be_written(self) -> None:
        self.add(3)
        self.log._conn.execute("PRAGMA query_only=ON")
        self.assertEqual(self.seqs(), [3, 2, 1])
        status = self.get("/action_log/status").json()
        self.assertEqual(status["state"], "not_writing")
        self.assertTrue(status["last_write_failed"])

        self.log._conn.execute("PRAGMA query_only=OFF")
        self.get("/action_log")
        self.assertEqual(len(self.recorded("log.view")), 1)

    def test_unavailable_log(self) -> None:
        self.app.action_log = ActionLogUnavailable(
            db_path=self.db_path, cause=ActionLogCause.NO_RIGHTS
        )
        for route in ("/action_log", "/action_log/export"):
            answer = self.get(route, status=503).json()
            self.assertEqual(answer["cause"], "no_rights")
        status = self.get("/action_log/status").json()
        self.assertEqual(
            (status["state"], status["available"], status["cause"]),
            ("unavailable", False, "no_rights"),
        )
        self.assertGreater(status["size_bytes"], 0)
        self.assertFalse(status["check"]["running"])

    def test_log_edited_from_outside_still_has_an_answer(self) -> None:
        self.add(6, details={"a": 1})
        self.edit_from_outside(
            "UPDATE action_log SET actor = x'ff00' WHERE seq = 1",
            "UPDATE action_log SET details = 'no json' WHERE seq = 2",
            "UPDATE action_log SET ts_ms = 9223372036854775807 WHERE seq = 3",
            "UPDATE action_log SET ts_ms = 'text', camera = 5 WHERE seq = 4",
            "UPDATE action_log SET actor = CAST(x'41ff42' AS TEXT) WHERE seq = 5",
            """UPDATE action_log SET details =
               '{"a": NaN, "b": 1e999, "c": "\\ud800", "d": [1]}' WHERE seq = 6""",
        )
        entries = {e["seq"]: e for e in self.get("/action_log").json()["entries"]}
        self.assertEqual(entries[1]["actor"], "\ufffd")
        self.assertEqual(entries[2]["details"], {"_unreadable": True})
        self.assertIsNone(entries[3]["time"])
        self.assertIsNone(entries[4]["ts_ms"])
        self.assertEqual(entries[4]["camera"], "5")
        self.assertEqual(entries[5]["actor"], "A\ufffdB")
        self.assertEqual(
            entries[6]["details"], {"a": "nan", "b": "inf", "c": "\ufffd", "d": [1]}
        )
        self.assertEqual(len(self.export()[0]), 7)
        self.get("/action_log/status")

    def test_deceiving_characters_are_made_visible(self) -> None:
        name = "video\u202egpj.exe\x00\x1b[2J\r\n<script>"
        self.add(object_id=name, details={name: [name]})
        response = self.get("/action_log")
        self.assertEqual(response.headers["content-type"], "application/json")
        (entry,) = response.json()["entries"]
        shown = "video\ufffdgpj.exe\ufffd\ufffd[2J\ufffd\ufffd<script>"
        self.assertEqual(entry["object_id"], shown)
        self.assertEqual(entry["details"], {shown: [shown]})


class TestExport(ActionLogHttpTestCase):
    def test_file_holds_the_filtered_entries_and_the_head(self) -> None:
        self.add(3, camera="склад")
        self.add(2, camera="касса", range_start=ms("2026-12-28T14:20:00+05:00"))
        with patch.object(api_module, "EXPORT_CHUNK_ENTRIES", 2):
            entries, closing = self.export(camera="касса")
            everything, _ = self.export(separator="comma")

        self.assertEqual([e["seq"] for e in entries], ["4", "5"])
        self.assertEqual(entries[0]["camera"], "касса")
        self.assertEqual(entries[0]["time"], "2026-12-28 12:00:00")
        self.assertEqual(entries[0]["utc_offset"], "UTC+05:00")
        self.assertEqual(entries[0]["range_start"], "2026-12-28 14:20:00")

        recorded = self.recorded("log.export")
        self.assertEqual(len(recorded), 2)
        self.assertEqual(recorded[1]["result"], "issued")
        self.assertEqual(
            recorded[1]["details"], {"filters": {"cameras": ["касса"]}, "rows": 2}
        )
        self.assertEqual(closing["# rows"], "2")
        self.assertEqual(closing["# log_head_seq"], "6")
        stored = self.log._conn.execute("SELECT hash FROM action_log WHERE seq = 6")
        self.assertEqual(closing["# log_head_hash"], stored.fetchone()[0])
        # the second export shows the first one, not itself
        self.assertEqual([e["seq"] for e in everything], list("123456"))

    def test_text_never_becomes_a_formula(self) -> None:
        names = [
            '=HYPERLINK("http://x";"y")',
            "+1",
            "-1+1",
            "@SUM(A1)",
            "\t=1+1",
            "\r=1+1",
            "\n=1+1",
            "  =1+1",
            "\ufeff=1+1",
            "\uff1d1+1",
            "a;=1+1",
            'a,"=1+1',
            "a;\n=1+1",
        ]
        for name in names:
            self.add(actor=name, camera=name, object_id=name, details={"n": name})
        for separator in ("semicolon", "comma"):
            content = self.get(
                "/action_log/export", separator=separator, actor=names
            ).content.decode("utf-8-sig")
            # whichever separator the program splits at
            for delimiter in ";,":
                for row in csv.reader(io.StringIO(content), delimiter=delimiter):
                    for cell in row:
                        start = cell.lstrip(" \t\r\n\ufeff\"'")
                        if start[:1] in tuple("=+-@\uff1d"):
                            self.assertIn("'", cell[: len(cell) - len(start)], row)
            for line in content.split("\r\n"):
                self.assertNotIn("\n", line)

    def test_nothing_is_sent_when_the_export_cannot_be_recorded(self) -> None:
        self.add(3)
        self.log._conn.execute("PRAGMA query_only=ON")
        response = self.get("/action_log/export", status=503)
        self.assertNotIn("aman", response.text)

    def test_entries_added_during_the_export_are_left_out(self) -> None:
        self.add(10)
        reader = ActionLogReader(self.log)
        matches, up_to = reader.count(ActionLogFilter())
        seqs = []
        for chunk in reader.chunks(ActionLogFilter(), up_to, 3):
            seqs += [entry["seq"] for entry in chunk]
            self.add(5)
        self.assertEqual(seqs, list(range(1, 11)))
        self.assertEqual(matches, 10)

    def test_broken_export_has_no_closing_lines(self) -> None:
        self.add(5)
        received = b""
        with (
            patch.object(api_module, "EXPORT_CHUNK_ENTRIES", 2),
            patch.object(ActionLogReader, "chunks", side_effect=self.failing_chunks),
            self.assertRaises(OSError),
            self.client.stream(
                "GET", "/action_log/export", headers=dict(ADMIN)
            ) as response,
        ):
            for part in response.iter_bytes():
                received += part
        self.assertNotIn(b"log_head_hash", received)

    @staticmethod
    def failing_chunks(*_args):
        yield []
        raise OSError("disk gone")


class TestStatus(ActionLogHttpTestCase):
    def wait_for_check(self, **params) -> dict:
        status = self.get("/action_log/status", **params).json()
        deadline = time.monotonic() + 30
        while status["check"]["running"] and time.monotonic() < deadline:
            time.sleep(0.05)
            status = self.get("/action_log/status").json()
        self.assertFalse(status["check"]["running"])
        return status

    def test_healthy_log(self) -> None:
        self.add(5, camera="sklad")
        first = self.get("/action_log/status").json()
        self.assertIn(first["state"], ("not_checked", "ok"))

        status = self.wait_for_check()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["timezone"], "Asia/Ashgabat")
        self.assertEqual(status["head"]["seq"], 5)
        self.assertEqual(status["head"]["hash"], self.log.head()[1])
        self.assertEqual(status["check"]["last"]["status"], "intact")
        self.assertEqual(status["check"]["last"]["checked_entries"], 5)
        self.assertEqual(
            status["filters"],
            {"actors": ["aman"], "actions": ["view.archive"], "cameras": ["sklad"]},
        )
        self.assertGreater(status["size_bytes"], 4096)
        self.assertEqual((status["kept_files"], status["cause"]), ([], None))

    def test_tampered_log(self) -> None:
        self.add(5)
        self.edit_from_outside("UPDATE action_log SET result = 'denied' WHERE seq = 3")
        status = self.wait_for_check()
        self.assertEqual(status["state"], "tampered")
        self.assertEqual(status["check"]["last"]["broken_seq"], 3)

    def test_recorded_losses_and_kept_files_with_an_intact_chain(self) -> None:
        self.add(5)
        self.log.close()
        with open(self.db_path, "wb") as damaged:
            damaged.write(b"x" * 9000)
        self.log.reopen()
        self.add(2)

        status = self.wait_for_check()
        self.assertEqual(status["check"]["last"]["status"], "intact")
        self.assertEqual(status["state"], "losses")
        self.assertEqual(status["recorded_loss_count"], 1)
        (loss,) = status["recorded_losses"]
        self.assertEqual((loss["seq"], loss["reason"]), (1, "damaged"))
        kept = {file["name"]: file["size_bytes"] for file in status["kept_files"]}
        self.assertEqual(kept[loss["kept_files"][0]], 9000)
        self.assertNotIn(os.path.dirname(self.db_path), json.dumps(status))

    def test_check_runs_once_and_again_when_asked(self) -> None:
        self.add(3)
        self.wait_for_check()
        with patch.object(check_module.subprocess, "run") as run:
            for _ in range(5):
                self.get("/action_log/status")
            # not again so soon, even when asked
            self.get("/action_log/status", check=True)
            run.assert_not_called()

        with patch.object(check_module, "REQUEST_MIN_AGE_SECONDS", 0):
            started = threading.Event()
            release = threading.Event()

            def slow_run(*_args, **_kwargs):
                started.set()
                release.wait(10)
                return subprocess.CompletedProcess([], 0, b'{"status": "intact"}')

            with patch.object(
                check_module.subprocess, "run", side_effect=slow_run
            ) as run:
                self.get("/action_log/status", check=True)
                self.assertTrue(started.wait(10))
                status = self.get("/action_log/status", check=True).json()
                self.assertTrue(status["check"]["running"])
                # the last result stays visible meanwhile
                self.assertEqual(status["check"]["last"]["checked_entries"], 3)
                # writing goes on
                self.add(1)
                release.set()
                self.wait_for_check()
                self.assertEqual(run.call_count, 1)

    def test_failed_check(self) -> None:
        self.add(3)
        with patch.object(
            check_module.subprocess, "run", side_effect=OSError("no memory")
        ):
            status = self.wait_for_check()
        self.assertEqual(status["state"], "check_error")

    def test_check_never_changes_a_damaged_file(self) -> None:
        self.log.close()
        with open(self.db_path, "wb") as damaged:
            damaged.write(b"x" * 9000)
        process = subprocess.run(
            [sys.executable, "-m", "frigate.action_log.check", self.db_path],
            cwd=check_module._PACKAGE_ROOT,
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(process.stdout), {"status": "error"})
        with open(self.db_path, "rb") as file:
            self.assertEqual(file.read(), b"x" * 9000)


class TestTimeZone(ActionLogHttpTestCase):
    def test_server_time_zone_when_none_is_configured(self) -> None:
        self.app.frigate_config.ui.timezone = None
        with patch.object(api_module, "get_localzone", return_value=UTC):
            answer = self.get("/action_log").json()
        self.assertEqual(answer["timezone"], "UTC")

        self.app.frigate_config.ui.timezone = "Mars/Base"
        with patch.object(api_module, "get_localzone", side_effect=ValueError):
            self.assertEqual(self.get("/action_log").json()["timezone"], "UTC")
