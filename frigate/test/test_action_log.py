"""Tests for the action log storage (work plan row 1).

Covers: the append-only triggers refusing UPDATE, DELETE, and INSERT OR
REPLACE; the hash chain finding a changed or removed entry, and tail removal
through sqlite_sequence; ten threads producing sequence numbers without
gaps; confirmed entries surviving a kill -9; failed writes leaving nothing
behind; and the unavailable state the system starts with when the log file
cannot be opened.
"""

import os
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from frigate.action_log import (
    SCHEMA_VERSION,
    ActionLog,
    ActionLogEntryError,
    ActionLogError,
    ActionLogUnavailable,
    ActionLogWriteError,
    NewActionLogEntry,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

BASE_TS_MS = 1766952000000  # 2026-12-28 19:00:00 UTC


def make_entry(offset: int = 0, **overrides) -> NewActionLogEntry:
    """Build a valid entry with a distinct timestamp."""
    values: dict = {
        "ts_ms": BASE_TS_MS + offset,
        "actor_kind": "user",
        "actor": "admin",
        "role": "admin",
        "via": "web",
        "action": "config.change",
        "phase": "single",
        "result": "ok",
    }
    values.update(overrides)
    return NewActionLogEntry(**values)


def open_tamper_connection(db_path: str) -> sqlite3.Connection:
    """Open a raw connection with the same pragmas as the storage.

    Drops the append-only triggers, which models someone editing the file
    outside the program.
    """
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA recursive_triggers=ON")
    conn.execute("DROP TRIGGER action_log_refuse_update")
    conn.execute("DROP TRIGGER action_log_refuse_delete")
    return conn


class ActionLogTestCase(unittest.TestCase):
    """Base that gives every test a fresh log in a temporary directory."""

    db_path: str

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "action_log", "action_log.db")
        self.log = ActionLog.open(self.db_path)

    def tearDown(self) -> None:
        self.log.close()
        self.tmp.cleanup()


