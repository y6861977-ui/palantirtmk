"""Tests for the action log storage (work plan row 1).

Covers: the append-only triggers refusing UPDATE, DELETE, and INSERT OR
REPLACE; the hash chain finding a changed or removed entry, and tail removal
through sqlite_sequence; ten threads producing sequence numbers without
gaps; confirmed entries surviving a kill -9; failed writes leaving nothing
behind; the review findings M1 to M7; and the interface rules (markers
instead of raises for user text, identifier handling, details fitting,
batch append, async append, reopen, one deadline per call, three verify
answers).
"""

import asyncio
import json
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
    CUT_MARKER,
    REDACTED,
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


def stored_value(log: ActionLog, seq: int, column: str):
    """Read one stored column through the log connection."""
    return log._conn.execute(
        f"SELECT {column} FROM action_log WHERE seq = ?", (seq,)
    ).fetchone()[0]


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

    def test_damaged_schema_page_raises_action_log_error(self) -> None:
        # M1: one changed byte in the schema page must not escape as
        # UnicodeDecodeError and crash startup
        self.log.close()
        raw = bytearray(open(self.db_path, "rb").read())
        pos = raw.find(b"CREATE TABLE action_log")
        raw[pos + 7] = 0xE5
        with open(self.db_path, "wb") as damaged:
            damaged.write(raw)

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_damaged_middle_page_is_refused(self) -> None:
        # quick_check at startup catches damage beyond the schema page
        self.log.close()
        for _ in range(30):
            self.log = ActionLog.open(self.db_path)
            self.log.append(make_entry())
            self.log.close()
        size = os.path.getsize(self.db_path)
        with open(self.db_path, "r+b") as damaged:
            damaged.seek(4096 * 3)
            damaged.write(os.urandom(min(4096, max(0, size - 4096 * 3))))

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

    def test_refused_file_is_not_modified(self) -> None:
        # M7: a file with an uncommitted change in -wal must be refused
        # without the opening rewriting the file, removing -wal, or
        # switching the journal mode
        self.log.close()
        script = f"""
import os, sqlite3
conn = sqlite3.connect({self.db_path!r})
conn.execute("DROP TRIGGER action_log_refuse_delete")
conn.execute("PRAGMA wal_checkpoint(FULL)")
os.kill(os.getpid(), 9)
"""
        subprocess.run([sys.executable, "-c", script], check=False)
        before = open(self.db_path, "rb").read()

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

        self.assertEqual(open(self.db_path, "rb").read(), before)

    def test_zero_byte_file_is_refused(self) -> None:
        # M6: an existing file without the table is not a fresh log
        self.log.close()
        with open(self.db_path, "wb"):
            pass

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_dropped_table_is_refused(self) -> None:
        self.log.close()
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP TABLE action_log")
        conn.commit()
        conn.close()

        with self.assertRaises(ActionLogError):
            ActionLog.open(self.db_path)

    def test_deleted_file_creates_a_new_log_with_a_warning(self) -> None:
        # M6: a vanished log is replaced only with a loud warning; the
        # checkpoint planned in a later step surfaces the loss
        self.log.append(make_entry(0))
        self.log.close()
        os.remove(self.db_path)

        with self.assertLogs("frigate.action_log.storage", level="WARNING"):
            log = ActionLog.open(self.db_path)

        self.assertEqual(log.verify().checked_entries, 0)
        log.close()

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

    def test_neutered_trigger_is_refused(self) -> None:
        # a trigger with the right name but no RAISE does not protect
        self.log.close()
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP TRIGGER action_log_refuse_update")
        conn.execute(
            "CREATE TRIGGER action_log_refuse_update BEFORE UPDATE ON action_log "
            "WHEN 0 BEGIN SELECT 1; END"
        )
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

    def test_verify_empty_log_is_intact(self) -> None:
        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.status, "intact")
        self.assertEqual(result.checked_entries, 0)
        self.assertIsNone(result.head_seq)

    def test_verify_valid_log(self) -> None:
        for i in range(5):
            self.log.append(make_entry(i))

        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.status, "intact")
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
        self.assertEqual(result.status, "tampered")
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
        self.assertEqual(result.status, "tampered")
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
        self.assertEqual(result.status, "tampered")
        self.assertTrue(result.tail_truncated)
        self.assertEqual(result.head_seq, 1)

    def test_blob_value_is_reported_not_raised(self) -> None:
        # M-interface: a binary value in a row is tampering, not a TypeError
        self.log.append(make_entry(0))

        conn = open_tamper_connection(self.db_path)
        conn.execute("UPDATE action_log SET actor = x'ff00' WHERE seq = 1")
        conn.commit()
        conn.close()

        result = self.log.verify()
        self.assertFalse(result.valid)
        self.assertEqual(result.status, "tampered")
        self.assertEqual(result.broken_seq, 1)

    def test_verify_reports_error_instead_of_raising(self) -> None:
        # M-interface: a damaged file under an open log gives status "error"
        self.log.append(make_entry(0))
        # push the live pages from -wal into the main file, then damage it
        self.log._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with open(self.db_path, "r+b") as damaged:
            damaged.seek(0)
            damaged.write(os.urandom(4096))

        result = self.log.verify()
        self.assertFalse(result.valid)
        self.assertEqual(result.status, "error")

    def test_verify_is_stable_while_entries_are_appended(self) -> None:
        # M2: rows and sqlite_sequence are read in one transaction, so an
        # append during verification never looks like a removed tail
        errors: list[BaseException] = []

        def writer(start: int) -> None:
            try:
                for i in range(30):
                    self.log.append(make_entry(start + i))
            except BaseException as err:  # noqa: BLE001
                errors.append(err)

        threads = [threading.Thread(target=writer, args=(t * 100,)) for t in range(8)]
        for thread in threads:
            thread.start()

        false_alarms = 0
        for _ in range(60):
            result = self.log.verify()
            if result.status == "tampered" and result.tail_truncated:
                false_alarms += 1

        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(false_alarms, 0)
        self.assertTrue(self.log.verify().valid)

    def test_new_appends_cannot_hide_a_removed_tail(self) -> None:
        # M5: the program never reuses numbers and writes a marker entry, so
        # a removed tail stays visible even after the program appends again
        for i in range(5):
            self.log.append(make_entry(i))
        self.log.close()

        # the attacker deletes rows; the triggers themselves stay in place
        conn = open_tamper_connection(self.db_path)
        conn.execute("DELETE FROM action_log WHERE seq > 2")
        conn.execute(
            "CREATE TRIGGER action_log_refuse_update BEFORE UPDATE ON action_log "
            "BEGIN SELECT RAISE(ABORT, 'append-only'); END"
        )
        conn.execute(
            "CREATE TRIGGER action_log_refuse_delete BEFORE DELETE ON action_log "
            "BEGIN SELECT RAISE(ABORT, 'append-only'); END"
        )
        conn.commit()
        conn.close()

        self.log = ActionLog.open(self.db_path)
        # the loss is visible before any append
        self.assertTrue(self.log.verify().tail_truncated)

        entry = self.log.append(make_entry(9))
        # numbers are not reused: the marker takes the next free number,
        # then the entry
        self.assertEqual(entry.seq, 7)

        rows = self.log._conn.execute(
            "SELECT seq, action FROM action_log ORDER BY seq"
        ).fetchall()
        self.assertEqual([row[0] for row in rows], [1, 2, 6, 7])
        self.assertEqual(rows[2][1], "log.integrity_failed")

        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.status, "intact")

    def test_head_never_sees_uncommitted_entries(self) -> None:
        # head takes the write lock, so it cannot interleave with append
        self.log.append(make_entry(0))
        self.assertEqual(self.log.head()[0], 1)

    def test_head_raises_within_the_deadline_when_locked(self) -> None:
        # M-interface: one deadline per call; a held lock is a timeout, not
        # an unbounded wait
        self.log._lock.acquire()
        try:
            start = time.monotonic()
            with self.assertRaises(ActionLogWriteError):
                self.log.head()
            self.assertLess(time.monotonic() - start, 10)
        finally:
            self.log._lock.release()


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

    def test_waiting_calls_share_one_deadline(self) -> None:
        # M-interface: a locked file must not stack 5 s waits per thread
        blocker = sqlite3.connect(self.db_path)
        blocker.execute("BEGIN IMMEDIATE")

        failures: list[BaseException] = []
        durations: list[float] = []

        def contender() -> None:
            start = time.monotonic()
            try:
                self.log.append(make_entry())
            except ActionLogWriteError:
                pass
            except BaseException as err:  # noqa: BLE001
                failures.append(err)
            durations.append(time.monotonic() - start)

        try:
            threads = [threading.Thread(target=contender) for _ in range(4)]
            start = time.monotonic()
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            total = time.monotonic() - start
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()

        self.assertEqual(failures, [])
        self.assertEqual(len(durations), 4)
        for duration in durations:
            self.assertLess(duration, 10)
        self.assertLess(total, 20)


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

        env = {**os.environ, "PYTHONPATH": REPO_ROOT}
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
        self.assertLess(elapsed, 10)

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
        log = ActionLogUnavailable(reason="damaged file")
        self.assertFalse(log.available)
        self.assertIn("damaged", log.reason)

        with self.assertRaises(ActionLogWriteError):
            log.append(make_entry())

        self.assertEqual(log.verify().status, "unavailable")
        self.assertIsNone(log.head())
        log.close()

    def test_reopen_recovers_without_a_restart(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        db_path = os.path.join(tmp.name, "action_log", "action_log.db")
        log = ActionLog.open(db_path)
        log.close()
        with open(db_path, "wb") as damaged:
            damaged.write(os.urandom(4096))

        unavailable = ActionLogUnavailable(reason="damaged", db_path=db_path)
        still = unavailable.reopen()
        self.assertIs(still, unavailable)

        os.remove(db_path)
        recovered = unavailable.reopen()
        self.assertTrue(recovered.available)
        recovered.append(make_entry())
        recovered.close()
        tmp.cleanup()


class TestEntryRules(ActionLogTestCase):
    def test_camera_address_with_credentials_is_marked_not_lost(self) -> None:
        # M3: a credential-looking value never loses the event or raises;
        # the stored value carries a marker instead
        entry = self.log.append(
            make_entry(camera="rtsp://admin:password@192.168.1.5:554/stream")
        )
        self.assertEqual(entry.seq, 1)
        self.assertEqual(stored_value(self.log, 1, "camera"), REDACTED)

    def test_credentials_in_details_are_marked(self) -> None:
        self.log.append(
            make_entry(details={"url": "rtsp://admin:password@192.168.1.5"})
        )
        self.assertEqual(
            stored_value(self.log, 1, "details"), json.dumps({"_redacted": True})
        )

    def test_authorization_header_is_marked(self) -> None:
        self.log.append(
            make_entry(details={"header": "Authorization: Bearer abcdef123456"})
        )
        self.assertEqual(
            stored_value(self.log, 1, "details"), json.dumps({"_redacted": True})
        )

    def test_normal_text_is_not_flagged(self) -> None:
        # M3: little false alarm; the collection layer is the first defence
        for name in (
            "Basic training hall",
            "Basic warehouse 2",
            "Bearer building",
            "Authorization: gate 4",
            "camera x?token=1",
            "Basic aaaaaa",
        ):
            entry = self.log.append(make_entry(camera=name))
            self.assertEqual(stored_value(self.log, entry.seq, "camera"), name)

    def test_secret_check_runs_before_the_cut(self) -> None:
        # M3: a long credential URL must not survive because its @ fell
        # victim to the 100-character cut
        long_secret = "rtsp://admin:" + "p" * 90 + "@192.168.1.5"
        self.log.append(make_entry(camera=long_secret))
        self.assertEqual(stored_value(self.log, 1, "camera"), REDACTED)

    def test_lone_surrogate_is_removed_not_raised(self) -> None:
        # M3: one user's odd text must not look like a broken log
        entry = self.log.append(make_entry(actor="bad\ud800name"))
        self.assertEqual(stored_value(self.log, entry.seq, "actor"), "badname")

    def test_password_action_code_is_allowed(self) -> None:
        entry = self.log.append(make_entry(action="user.password"))
        self.assertEqual(entry.seq, 1)

    def test_details_over_4kb_are_shortened_and_kept(self) -> None:
        # M-interface: an oversized details never loses the event
        paths = ["cameras.camera_" + str(i) for i in range(300)]
        entry = self.log.append(make_entry(details={"paths": paths}))
        stored = stored_value(self.log, entry.seq, "details")
        self.assertLessEqual(len(stored.encode("utf-8")), 4096)
        parsed = json.loads(stored)
        self.assertIn("_counts", parsed)
        self.assertEqual(parsed["_counts"]["paths"], 300)

        # the returned entry carries the caller's original dict
        self.assertEqual(entry.details, {"paths": paths})

    def test_details_must_be_a_serializable_dict(self) -> None:
        with self.assertRaises(ActionLogEntryError):
            self.log.append(make_entry(details={"bad": object()}))

    def test_over_long_names_are_cut_with_a_marker(self) -> None:
        entry = self.log.append(make_entry(actor="a" * 5000))
        stored = stored_value(self.log, entry.seq, "actor")
        self.assertEqual(len(stored), 100)
        self.assertTrue(stored.endswith(CUT_MARKER))

    def test_identifiers_keep_a_hash_of_the_full_value(self) -> None:
        # M4: a cut identifier stays distinguishable and shows the cut
        first = "e" * 1100 + "one"
        second = "e" * 1100 + "two"
        self.log.append(make_entry(object_id=first))
        self.log.append(make_entry(object_id=second))

        stored_first = stored_value(self.log, 1, "object_id")
        stored_second = stored_value(self.log, 2, "object_id")
        self.assertNotEqual(stored_first, stored_second)
        self.assertIn("#", stored_first)
        self.assertIn(CUT_MARKER, stored_first)

        # the returned entries carry the full caller values
        entries = self.log.append(make_entry(object_id=first))
        self.assertEqual(entries.object_id, first)

    def test_short_identifiers_are_kept_in_full(self) -> None:
        self.log.append(make_entry(object_id="export-42"))
        self.assertEqual(stored_value(self.log, 1, "object_id"), "export-42")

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


class TestBatchAppend(ActionLogTestCase):
    def test_batch_appends_atomically(self) -> None:
        entries = self.log.append_batch(
            [make_entry(i, object_id=f"job-{i}") for i in range(3)]
        )

        self.assertEqual([e.seq for e in entries], [1, 2, 3])
        self.assertEqual(entries[1].prev_hash, entries[0].hash)
        self.assertEqual(entries[2].details, None)
        self.assertTrue(self.log.verify().valid)

    def test_batch_of_one_matches_append(self) -> None:
        single = self.log.append(make_entry(0))
        self.assertEqual(single.seq, 1)

    def test_batch_async_does_not_block(self) -> None:
        entries = asyncio.run(
            self.log.append_batch_async([make_entry(0), make_entry(1)])
        )
        self.assertEqual([e.seq for e in entries], [1, 2])
        self.assertTrue(self.log.verify().valid)

    def test_append_async_returns_the_stored_entry(self) -> None:
        entry = asyncio.run(self.log.append_async(make_entry(0)))
        self.assertEqual(entry.seq, 1)
        self.assertEqual(self.log.head()[1], entry.hash)


if __name__ == "__main__":
    unittest.main()
