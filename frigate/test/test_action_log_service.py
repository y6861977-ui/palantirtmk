"""Tests for the action log during faults (work plan row 6)."""

import asyncio
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from frigate.action_log import (
    ActionLog,
    ActionLogCause,
    ActionLogEntryError,
    ActionLogWriteError,
    NewActionLogEntry,
)
from frigate.action_log import service as service_module
from frigate.action_log import storage as storage_module
from frigate.action_log.catalogue import CATALOGUE, STRICT
from frigate.action_log.check import CheckResult
from frigate.action_log.checkpoint import Checkpoint, CheckpointFile
from frigate.action_log.reserve import Reserve
from frigate.action_log.service import ActionLogService, may_wait

ASHGABAT = timezone(timedelta(hours=5))


def entry(action: str = "view.live", **values: Any) -> NewActionLogEntry:
    return NewActionLogEntry(
        **{
            "ts_ms": int(time.time() * 1000),
            "actor_kind": "user",
            "actor": "aman",
            "role": "viewer",
            "via": "web",
            "action": action,
            "phase": "single",
            "result": "ok",
            **values,
        }
    )


def strict(action: str = "video.delete", **values: Any) -> NewActionLogEntry:
    return entry(action, phase="start", **values)


class ServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="action_log_service_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.db_path = os.path.join(self.root, "config", "action_log", "action_log.db")
        self.head_path = os.path.join(self.root, ".action_log_head")
        for module, name, value in (
            (service_module, "RETRY_SECONDS", (0.05,)),
            (service_module, "REFUSE_SECONDS", 0),
            (service_module, "BUSY_TIMEOUT_SECONDS", 0.3),
            (storage_module, "BUSY_TIMEOUT_SECONDS", 0.3),
        ):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def make(self, begin: bool = True, **options: Any) -> ActionLogService:
        options.setdefault("reserve", self.reserve())
        log = ActionLogService(self.db_path, self.head_path, **options)
        self.addCleanup(log.close)
        return log.begin() if begin else log

    def reserve(self, **options: int) -> Reserve:
        path = os.path.join(os.path.dirname(self.db_path), "reserve.bin")
        return Reserve(path, **{"size": 4000, "step": 1000, "keep_free": 0, **options})

    def rows(self, action: str | None = None) -> list[dict[str, Any]]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(row) for row in conn.execute("SELECT * FROM action_log ORDER BY 1")
            ]
        finally:
            conn.close()
        for row in rows:
            row["details"] = json.loads(row["details"] or "{}")
        return [row for row in rows if action in (None, row["action"])]

    def wait_for(self, condition: Any, seconds: float = 10) -> None:
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, "waited too long")
            time.sleep(0.01)

    def lock_from_outside(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path, isolation_level=None, check_same_thread=False
        )
        conn.execute("BEGIN IMMEDIATE")
        self.addCleanup(conn.close)
        return conn

    def assert_intact(self) -> None:
        with ActionLog.open(self.db_path) as log:
            result = log.verify()
        self.assertEqual(result.status, "intact", result)


class TestWhatMayWait(unittest.TestCase):
    def test_strict_catalogue_actions_are_never_put_off(self) -> None:
        for spec in CATALOGUE.values():
            if spec.type == STRICT:
                with self.subTest(action=spec.action):
                    self.assertFalse(may_wait(strict(spec.action)))
                    self.assertFalse(may_wait(entry(spec.action)))
                    self.assertTrue(may_wait(entry(spec.action, phase="finish")))

    def test_table_of_the_design(self) -> None:
        for action in (
            "view.live",
            "view.archive",
            "view.images",
            "auth.login",
            "auth.logout",
            "system.restart",
            "config.read",
            "log.view",
        ):
            self.assertTrue(may_wait(entry(action)), action)
        for action in (
            "download.export",
            "download.recording",
            "download.clip",
            "download.case",
            "download.image",
            "log.export",
            "something.new",
        ):
            self.assertFalse(may_wait(entry(action, result="issued")), action)
        self.assertTrue(may_wait(entry("access.denied", result="denied")))
        # part of a settings change that has its own start entry
        self.assertTrue(may_wait(entry("camera.delete", request_id="a")))
        self.assertFalse(may_wait(strict("camera.delete", request_id="a")))
        self.assertTrue(may_wait(strict("view.archive")))
        self.assertTrue(
            may_wait(strict("camera.command", via="mqtt", actor_kind="mqtt"))
        )
        self.assertFalse(may_wait(strict("camera.command", via="ws")))