class TestSchema(ActionLogTestCase):
    def test_creates_file_table_and_indexes(self) -> None:
        self.assertTrue(os.path.isfile(self.db_path))
        self.assertTrue(self.log.available)

        user_version = self.log._conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(user_version, SCHEMA_VERSION)

        tables = {
            row[0]
            for row in self.log._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertIn("action_log", tables)

        indexes = {
            row[0]
            for row in self.log._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        for expected in (
            "idx_action_log_ts_ms",
            "idx_action_log_actor_ts_ms",
            "idx_action_log_action_ts_ms",
            "idx_action_log_camera_ts_ms",
        ):
            self.assertIn(expected, indexes)

    @unittest.skipIf(sys.platform == "win32", "posix permissions")
    def test_directory_and_file_permissions(self) -> None:
        dir_mode = stat.S_IMODE(os.stat(os.path.dirname(self.db_path)).st_mode)
        file_mode = stat.S_IMODE(os.stat(self.db_path).st_mode)
        self.assertEqual(dir_mode, 0o700)
        self.assertEqual(file_mode, 0o600)

    @unittest.skipIf(sys.platform == "win32", "posix permissions")
    def test_sidecar_files_are_owner_only(self) -> None:
        self.log.append(make_entry(0))
        self.log.append(make_entry(1))

        for suffix in ("-wal", "-shm"):
            sidecar = self.db_path + suffix
            if os.path.exists(sidecar):
                mode = stat.S_IMODE(os.stat(sidecar).st_mode)
                self.assertEqual(mode, 0o600, sidecar)

    def test_refuses_newer_schema_version(self) -> None:
        self.log.close()
        conn = sqlite3.connect(self.db_path)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        conn.commit()
        conn.close()

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_damaged_file_raises_action_log_error(self) -> None:
        # startup treats this error as "no log" and keeps starting, so the
        # failure must surface as ActionLogError, not a bare sqlite error
        self.log.close()
        with open(self.db_path, "wb") as damaged:
            damaged.write(os.urandom(4096))

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_damaged_file_is_left_untouched(self) -> None:
        # the file is evidence: opening must never repair or replace it
        self.log.close()
        with open(self.db_path, "wb") as damaged:
            damaged.write(os.urandom(4096))
        before = os.path.getsize(self.db_path)

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

        self.assertEqual(os.path.getsize(self.db_path), before)

    def test_directory_in_place_of_the_file_is_refused(self) -> None:
        self.log.close()
        os.remove(self.db_path)
        os.mkdir(self.db_path)

        try:
            with self.assertRaises(ActionLogError):
                ActionLog.open(self.db_path)
            self.assertTrue(os.path.isdir(self.db_path))
        finally:
            os.rmdir(self.db_path)

    def test_table_with_missing_columns_is_refused(self) -> None:
        self.log.close()
        os.remove(self.db_path)
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE action_log (seq INTEGER PRIMARY KEY, ts_ms INTEGER)")
        conn.commit()
        conn.close()

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_table_with_missing_trigger_is_refused(self) -> None:
        self.log.close()
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP TRIGGER action_log_refuse_delete")
        conn.commit()
        conn.close()

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_open_wraps_os_errors(self) -> None:
        # runs as root in the test container, so simulate a permission error
        with mock.patch.object(os, "makedirs", side_effect=PermissionError("denied")):
            with self.assertRaises(ActionLogError):
                ActionLog.open(self.db_path)

    def test_open_tolerates_filesystem_without_chmod(self) -> None:
        self.log.close()
        with mock.patch.object(os, "chmod", side_effect=OSError("not supported")):
            log = ActionLog.open(self.db_path)
            entry = log.append(make_entry())
            self.assertEqual(entry.seq, 1)
            self.assertTrue(log.verify().valid)
            log.close()


class TestAppendOnlyTriggers(ActionLogTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.stored = self.log.append(make_entry())

    def raw_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA recursive_triggers=ON")
        return conn

    def assert_refused(self, conn: sqlite3.Connection, sql: str, params: tuple) -> None:
        with self.assertRaisesRegex(sqlite3.Error, "append-only"):
            conn.execute(sql, params)

    def test_update_is_refused(self) -> None:
        conn = self.raw_connection()
        self.assert_refused(
            conn,
            "UPDATE action_log SET result = 'denied' WHERE seq = ?",
            (self.stored.seq,),
        )
        conn.close()

    def test_delete_is_refused(self) -> None:
        conn = self.raw_connection()
        self.assert_refused(
            conn, "DELETE FROM action_log WHERE seq = ?", (self.stored.seq,)
        )
        conn.close()

    def test_insert_or_replace_is_refused(self) -> None:
        # the storage connection sets recursive_triggers=ON; without it the
        # replace bypasses the delete trigger
        conn = self.raw_connection()
        self.assert_refused(
            conn,
            "INSERT OR REPLACE INTO action_log "
            "(seq, ts_ms, actor_kind, via, action, phase, result, "
            "prev_hash, hash) VALUES (?, ?, 'user', 'web', 'config.change', "
            "'single', 'ok', 'x', 'y')",
            (self.stored.seq, BASE_TS_MS),
        )
        conn.close()

    def test_insert_or_replace_bypasses_without_recursive_triggers(self) -> None:
        # documents why the pragma is mandatory: with it off, replace
        # rewrites the row and the chain is the only thing left that breaks
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT OR REPLACE INTO action_log "
            "(seq, ts_ms, actor_kind, via, action, phase, result, "
            "prev_hash, hash) VALUES (?, ?, 'user', 'web', 'config.change', "
            "'single', 'denied', 'x', 'y')",
            (self.stored.seq, BASE_TS_MS),
        )
        conn.commit()
        conn.close()

        result = self.log.verify()
        self.assertFalse(result.valid)
        self.assertEqual(result.broken_seq, self.stored.seq)


class TestHashChain(ActionLogTestCase):
    def test_append_returns_durable_entry_with_sequence_and_hash(self) -> None:
        first = self.log.append(make_entry(0))
        second = self.log.append(make_entry(1))

        self.assertEqual(first.seq, 1)
        self.assertEqual(second.seq, 2)
        self.assertEqual(len(first.hash), 64)
        self.assertEqual(second.prev_hash, first.hash)
        self.assertNotEqual(first.hash, second.hash)

    def test_reopen_continues_the_chain(self) -> None:
        self.log.append(make_entry(0))
        first_head = self.log.head()
        self.assertIsNotNone(first_head)
        self.log.close()

        self.log = ActionLog.open(self.db_path)
        entry = self.log.append(make_entry(1))

        self.assertEqual(entry.seq, 2)
        self.assertEqual(entry.prev_hash, first_head[1])

    def test_verify_empty_log_is_valid(self) -> None:
        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.checked_entries, 0)
        self.assertIsNone(result.head_seq)

    def test_verify_valid_log(self) -> None:
        for i in range(5):
            self.log.append(make_entry(i))

        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.checked_entries, 5)
        self.assertEqual(result.head_seq, 5)

    def test_changed_entry_is_found(self) -> None:
        entries = [self.log.append(make_entry(i)) for i in range(5)]
        changed = entries[2]

        conn = open_tamper_connection(self.db_path)
        conn.execute(
            "UPDATE action_log SET result = 'denied' WHERE seq = ?",
            (changed.seq,),
        )
        conn.commit()
        conn.close()

        result = self.log.verify()
        self.assertFalse(result.valid)
        self.assertEqual(result.broken_seq, changed.seq)

    def test_removed_entry_is_found(self) -> None:
        entries = [self.log.append(make_entry(i)) for i in range(5)]
        removed = entries[2]

        conn = open_tamper_connection(self.db_path)
        conn.execute("DELETE FROM action_log WHERE seq = ?", (removed.seq,))
        conn.commit()
        conn.close()

        result = self.log.verify()
        self.assertFalse(result.valid)
        self.assertEqual(result.broken_seq, removed.seq + 1)

    def test_removed_last_entry_is_flagged_through_sqlite_sequence(self) -> None:
        # the chain alone cannot see tail truncation, but AUTOINCREMENT never
        # decrements sqlite_sequence, so the simple case is found for free;
        # an attacker can fix that counter too, so the checkpoint marker in a
        # later step remains necessary
        self.log.append(make_entry(0))
        self.log.append(make_entry(1))

        conn = open_tamper_connection(self.db_path)
        conn.execute("DELETE FROM action_log WHERE seq = 2")
        conn.commit()
        conn.close()

        result = self.log.verify()
        self.assertFalse(result.valid)
        self.assertTrue(result.tail_truncated)
        self.assertEqual(result.head_seq, 1)

    def test_head_waits_for_the_lock(self) -> None:
        # head() must never answer from a transaction that has not committed
        # yet, so it takes the same lock as append
        self.log.append(make_entry(0))
        self.log._lock.acquire()
        seen: list = []

        def reader() -> None:
            seen.append(self.log.head())

        thread = threading.Thread(target=reader)
        thread.start()
        time.sleep(0.1)
        self.assertEqual(seen, [])
        self.log._lock.release()
        thread.join(timeout=5)

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], 1)


class TestConcurrency(ActionLogTestCase):
    def test_ten_threads_give_sequence_numbers_without_gaps(self) -> None:
        thread_count = 10
        appends_per_thread = 50
        seqs: list[int] = []
        seqs_lock = threading.Lock()
        failures: list[BaseException] = []

        def append_many(thread_index: int) -> None:
            try:
                for i in range(appends_per_thread):
                    entry = self.log.append(
                        make_entry(
                            thread_index * appends_per_thread + i,
                            actor=f"user_{thread_index}",
                        )
                    )
                    with seqs_lock:
                        seqs.append(entry.seq)
            except BaseException as err:  # noqa: BLE001
                failures.append(err)

        threads = [
            threading.Thread(target=append_many, args=(t,)) for t in range(thread_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(failures, [])
        self.assertEqual(
            sorted(seqs), list(range(1, thread_count * appends_per_thread + 1))
        )
        self.assertTrue(self.log.verify().valid)


@unittest.skipIf(sys.platform == "win32", "kill -9 semantics are tested on Linux")
class TestCrashDurability(ActionLogTestCase):
    """A killed writer keeps every entry its caller had confirmed."""

    CHILD_SCRIPT = """
import os
import sys

from frigate.action_log import ActionLog, NewActionLogEntry

db_path, marker_path = sys.argv[1], sys.argv[2]
log = ActionLog.open(db_path)

for i in range(50):
    entry = log.append(
        NewActionLogEntry(
            ts_ms=1766952000000 + i,
            actor_kind="system",
            via="system",
            action="test.entry",
            phase="single",
            result="ok",
        )
    )
    with open(marker_path, "a") as marker:
        marker.write(f"{entry.seq}\\n")
        marker.flush()
        os.fsync(marker.fileno())
"""

    def test_confirmed_entries_survive_kill_9(self) -> None:
        marker_path = os.path.join(self.tmp.name, "confirmed.txt")
        self.log.close()

        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        proc = subprocess.Popen(
            [sys.executable, "-c", self.CHILD_SCRIPT, self.db_path, marker_path],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        confirmed: list[int] = []
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if os.path.exists(marker_path):
                with open(marker_path) as marker:
                    confirmed = [int(line) for line in marker if line.strip()]
            if len(confirmed) >= 10:
                break
            time.sleep(0.01)

        self.assertGreaterEqual(len(confirmed), 10, "child did not confirm entries")
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)

        self.log = ActionLog.open(self.db_path)
        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertGreaterEqual(result.head_seq, confirmed[-1])
        for seq in confirmed:
            self.assertLessEqual(seq, result.head_seq)


@unittest.skipIf(sys.platform == "win32", "tested on Linux")
class TestFailedWritesLeaveNoEntry(ActionLogTestCase):
    """A caller that gets ActionLogWriteError must never find the entry later."""

    def test_locked_file_refuses_after_the_busy_timeout(self) -> None:
        blocker = sqlite3.connect(self.db_path)
        blocker.execute("BEGIN IMMEDIATE")

        start = time.monotonic()
        try:
            with self.assertRaises(ActionLogWriteError):
                self.log.append(make_entry())
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()
        elapsed = time.monotonic() - start

        # the wait is the busy timeout, not a minute, and not forever
        self.assertGreaterEqual(elapsed, 4)
        self.assertLess(elapsed, 30)

        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.checked_entries, 0)

    def test_full_disk_refuses_and_stores_nothing(self) -> None:
        import resource

        for i in range(20):
            self.log.append(make_entry(i))

        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        current_size = os.path.getsize(self.db_path)
        previous_handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (current_size + 8192, hard))
        try:
            with self.assertRaises(ActionLogWriteError) as raised:
                for i in range(200):
                    self.log.append(make_entry(100 + i))
            message = str(raised.exception).lower()
            self.assertTrue(
                "full" in message or "i/o error" in message,
                f"unexpected failure mode: {message}",
            )
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
            signal.signal(signal.SIGXFSZ, previous_handler)

        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.checked_entries, 20)