class TestOutage(ServiceTestCase):
    def test_a_healthy_log_stores_views_before_they_are_shown(self) -> None:
        log = self.make()
        self.wait_for(lambda: self.rows("log.checkpoint"))
        for _ in range(3):
            self.assertGreater(log.append(entry()).seq, 0)
        self.assertGreater(asyncio.run(log.append_async(entry())).seq, 0)
        self.assertEqual(len(self.rows("view.live")), 4)
        self.assertEqual(self.rows("log.gap"), [])

    def test_views_do_not_wait_for_a_locked_log(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()

        durations = []
        for number in range(30):
            started = time.monotonic()
            log.append(entry(camera=f"cam{number}"))
            durations.append(time.monotonic() - started)
        self.assertLess(durations[0], 0.25)
        self.assertLess(sum(durations[1:]), 0.25)

        async def views() -> float:
            started = time.monotonic()
            await asyncio.gather(*(log.append_async(entry()) for _ in range(200)))
            return time.monotonic() - started

        self.assertLess(asyncio.run(views()), 0.5)
        with self.assertRaises(ActionLogWriteError) as raised:
            log.append(strict())
        self.assertEqual(raised.exception.cause, ActionLogCause.LOCKED)
        self.assertGreater(log.health().waiting_entries, 200)

        lock.execute("ROLLBACK")
        self.wait_for(lambda: log.health().outage_since_ms is None)

        rows = self.rows()
        gap = next(i for i, row in enumerate(rows) if row["action"] == "log.gap")
        details = rows[gap]["details"]
        self.assertEqual((rows[gap]["result"], details["lost"]), ("ok", 0))
        self.assertEqual(details["causes"], ["locked"])
        self.assertEqual(details["memory_limit"], 5000)
        self.assertEqual(details["refused"], {"video.delete": 1})
        # everything from memory follows, in the order it happened
        waited = rows[gap + 1 :]
        self.assertEqual(len(waited), details["kept_in_memory"])
        self.assertEqual(
            [row["camera"] for row in waited[:30]], [f"cam{n}" for n in range(30)]
        )
        self.assertEqual(self.rows("video.delete"), [])
        self.assert_intact()

    def test_strict_actions_do_not_queue_up_during_an_outage(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        self.assertTrue(log.writable)
        self.lock_from_outside()
        with self.assertRaises(ActionLogWriteError):
            log.append(strict())
        self.assertFalse(log.writable)
        # the file is still open, and can be read
        self.assertTrue(log.available)

        def refused(_: int) -> float:
            started = time.monotonic()
            with self.assertRaises(ActionLogWriteError) as raised:
                log.append(strict())
            self.assertEqual(raised.exception.cause, ActionLogCause.LOCKED)
            return time.monotonic() - started

        with ThreadPoolExecutor(20) as pool:
            durations = sorted(pool.map(refused, range(20)))
        # nearly all are answered at once, none waits for the others in line
        self.assertLess(durations[10], 0.1)
        self.assertLess(durations[-1], 1)

    def test_a_short_lock_does_not_refuse_a_strict_action(self) -> None:
        with mock.patch.object(storage_module, "BUSY_TIMEOUT_SECONDS", 5):
            log = self.make()
            log.append(entry("auth.login"))
            with (
                mock.patch.object(service_module, "BUSY_TIMEOUT_SECONDS", 5),
                ThreadPoolExecutor(5) as pool,
            ):
                lock = self.lock_from_outside()
                waiting = [pool.submit(log.append, strict()) for _ in range(5)]
                time.sleep(service_module.LOCK_WAIT_SECONDS / 2)
                lock.execute("ROLLBACK")
                self.assertTrue(all(item.result().seq for item in waiting))
        self.assertEqual(self.rows("log.gap"), [])

    def test_a_long_lock_refuses_all_after_one_wait(self) -> None:
        with (
            mock.patch.object(storage_module, "BUSY_TIMEOUT_SECONDS", 5),
            mock.patch.object(service_module, "BUSY_TIMEOUT_SECONDS", 5),
            mock.patch.object(service_module, "LOCK_WAIT_SECONDS", 0.5),
            mock.patch.object(service_module, "REFUSE_SECONDS", 2),
        ):
            log = self.make()
            log.append(entry("auth.login"))
            lock = self.lock_from_outside()

            def refused(_: int) -> float:
                started = time.monotonic()
                with self.assertRaises(ActionLogWriteError) as raised:
                    log.append(strict())
                self.assertEqual(raised.exception.cause, ActionLogCause.LOCKED)
                return time.monotonic() - started

            with ThreadPoolExecutor(10) as pool:
                durations = list(pool.map(refused, range(10)))
            # nobody waits again after the first one has found the lock
            self.assertLess(max(durations), 0.9)
            lock.execute("ROLLBACK")
            self.wait_for(lambda: log.writable)
        (gap,) = self.rows("log.gap")
        self.assertEqual(gap["details"]["refused"], {"video.delete": 10})

    def refuse(self, log: ActionLogService, times: int) -> None:
        for _ in range(times):
            with self.assertRaises(ActionLogWriteError):
                log.append(strict())

    def test_refusals_while_the_writer_waits_for_the_file_are_counted(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        self.refuse(log, 1)
        with (
            mock.patch.object(storage_module, "BUSY_TIMEOUT_SECONDS", 10),
            mock.patch.object(service_module, "BUSY_TIMEOUT_SECONDS", 10),
            mock.patch.object(service_module, "LOCK_WAIT_SECONDS", 10),
        ):
            # from now on one attempt waits, its entry is already prepared
            self.wait_for(lambda: log._wait == 10 and log._write_lock.locked())
            time.sleep(0.1)
            self.refuse(log, 7)
            lock.execute("ROLLBACK")
            self.wait_for(lambda: log.writable)
        (gap,) = self.rows("log.gap")
        self.assertEqual(gap["details"]["refused"], {"video.delete": 8})

    def test_refusals_during_the_write_go_into_the_next_entry(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        self.refuse(log, 1)
        find_loss = log._find_loss
        done = []

        def refuse_meanwhile(*args: Any) -> Any:
            # the counts of the entry are fixed, and it is not stored yet
            if not done:
                done.append(True)
                with ThreadPoolExecutor(1) as pool:
                    pool.submit(self.refuse, log, 3).result()
            return find_loss(*args)

        with mock.patch.object(log, "_find_loss", refuse_meanwhile):
            lock.execute("ROLLBACK")
            self.wait_for(lambda: done and log.writable)
        gaps = [row["details"]["refused"] for row in self.rows("log.gap")]
        self.assertEqual(gaps, [{"video.delete": 1}, {"video.delete": 3}])
        self.assert_intact()

    def test_an_outage_that_has_just_ended_refuses_nobody(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        self.refuse(log, 1)
        acquire = log._write_lock.acquire

        class Lock:
            """Taken by the attempt that ends the outage."""

            release = log._write_lock.release

            def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
                if blocking:
                    return acquire(blocking, timeout)
                log._write_lock = real
                lock.execute("ROLLBACK")
                log._write([])
                return False

        with mock.patch.object(service_module, "RETRY_SECONDS", (60,)):
            time.sleep(0.5)
            real, log._write_lock = log._write_lock, Lock()  # type: ignore[assignment]
            self.assertGreater(log.append(strict()).seq, 0)
        (gap,) = self.rows("log.gap")
        self.assertEqual(gap["details"]["refused"], {"video.delete": 1})

    def test_an_invalid_entry_keeps_the_whole_batch_out(self) -> None:
        log = self.make()
        self.lock_from_outside()
        with self.assertRaises(ActionLogEntryError):
            log.append_batch([entry(), entry(result="strange")])
        self.assertEqual(log.health().waiting_entries, 0)

    def test_a_strict_action_brings_the_waiting_entries_with_it(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        log.append(entry(camera="sklad"))
        self.wait_for(lambda: log.health().outage_since_ms is not None)
        with mock.patch.object(service_module, "RETRY_SECONDS", (60,)):
            time.sleep(0.5)
            lock.execute("ROLLBACK")
            stored = log.append(strict())
        self.assertEqual(
            [row["action"] for row in self.rows()][-3:],
            ["log.gap", "view.live", "video.delete"],
        )
        self.assertEqual(stored.seq, self.rows()[-1]["seq"])

    def test_after_a_failure_the_next_strict_actions_are_refused_at_once(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        self.lock_from_outside()
        with (
            mock.patch.object(service_module, "REFUSE_SECONDS", 30),
            mock.patch.object(service_module, "RETRY_SECONDS", (30,)),
        ):
            with self.assertRaises(ActionLogWriteError):
                log.append(strict())
            started = time.monotonic()
            for _ in range(20):
                with self.assertRaises(ActionLogWriteError):
                    log.append(strict())
            self.assertLess(time.monotonic() - started, 0.2)

    def test_full_memory_counts_what_it_loses(self) -> None:
        log = self.make(memory_limit=50, view_limit=40)
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        for number in range(100):
            log.append(entry(actor="leyli", camera=f"cam{number % 2}"))
        for _ in range(12):
            log.append(entry("access.denied", actor="guard", result="denied"))
        health = log.health()
        # the views left room for ten refusals
        self.assertEqual((health.waiting_entries, health.lost_entries), (50, 62))

        lock.execute("ROLLBACK")
        self.wait_for(lambda: log.health().outage_since_ms is None)
        # an attempt that was running takes the later ones in a second gap
        self.wait_for(lambda: log.health().waiting_entries == 0)
        gaps = self.rows("log.gap")
        self.assertEqual({gap["result"] for gap in gaps}, {"error"})
        self.assertEqual(sum(gap["details"]["lost"] for gap in gaps), 62)
        self.assertIn(["leyli", "view.live", "cam0", 30], gaps[0]["details"]["lost_by"])
        self.assertEqual(len(self.rows("access.denied")), 10)
        self.assertEqual(len(self.rows("view.live")), 40)

    def test_failed_sign_ins_leave_room_for_others(self) -> None:
        log = self.make(memory_limit=50, view_limit=30, stranger_limit=10)
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        nobody = {"actor": None, "role": None, "result": "denied"}
        for number in range(200):
            address = f"10.0.{number}.1"
            log.append(entry("auth.login_failed", ip=address, **nobody))
            log.append(
                entry("access.denied", actor_kind="internal_port", ip=address, **nobody)
            )
            log.append(entry(camera=f"cam{number}"))
        for _ in range(10):
            log.append(entry("auth.login"))
        health = log.health()
        self.assertEqual((health.waiting_entries, health.lost_entries), (50, 560))

        lock.execute("ROLLBACK")
        self.wait_for(lambda: log.writable and log.health().waiting_entries == 0)
        self.assertEqual(len(self.rows("auth.login")), 11)
        self.assertEqual(
            len(self.rows("auth.login_failed") + self.rows("access.denied")), 10
        )
        self.assertEqual(len(self.rows("view.live")), 30)
        # the places are free again
        self.assertEqual(+log._held, {})

    def test_wrong_types_are_still_errors_of_the_caller(self) -> None:
        log = self.make()
        with self.assertRaises(ValueError):
            log.append(entry(result="fine"))
        self.assertGreater(log.append(entry()).seq, 0)

    def test_a_log_that_was_unavailable_at_the_start_opens_by_itself(self) -> None:
        folder = os.path.dirname(self.db_path)
        os.makedirs(os.path.dirname(folder))
        Path(folder).write_text("a file where the folder belongs")
        log = self.make()
        self.assertFalse(log.available)
        log.append(entry("system.start", actor_kind="system", via="system"))
        with self.assertRaises(ActionLogWriteError):
            log.append(strict())

        os.remove(folder)
        self.wait_for(lambda: log.available and log.health().outage_since_ms is None)
        self.assertGreater(log.append(strict()).seq, 0)
        self.assertEqual(
            [row["action"] for row in self.rows()],
            ["log.checkpoint", "log.gap", "system.start", "video.delete"],
        )

    def test_a_file_damaged_in_use_is_replaced_without_a_restart(self) -> None:
        log = self.make()
        for _ in range(5):
            log.append(strict())
        for suffix in ("-wal", "-shm"):
            Path(self.db_path + suffix).unlink(missing_ok=True)
        Path(self.db_path).unlink()
        Path(self.db_path).write_bytes(b"x" * 9000)

        self.wait_for(lambda: self.append_works(log))
        losses = self.rows("log.integrity_failed")
        self.assertEqual(losses[0]["details"]["reason"], "damaged")
        # the numbers go on after the lost ones
        self.assertGreater(self.rows()[-1]["seq"], 6)
        self.assert_intact()

    @staticmethod
    def append_works(log: ActionLogService) -> bool:
        try:
            log.append(strict())
        except ActionLogWriteError:
            return False
        return True

    def test_clock_set_back_during_an_outage(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        lock = self.lock_from_outside()
        log.append(entry())
        self.wait_for(lambda: log.health().outage_since_ms is not None)
        real = time.time()
        with mock.patch.object(service_module.time, "time", lambda: real - 86400 * 365):
            lock.execute("ROLLBACK")
            self.wait_for(lambda: log.health().outage_since_ms is None)
        (gap,) = self.rows("log.gap")
        self.assertLess(gap["details"]["to_ms"], gap["details"]["from_ms"])
        self.assertGreaterEqual(gap["details"]["duration_s"], 0)
        self.assertLess(gap["details"]["duration_s"], 20)
        self.assert_intact()


class TestReserve(ServiceTestCase):
    def test_grows_and_shrinks_in_steps(self) -> None:
        reserve = self.reserve()
        os.makedirs(os.path.dirname(self.db_path))
        self.assertFalse(reserve.release())
        self.assertEqual([reserve.grow() for _ in range(4)], [False] * 3 + [True])
        self.assertEqual(reserve.current(), 4000)
        self.assertTrue(reserve.release())
        self.assertEqual(reserve.current(), 3000)

    def test_leaves_space_to_others(self) -> None:
        os.makedirs(os.path.dirname(self.db_path))
        self.assertFalse(self.reserve(keep_free=2**60).grow())

    def test_a_full_disk_uses_the_reserve_before_anything_is_refused(self) -> None:
        log = self.make()
        log.append(entry())
        while not log._reserve.grow():
            pass
        real = ActionLog._store

        def full(log_: ActionLogService, *args: Any) -> Any:
            if log_._reserve.current() > 2000:
                raise ActionLogWriteError("disk full", ActionLogCause.NO_SPACE)
            return real(log_, *args)

        with mock.patch.object(ActionLog, "_store", full):
            self.assertGreater(log.append(strict()).seq, 0)
        self.assertEqual(log._reserve.current(), 2000)
        self.assertIsNone(log.health().outage_since_ms)


class TestCheckpoint(ServiceTestCase):
    def fill(self, count: int = 5) -> None:
        log = self.make()
        for _ in range(count):
            log.append(strict())
        log.close()

    def copy(self) -> str:
        target = os.path.join(self.root, "copy")
        shutil.copytree(os.path.dirname(self.db_path), target)
        return target

    def put_back(self, copy: str) -> None:
        shutil.rmtree(os.path.dirname(self.db_path))
        shutil.copytree(copy, os.path.dirname(self.db_path))

    def restart(self) -> list[dict[str, Any]]:
        log = self.make()
        log.append(entry("system.start", actor_kind="system", via="system"))
        self.wait_for(lambda: self.rows("system.start"))
        self.events = list(log._events)
        log.close()
        self.assert_intact()
        return self.rows("log.integrity_failed")

    def test_orderly_restart_finds_nothing(self) -> None:
        self.fill()
        self.assertEqual(self.restart(), [])
        self.assertEqual(self.restart(), [])
        self.assertEqual(self.events, [])
        self.assertEqual(len(self.rows("log.checkpoint")), 1)

    def test_an_older_copy_is_found(self) -> None:
        self.fill()
        old_head = self.rows()[-1]["seq"]
        copy = self.copy()
        self.fill()
        lost_head = self.rows()[-1]
        self.put_back(copy)

        (loss,) = self.restart()
        self.assertEqual(
            loss["details"],
            {
                "reason": "rolled_back",
                "lost_from": old_head + 1,
                "lost_to": lost_head["seq"],
                "known_seq": lost_head["seq"],
                "known_hash": lost_head["hash"],
            },
        )
        self.assertEqual(loss["seq"], lost_head["seq"] + 1)
        self.assertEqual(
            self.events, [("action_log_changed", {"reason": "rolled_back"})]
        )
        # said once, not at every start
        self.assertEqual(len(self.restart()), 1)

    def test_an_older_copy_with_new_entries_is_found(self) -> None:
        self.fill()
        copy = self.copy()
        self.fill(2)
        self.put_back(copy)
        with ActionLog.open(self.db_path) as other:
            for _ in range(20):
                other.append(strict())
        (loss,) = self.restart()
        self.assertEqual(loss["details"]["reason"], "replaced")

    def test_a_removed_log_is_found(self) -> None:
        self.fill()
        head = self.rows()[-1]["seq"]
        shutil.rmtree(os.path.dirname(self.db_path))
        (loss,) = self.restart()
        self.assertEqual(loss["details"]["reason"], "missing")
        self.assertEqual(
            (loss["details"]["lost_from"], loss["details"]["lost_to"]), (1, head)
        )

    def test_a_missing_checkpoint_is_a_warning_and_no_accusation(self) -> None:
        self.fill()
        os.remove(self.head_path)
        self.assertEqual(self.restart(), [])
        self.assertEqual(self.events, [("action_log_checkpoint_missing", {})])
        self.assertEqual(
            [row["details"]["reason"] for row in self.rows("log.checkpoint")],
            ["created", "missing"],
        )

    def test_a_senseless_checkpoint_cannot_harm_the_log(self) -> None:
        self.fill()
        for content in (
            b"",
            b"x" * 9000,
            b'{"seq": 9}',
        ):
            Path(self.head_path).write_bytes(content)
            self.assertEqual(self.restart(), [])
        CheckpointFile(self.head_path).write(Checkpoint(2**62, "a" * 64))
        self.assertEqual(self.restart(), [])
        self.assertLess(self.rows()[-1]["seq"], 100)

    def test_a_link_instead_of_the_checkpoint_is_not_followed(self) -> None:
        self.fill()
        victim = Path(self.root, "victim")
        victim.write_text("keep me")
        os.remove(self.head_path)
        os.symlink(victim, self.head_path)
        self.restart()
        self.assertEqual(victim.read_text(), "keep me")

    def test_a_torn_write_leaves_the_older_one(self) -> None:
        file = CheckpointFile(self.head_path)
        for seq in (1, 2, 3):
            self.assertTrue(file.write(Checkpoint(seq, "a" * 64)))
        self.assertEqual(CheckpointFile(self.head_path).read()[0].seq, 3)
        raw = bytearray(Path(self.head_path).read_bytes())
        raw[4096 + 100 : 4096 + 512] = b"\0" * 412
        Path(self.head_path).write_bytes(raw)
        self.assertEqual(CheckpointFile(self.head_path).read()[0].seq, 2)
        # and the next write does not touch the good one
        file = CheckpointFile(self.head_path)
        file.read()
        file.write(Checkpoint(4, "a" * 64))
        self.assertIn(b'"seq":2,', Path(self.head_path).read_bytes())

    def test_a_file_swapped_while_running_is_found(self) -> None:
        self.fill()
        copy = self.copy()
        log = self.make()
        for _ in range(5):
            log.append(strict())
        self.put_back(copy)
        # nobody writes, the upkeep notices it
        log._keep_checkpoint()
        self.wait_for(lambda: self.rows("log.integrity_failed"))
        (loss,) = self.rows("log.integrity_failed")
        self.assertEqual(loss["details"]["reason"], "rolled_back")
        log.append(strict())
        self.assertEqual(self.rows()[-1]["action"], "video.delete")
        self.assert_intact()

    def test_a_log_removed_while_running_is_replaced(self) -> None:
        log = self.make()
        for _ in range(5):
            log.append(strict())
        shutil.rmtree(os.path.dirname(self.db_path))
        # without the check SQLite would write into the removed file
        stored = log.append(strict())
        self.assertEqual(self.rows()[-1]["seq"], stored.seq)
        self.assertTrue(self.rows("log.integrity_failed"))

    def test_entries_in_memory_at_a_crash_are_counted(self) -> None:
        self.fill()
        log = self.make()
        log.append(entry("system.start", actor_kind="system", via="system"))
        lock = self.lock_from_outside()
        for _ in range(7):
            log.append(entry())
        self.wait_for(lambda: log.health().outage_since_ms is not None)
        log._keep_checkpoint()
        # a crash: nothing of this process is written any more
        with mock.patch.object(log, "_write", side_effect=ActionLogWriteError("dead")):
            with mock.patch.object(log, "_write_checkpoint"):
                log.close()
        lock.execute("ROLLBACK")

        self.restart()
        (gap,) = self.rows("log.gap")
        self.assertEqual(gap["result"], "error")
        self.assertEqual(gap["details"]["reason"], "stopped_during_outage")
        self.assertEqual(gap["details"]["lost"], 7)
        self.assertFalse(gap["details"]["lost_is_exact"])
        self.assertEqual(self.events, [("action_log_entries_lost", {"count": 7})])
        self.restart()
        self.assertEqual(len(self.rows("log.gap")), 1)

    def test_stop_during_an_outage_keeps_the_count_over_failed_starts(self) -> None:
        self.fill()
        for count in (3, 4):
            folder = os.path.dirname(self.db_path)
            os.rename(folder, folder + ".away")
            Path(folder).write_text("no folder")
            log = self.make()
            for _ in range(count):
                log.append(entry())
            log.close()
            os.remove(folder)
            os.rename(folder + ".away", folder)
        self.assertEqual(self.restart(), [])
        (gap,) = self.rows("log.gap")
        self.assertEqual(gap["details"]["lost"], 7)
        self.assertTrue(gap["details"]["lost_is_exact"])


CRASH = """
import os, signal, sys, time
from unittest import mock
sys.path.insert(0, {root!r})
from frigate.action_log import NewActionLogEntry, storage
from frigate.action_log import checkpoint, reserve, service
from frigate.action_log.service import ActionLogService

def die(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

def after(function):
    def run(*args, **kwargs):
        function(*args, **kwargs)
        die()
    return run

db, head, step = sys.argv[1:]
log = ActionLogService(db, head, reserve=reserve.Reserve(
    os.path.join(os.path.dirname(db), "reserve.bin"), 4000, 1000, 0))
targets = {{
    "opening": (service.ActionLogService, "_opening_entries", die),
    "before_store": (storage.ActionLog, "_store", die),
    "in_transaction": (storage, "_insert_entry", after(storage._insert_entry)),
    "after_store": (storage.ActionLog, "_store", after(storage.ActionLog._store)),
    "checkpoint": (checkpoint.os, "fsync", die),
    "new_log": (storage._LogFile, "_build", after(storage._LogFile._build)),
    "new_log_renamed": (storage, "_sync_folder", die),
    "reserve": (reserve.os, "urandom", die),
}}
entry = NewActionLogEntry(ts_ms=1, actor_kind="user", actor="a", role="admin",
    via="web", action="video.delete", phase="start", result="ok")
if step in ("opening", "new_log", "new_log_renamed"):
    mock.patch.object(*targets[step]).start()
log.begin()
if step not in ("opening", "new_log", "new_log_renamed"):
    for _ in range(3):
        print(log.append(entry).seq, flush=True)
    mock.patch.object(*targets[step]).start()
if step == "checkpoint":
    log._write_checkpoint()
if step == "reserve":
    log._reserve.grow()
log.append(entry)
time.sleep(5)
"""


class TestKill(ServiceTestCase):
    def test_kill_at_each_step(self) -> None:
        root = str(Path(service_module.__file__).parents[2])
        for step in (
            "opening",
            "before_store",
            "in_transaction",
            "after_store",
            "checkpoint",
            "new_log",
            "new_log_renamed",
            "reserve",
        ):
            for existing in (True, False):
                with self.subTest(step=step, existing=existing):
                    shutil.rmtree(os.path.dirname(self.db_path), True)
                    Path(self.head_path).unlink(missing_ok=True)
                    if existing and not step.startswith("new_log"):
                        log = self.make()
                        log.append(strict())
                        log.close()
                    process = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            CRASH.format(root=root),
                            self.db_path,
                            self.head_path,
                            step,
                        ],
                        capture_output=True,
                        text=True,
                        cwd=root,
                        timeout=60,
                    )
                    self.assertEqual(
                        process.returncode, -signal.SIGKILL, process.stderr[-2000:]
                    )
                    log = self.make()
                    self.assertTrue(log.available)
                    log.append(strict("event.delete"))
                    log.close()
                    self.assert_intact()
                    stored = {row["seq"] for row in self.rows("video.delete")}
                    self.assertLessEqual(
                        {int(line) for line in process.stdout.split()}, stored
                    )
                    # a kill alone never looks like an attack
                    self.assertEqual(self.rows("log.integrity_failed"), [])
                    self.assertNotIn(
                        "missing",
                        [r["details"]["reason"] for r in self.rows("log.checkpoint")],
                    )


class TestDailyCheck(ServiceTestCase):
    def at(self, text: str) -> datetime:
        return datetime.fromisoformat(text).replace(tzinfo=ASHGABAT)

    def last(self, log: ActionLogService, text: str, status: str = "intact") -> None:
        log.checker._last = CheckResult(
            status, int(self.at(text).timestamp() * 1000), 1
        )

    def test_due_once_a_day_after_three(self) -> None:
        log = self.make(timezone=lambda: ASHGABAT)
        self.assertFalse(log._check_is_due(self.at("2026-12-30T02:59")))
        self.assertTrue(log._check_is_due(self.at("2026-12-30T03:00")))
        # the system was off at three
        self.assertTrue(log._check_is_due(self.at("2026-12-30T17:00")))
        self.last(log, "2026-12-30T03:00")
        self.assertFalse(log._check_is_due(self.at("2026-12-30T23:59")))
        self.assertFalse(log._check_is_due(self.at("2026-12-31T02:59")))
        self.assertTrue(log._check_is_due(self.at("2026-12-31T03:00")))
        self.last(log, "2026-12-31T03:01", "error")
        self.assertTrue(log._check_is_due(self.at("2026-12-31T04:30")))

    def test_wrong_clock_does_not_stop_the_checks(self) -> None:
        log = self.make(timezone=lambda: ASHGABAT)
        self.last(log, "2038-01-01T03:00")
        self.assertTrue(log._check_is_due(self.at("2026-12-30T03:00")))

    def test_result_is_recorded_and_survives_a_restart(self) -> None:
        log = self.make(timezone=lambda: ASHGABAT)
        log.append(strict())
        with (
            mock.patch.object(service_module, "CHECK_START_DELAY_SECONDS", 0),
            mock.patch.object(service_module, "CHECK_HOUR", 0),
        ):
            log._keep_check()
            self.wait_for(lambda: self.rows("log.check"), 30)
            log._keep_check()
        log.close()
        (row,) = self.rows("log.check")
        self.assertEqual((row["result"], row["details"]["status"]), ("ok", "intact"))
        again = self.make()
        self.assertEqual(
            again.checker.state()[1].checked_ms,
            row["details"]["checked_ms"],
        )

    def test_tampering_is_recorded_and_shown(self) -> None:
        log = self.make()
        log.append(strict())
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP TRIGGER action_log_refuse_update")
        conn.execute("UPDATE action_log SET actor = 'other' WHERE seq = 2")
        conn.commit()
        conn.close()
        log.checker.start(self.db_path)
        self.wait_for(lambda: self.rows("log.check"), 30)
        self.assertEqual(self.rows("log.check")[0]["result"], "error")
        self.wait_for(lambda: log._events)
        self.assertEqual(log._events, [("action_log_changed", {"reason": "tampered"})])


class TestNotices(ServiceTestCase):
    def test_warning_appears_and_goes_away(self) -> None:
        log = self.make()
        log.append(entry("auth.login"))
        while not log._reserve.grow():
            pass
        with (
            mock.patch("frigate.notices.raise_notice") as raised,
            mock.patch("frigate.notices.resolve_notice") as resolved,
            mock.patch.object(service_module, "NOTICE_AFTER_SECONDS", 0),
        ):
            log._keep_notices()
            raised.assert_not_called()
            # notices of the last run are cleared once
            self.assertEqual(resolved.call_count, 2)
            log._keep_notices()
            self.assertEqual(resolved.call_count, 2)

            log._notice_time = float("-inf")
            lock = self.lock_from_outside()
            log.append(entry())
            self.wait_for(lambda: log.health().outage_since_ms is not None)
            log._keep_notices()
            log._keep_notices()
            raised.assert_called_once_with(
                "action_log_not_writing", params={"cause": "locked"}
            )
            lock.execute("ROLLBACK")
            self.wait_for(lambda: log.health().outage_since_ms is None)
            log._keep_notices()
            self.assertEqual(resolved.call_args.args, ("action_log_not_writing",))

    def test_every_kind_is_known_and_has_texts(self) -> None:
        from frigate.notices.types import NOTICE_KINDS

        kinds = [kind for kind in NOTICE_KINDS if kind.startswith("action_log_")]
        self.assertEqual(len(kinds), 5)
        locales = Path(service_module.__file__).parents[2] / "web/public/locales"
        for language in ("en", "ru", "tk"):
            texts = json.loads(
                (locales / language / "views/system.json").read_text("utf-8")
            )["health"]["notices"]["kinds"]
            for kind in kinds:
                self.assertTrue(texts[kind])


class TestOwnership(ServiceTestCase):
    @unittest.skipUnless(os.geteuid() == 0, "needs root")
    def test_folder_belongs_to_the_runtime_user_after_a_root_start(self) -> None:
        outside = Path(self.root, "outside")
        outside.write_text("root only")
        ids = mock.Mock(return_value=(1234, 1235))
        with (
            mock.patch.object(service_module, "get_runtime_ids", ids),
            mock.patch("frigate.action_log.checkpoint.get_runtime_ids", ids),
        ):
            log = self.make()
            log.append(strict())
            os.symlink(outside, os.path.join(os.path.dirname(self.db_path), "link"))
            log._keep_reserve()
        folder = Path(self.db_path).parent
        for path in (Path(self.head_path), folder, *folder.iterdir()):
            stat = path.lstat()
            self.assertEqual((stat.st_uid, stat.st_gid), (1234, 1235), path)
        # a planted link does not hand over other files
        self.assertEqual(outside.stat().st_uid, 0)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)


class TestCameraNames(ServiceTestCase):
    def test_every_way_in_adds_the_name_of_the_moment(self) -> None:
        names = {"cam_1": "Ворота", "cam_2": None}
        log = self.make(camera_name=names.get)
        log.append(strict(camera="cam_1"))
        names["cam_1"] = "Касса"
        log.append(entry(camera="cam_1", details={"kind": "mse"}))
        asyncio.run(log.append_async(entry(camera="cam_1")))
        log.append_batch([entry(camera="cam_2"), entry(camera="gone"), entry()])
        log.append(strict(details={"cameras": ["cam_1", "cam_2"]}))
        # what the caller knows better stays
        log.append(entry(camera="cam_1", details={"camera_name": "Двор"}))
        log.close()

        found = [
            json.loads(row[0]) if row[0] else None
            for row in sqlite3.connect(self.db_path).execute(
                "SELECT details FROM action_log WHERE actor = 'aman' ORDER BY seq"
            )
        ]
        self.assertEqual(
            found,
            [
                {"camera_name": "Ворота"},
                {"camera_name": "Касса", "kind": "mse"},
                {"camera_name": "Касса"},
                None,
                None,
                None,
                {"cameras": ["cam_1", "cam_2"], "camera_names": {"cam_1": "Касса"}},
                {"camera_name": "Двор"},
            ],
        )

    def stored(self, names: dict[str, str], new: NewActionLogEntry) -> tuple:
        """The details the log keeps for an entry, and as the stored text."""
        log = self.make(camera_name=names.get)
        log.append(new)
        log.close()
        ((text,),) = sqlite3.connect(self.db_path).execute(
            "SELECT details FROM action_log WHERE actor = 'aman'"
        )
        return json.loads(text), text

    def test_an_address_as_name_costs_only_the_name(self) -> None:
        names = {
            "cam_1": "rtsp://admin:pw12345@10.0.0.9/1",
            "cam_2": "Ворота",
            # the sign the check looks for stands behind the cut
            "cam_3": f"rtsp://admin:pw12345{'x' * 100}@10.0.0.9/1",
            "cam_4": "admin:pw12345@10.0.0.9",
            "cam_5": "RTSPS://10.0.0.9/1",
            "cam_6": "Двор 10.0.0.9",
        }
        details, text = self.stored(
            names, strict(details={"cameras": list(names), "deleted": 7})
        )
        self.assertEqual(details["cameras"], list(names))
        self.assertEqual(details["deleted"], 7)
        self.assertEqual(
            details["camera_names"],
            {camera: "[removed]" for camera in names} | {"cam_2": "Ворота"},
        )
        for secret in ("pw12345", "10.0.0.9", "://"):
            self.assertNotIn(secret, text)

    def test_an_address_as_name_keeps_the_changed_fields(self) -> None:
        details, _ = self.stored(
            {"cam_1": "rtsp://admin:pw12345@10.0.0.9/1"},
            strict(camera="cam_1", details={"fields": ["detect.fps"]}),
        )
        self.assertEqual(
            details, {"camera_name": "[removed]", "fields": ["detect.fps"]}
        )

    def test_a_name_that_looks_like_a_secret_only_in_its_place_is_left_out(
        self,
    ) -> None:
        # both are harmless, the stored text with one after the other is not
        known = {"address": "http://shop", "deleted": 7}
        details, _ = self.stored(
            {"cam_1": "gate@home"}, strict(camera="cam_1", details=known)
        )
        self.assertEqual(details, known)

    def test_long_names_do_not_push_out_anything_else(self) -> None:
        cameras = [f"cam_{number}" for number in range(8)]
        details, text = self.stored(
            {camera: "Ж" * 100 for camera in cameras},
            strict(details={"cameras": cameras, "deleted": 7}),
        )
        self.assertEqual(details["cameras"], cameras)
        self.assertEqual(details["deleted"], 7)
        # as many names as fit, the first ones
        self.assertEqual(list(details["camera_names"]), cameras[:6])
        self.assertLessEqual(len(text), 4096)

    def test_details_that_are_full_already_get_no_name(self) -> None:
        full = {"fields": ["x" * 4000], "note": "y" * 60}
        details, _ = self.stored(
            {"cam_1": "Ворота"}, strict(camera="cam_1", details=full)
        )
        self.assertEqual(details, full)


if __name__ == "__main__":
    unittest.main()