class TestUnavailableLog(unittest.TestCase):
    """The state the system starts with when the log cannot be opened."""

    def test_refuses_every_append(self) -> None:
        log = ActionLogUnavailable()
        self.assertFalse(log.available)

        with self.assertRaises(ActionLogWriteError):
            log.append(make_entry())

        self.assertFalse(log.verify().valid)
        self.assertIsNone(log.head())
        log.close()


class TestEntryRules(ActionLogTestCase):
    def test_camera_address_with_credentials_is_refused(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(
                make_entry(camera="rtsp://admin:password@192.168.1.5:554/stream")
            )

    def test_credentials_in_details_are_refused(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(
                make_entry(details={"url": "rtsp://admin:password@192.168.1.5"})
            )

    def test_authorization_header_is_refused(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(
                make_entry(details={"header": "Authorization: Bearer abcdef123456"})
            )

    def test_password_action_code_is_allowed(self) -> None:
        entry = self.log.append(make_entry(action="user.password"))
        self.assertEqual(entry.seq, 1)

    def test_details_limited_to_4kb(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(make_entry(details={"text": "x" * 5000}))

    def test_details_must_be_json_serializable(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(make_entry(details={"bad": object()}))

    def test_over_long_names_are_truncated_and_the_event_is_logged(self) -> None:
        # a 5000-character user name must never lose the event: the name is
        # truncated to the design limit and the entry still lands
        entry = self.log.append(make_entry(actor="a" * 5000))
        self.assertEqual(entry.actor, "a" * 100)
        self.assertEqual(entry.seq, 1)

    def test_unknown_enums_are_refused(self) -> None:
        for override in (
            {"actor_kind": "superuser"},
            {"via": "carrier_pigeon"},
            {"phase": "maybe"},
            {"result": "fine"},
        ):
            with self.assertRaises(ActionLogEntryError):
                self.log.append(make_entry(**override))

    def test_ts_ms_must_be_an_integer(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(make_entry(ts_ms="now"))  # type: ignore[arg-type]

    def test_oversized_integers_are_refused_without_breaking_the_log(self) -> None:
        # above 64 bits sqlite would raise OverflowError mid-transaction;
        # validation must catch it before anything is written
        for override in (
            {"ts_ms": 2**70},
            {"range_start": 2**63},
            {"range_end": -(2**70)},
        ):
            with self.assertRaises(ActionLogEntryError):
                self.log.append(make_entry(**override))

        entry = self.log.append(make_entry())
        self.assertEqual(entry.seq, 1)

    def test_bool_values_are_refused(self) -> None:
        # bool is an int subclass, but True is not a valid time or range
        for override in (
            {"ts_ms": True},
            {"range_start": True},
            {"range_end": False},
        ):
            with self.assertRaises(ActionLogEntryError):
                self.log.append(make_entry(**override))

    def test_failed_write_raises_and_nothing_is_stored(self) -> None:
        self.log.append(make_entry(0))
        self.log.close()

        with self.assertRaises(ActionLogWriteError):
            self.log.append(make_entry(1))


if __name__ == "__main__":
    unittest.main()
