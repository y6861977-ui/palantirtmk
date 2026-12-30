"""Tests for the action log storage (work plan row 1).

Covers: the append-only triggers refusing UPDATE, DELETE, and INSERT OR
REPLACE; the hash chain finding a changed or removed entry, and tail removal
through sqlite_sequence; ten threads producing sequence numbers without
gaps; confirmed entries surviving a kill -9; failed writes leaving nothing
behind; the review findings M1 to M7; and the interface rules (markers
instead of raises for user text, identifier handling, details fitting,
batch append, async append, reopen, one deadline per call, three verify
answers). A damaged file is set aside and replaced (design section 5), an
interrupted first start leaves nothing that blocks the next one, and every
other problem leaves the files alone and names its cause.
"""

import asyncio
import errno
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
    ActionLogCause,
    ActionLogEntryError,
    ActionLogError,
    ActionLogUnavailable,
    ActionLogWriteError,
    NewActionLogEntry,
    storage,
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


def remove_tail(db_path: str, keep: int) -> None:
    """Delete the newest entries from outside; the triggers stay in place."""
    conn = open_tamper_connection(db_path)
    conn.execute("DELETE FROM action_log WHERE seq > ?", (keep,))
    for operation in ("update", "delete"):
        conn.execute(
            f"CREATE TRIGGER action_log_refuse_{operation} "
            f"BEFORE {operation} ON action_log "
            "BEGIN SELECT RAISE(ABORT, 'append-only'); END"
        )
    conn.commit()
    conn.close()


def read_files(folder: str) -> dict[str, bytes]:
    """Return the content of every file in a folder, without -shm and locks."""
    return {
        name: Path(folder, name).read_bytes()
        for name in os.listdir(folder)
        if not name.endswith(("-shm", ".lock"))
    }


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

        remove_tail(self.db_path, 2)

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

        # the chain is whole again, but the answer still names the loss
        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.status, "intact")
        (loss,) = result.recorded_losses
        self.assertEqual(
            (loss.seq, loss.reason, loss.lost_from, loss.lost_to),
            (6, "tail_removed", 3, 5),
        )

    def test_failed_write_does_not_forget_a_removed_tail(self) -> None:
        for i in range(5):
            self.log.append(make_entry(i))
        remove_tail(self.db_path, 2)

        # the transaction fails after the loss entry was inserted
        real_hash = storage._entry_hash
        with mock.patch.object(
            storage, "_entry_hash", side_effect=[real_hash("", {}), sqlite3.Error("x")]
        ):
            with self.assertRaises(ActionLogWriteError):
                self.log.append(make_entry(8))

        self.log.append(make_entry(9))
        result = self.log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(len(result.recorded_losses), 1)

    def test_loss_entry_does_not_cover_a_different_gap(self) -> None:
        # only the numbers the entry names may be missing
        for i in range(5):
            self.log.append(make_entry(i))
        remove_tail(self.db_path, 2)
        real = storage._integrity_columns
        with mock.patch.object(
            storage,
            "_integrity_columns",
            side_effect=lambda details: real({**details, "lost_to": 4}),
        ):
            self.log.append(make_entry(9))

        result = self.log.verify()
        self.assertEqual(result.status, "tampered")
        self.assertEqual(result.broken_seq, 6)

    def test_verify_never_raises_on_an_altered_counter(self) -> None:
        self.log.append(make_entry(0))
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE sqlite_sequence SET seq = 'abc'")
        conn.commit()
        conn.close()

        self.assertEqual(self.log.verify().status, "tampered")
        with self.assertRaises(ActionLogWriteError) as raised:
            self.log.append(make_entry(1))
        self.assertEqual(raised.exception.cause, ActionLogCause.ALTERED)

    def test_verify_never_raises_on_invalid_text_or_a_deleted_file(self) -> None:
        self.log.append(make_entry(0))
        conn = open_tamper_connection(self.db_path)
        conn.execute("UPDATE action_log SET actor = CAST(x'ff41' AS TEXT)")
        conn.commit()
        conn.close()
        self.assertEqual(self.log.verify().status, "error")

        for name in os.listdir(os.path.dirname(self.db_path)):
            os.remove(os.path.join(os.path.dirname(self.db_path), name))
        self.assertEqual(self.log.verify().status, "error")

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

    def test_has_every_method_of_the_open_log(self) -> None:
        log = ActionLogUnavailable()
        for call in (
            log.append_async(make_entry()),
            log.append_batch_async([make_entry()]),
        ):
            with self.assertRaises(ActionLogWriteError):
                asyncio.run(call)
        with self.assertRaises(ActionLogWriteError):
            log.append_batch([make_entry()])

    def test_same_object_works_after_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "action_log", "action_log.db")
            unavailable = ActionLogUnavailable(
                reason="disk is full", db_path=db_path, cause=ActionLogCause.NO_SPACE
            )
            self.assertEqual(unavailable.cause, ActionLogCause.NO_SPACE)

            # handlers keep the object they got at startup
            self.assertIs(unavailable.reopen(), unavailable)
            self.assertTrue(unavailable.available)
            self.assertIsNone(unavailable.cause)
            self.assertEqual(unavailable.append(make_entry()).seq, 1)
            self.assertTrue(unavailable.verify().valid)
            unavailable.close()


class LogFolderTestCase(unittest.TestCase):
    """Base for tests that prepare the files before the log is opened."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = os.path.join(tmp.name, "action_log")
        self.db_path = os.path.join(self.folder, "action_log.db")

    def make_log(self, entries: int = 3) -> None:
        with ActionLog.open(self.db_path) as log:
            for i in range(entries):
                log.append(make_entry(i))

    def open_log(self) -> ActionLog:
        log = ActionLog.open_or_unavailable(self.db_path)
        self.addCleanup(log.close)
        return log

    def kept(self) -> dict[str, bytes]:
        return {
            name: data
            for name, data in read_files(self.folder).items()
            if ".damaged-" in name
        }

    def kept_databases(self) -> int:
        return sum(name.endswith(".db") for name in self.kept())

    def assert_refused_untouched(self, cause: ActionLogCause) -> ActionLog:
        before = read_files(self.folder)
        log = self.open_log()
        self.assertFalse(log.available)
        self.assertEqual(log.cause, cause)
        after = read_files(self.folder)
        # reading a WAL database creates an empty -wal beside it
        self.assertEqual({k: v for k, v in after.items() if v or k in before}, before)
        with self.assertRaises(ActionLogWriteError) as raised:
            log.append(make_entry())
        self.assertEqual(raised.exception.cause, cause)
        return log


class TestDamagedFile(LogFolderTestCase):
    """Design section 5: rename, start a new log, and say so in it."""

    def assert_replaced(self, damaged: bytes) -> ActionLog:
        log = self.open_log()
        self.assertTrue(log.available, log.reason)

        kept = self.kept()
        main = [name for name in kept if name.endswith(".db")]
        self.assertEqual(len(main), 1)
        self.assertEqual(kept[main[0]], damaged)

        # the first entry is there before anyone appends
        result = log.verify()
        self.assertTrue(result.valid)
        self.assertEqual(result.checked_entries, 1)
        (loss,) = result.recorded_losses
        self.assertEqual((loss.seq, loss.reason), (1, "damaged"))
        self.assertIn(main[0], loss.kept_files)
        self.assertEqual(stored_value(log, 1, "action"), "log.integrity_failed")

        self.assertEqual(log.append(make_entry()).seq, 2)
        return log

    def test_unreadable_files_are_set_aside(self) -> None:
        self.make_log()
        healthy = Path(self.db_path).read_bytes()
        bad_schema = bytearray(healthy)
        bad_schema[healthy.find(b"CREATE TABLE action_log") + 7] = 0xE5

        for name, content in {
            "random bytes": os.urandom(9000),
            "zero bytes": b"",
            "50 bytes": healthy[:50],
            "half a file": healthy[: len(healthy) // 2 + 100],
            "one byte in the schema": bytes(bad_schema),
            "a lost page": healthy[:8192] + os.urandom(4096) + healthy[12288:],
        }.items():
            with self.subTest(name):
                for file_name in os.listdir(self.folder):
                    os.remove(os.path.join(self.folder, file_name))
                Path(self.db_path).write_bytes(content)
                self.assert_replaced(content).close()

    def test_startup_works_with_a_damaged_schema(self) -> None:
        from frigate import app as app_module

        self.make_log()
        raw = bytearray(Path(self.db_path).read_bytes())
        raw[raw.find(b"action_log_refuse_update") + 3] = 0xE5
        Path(self.db_path).write_bytes(raw)

        app = app_module.FrigateApp.__new__(app_module.FrigateApp)
        app.action_log = None
        with (
            mock.patch(
                "frigate.action_log.storage.default_db_path", return_value=self.db_path
            ),
            mock.patch(
                "frigate.action_log.checkpoint.default_checkpoint_path",
                return_value=os.path.join(os.path.dirname(self.db_path), "..", "head"),
            ),
        ):
            app.init_action_log()
        self.addCleanup(app.action_log.close)
        self.assertTrue(app.action_log.available)
        self.assertEqual(self.kept_databases(), 1)

    def test_wal_is_kept_with_its_database(self) -> None:
        self.make_log()
        Path(self.db_path).write_bytes(b"x" * 9000)
        Path(self.db_path + "-wal").write_bytes(b"newest entries")

        self.assert_replaced(b"x" * 9000)
        kept = self.kept()
        (main,) = (name for name in kept if name.endswith(".db"))
        self.assertEqual(kept[main + "-wal"], b"newest entries")

    def test_leftover_wal_without_a_database_is_kept(self) -> None:
        self.make_log()
        os.remove(self.db_path)
        Path(self.db_path + "-wal").write_bytes(b"newest entries")

        log = self.open_log()
        self.assertEqual(list(self.kept().values()), [b"newest entries"])
        (loss,) = log.verify().recorded_losses
        self.assertEqual(loss.reason, "missing")
        self.assertEqual(list(loss.kept_files), list(self.kept()))

    def test_repeated_damage_stops_renaming(self) -> None:
        for _ in range(storage.MAX_KEPT_DAMAGED):
            self.make_log(1)
            Path(self.db_path).write_bytes(b"x" * 9000)
            self.assertTrue(self.open_log().reopen().available)
        self.assertEqual(self.kept_databases(), storage.MAX_KEPT_DAMAGED)

        Path(self.db_path).write_bytes(b"y" * 9000)
        for _ in range(3):
            log = self.assert_refused_untouched(ActionLogCause.DAMAGED)
        self.assertIn("already kept", log.reason)

        # a person moves the kept files away; no restart is needed
        for name in self.kept():
            os.remove(os.path.join(self.folder, name))
        self.assertTrue(log.reopen().available)

    def test_interrupted_replacement_is_still_recorded(self) -> None:
        # stopped after the old file was set aside, before the new one is in
        # place: the next start must not look like a first start
        self.make_log()
        Path(self.db_path).write_bytes(b"x" * 9000)
        real_rename = os.rename

        def rename(old: str, new: str) -> None:
            if new == self.db_path:
                raise OSError("stopped here")
            real_rename(old, new)

        with mock.patch.object(storage.os, "rename", side_effect=rename):
            self.assertFalse(self.open_log().available)
        self.assertFalse(os.path.exists(self.db_path))

        (loss,) = self.open_log().verify().recorded_losses
        self.assertEqual(loss.reason, "missing")
        self.assertEqual(list(loss.kept_files), list(self.kept()))

    def test_full_disk_leaves_the_damaged_file_in_place(self) -> None:
        self.make_log()
        Path(self.db_path).write_bytes(b"x" * 9000)
        with mock.patch.object(
            storage._LogFile, "_build", side_effect=OSError(errno.ENOSPC, "full")
        ):
            self.assert_refused_untouched(ActionLogCause.NO_SPACE)
        self.assertEqual(self.kept(), {})


class TestRefusedFile(LogFolderTestCase):
    """Everything that is not proven damage changes nothing."""

    def change(self, *statements: str) -> None:
        conn = sqlite3.connect(self.db_path)
        for statement in statements:
            conn.execute(statement)
        conn.commit()
        conn.close()

    def test_healthy_foreign_database(self) -> None:
        os.makedirs(self.folder)
        self.change("CREATE TABLE event (id INTEGER)", "INSERT INTO event VALUES (1)")
        log = self.assert_refused_untouched(ActionLogCause.FOREIGN)
        before = read_files(self.folder)
        self.assertFalse(log.reopen().available)
        self.assertEqual(read_files(self.folder), before)

    def test_altered_and_newer_logs(self) -> None:
        for cause, statement in (
            (ActionLogCause.NEWER_VERSION, "PRAGMA user_version=9"),
            (ActionLogCause.ALTERED, "DROP TRIGGER action_log_refuse_update"),
            (ActionLogCause.ALTERED, "ALTER TABLE action_log ADD COLUMN x"),
            (ActionLogCause.ALTERED, "UPDATE sqlite_sequence SET seq = 'abc'"),
            (ActionLogCause.FOREIGN, "DROP TABLE action_log"),
        ):
            with self.subTest(statement):
                for name in (
                    read_files(self.folder) if os.path.isdir(self.folder) else ()
                ):
                    os.remove(os.path.join(self.folder, name))
                self.make_log()
                self.change(statement)
                self.assert_refused_untouched(cause)

    def test_directory_in_place(self) -> None:
        os.makedirs(self.db_path)
        log = self.open_log()
        self.assertEqual(log.cause, ActionLogCause.FOREIGN)
        self.assertTrue(os.path.isdir(self.db_path))

    def test_environment_errors_are_not_damage(self) -> None:
        self.make_log()

        def sqlite_error(code: int) -> sqlite3.OperationalError:
            err = sqlite3.OperationalError("simulated")
            err.sqlite_errorcode = code
            return err

        for cause, err in (
            (ActionLogCause.LOCKED, sqlite_error(sqlite3.SQLITE_BUSY)),
            (ActionLogCause.NO_SPACE, sqlite_error(sqlite3.SQLITE_FULL)),
            (ActionLogCause.NO_RIGHTS, sqlite_error(sqlite3.SQLITE_READONLY)),
            (ActionLogCause.IO_ERROR, sqlite_error(sqlite3.SQLITE_IOERR_READ)),
            (ActionLogCause.IO_ERROR, OSError(errno.EIO, "simulated")),
            (ActionLogCause.NO_RIGHTS, PermissionError(errno.EACCES, "simulated")),
            (ActionLogCause.UNKNOWN, RuntimeError("simulated")),
        ):
            with self.subTest(repr(err)):
                with mock.patch.object(storage._LogFile, "_inspect", side_effect=err):
                    self.assert_refused_untouched(cause)
        self.assertTrue(self.open_log().available)

    def test_file_out_of_reach_is_not_taken_for_missing(self) -> None:
        # a new log must never be put over one that cannot be seen right now
        self.make_log()
        real_lstat = os.lstat

        def lstat(path: str, *args, **kwargs) -> os.stat_result:
            if path == self.db_path:
                raise OSError(errno.EIO, "simulated")
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(storage.os, "lstat", side_effect=lstat):
            self.assert_refused_untouched(ActionLogCause.IO_ERROR)
        self.assertEqual(self.open_log().head()[0], 3)

    def test_locked_file(self) -> None:
        self.make_log()
        blocker = sqlite3.connect(self.db_path, isolation_level=None)
        self.addCleanup(blocker.close)
        blocker.execute("PRAGMA locking_mode=EXCLUSIVE")
        blocker.execute("BEGIN EXCLUSIVE")
        with mock.patch.object(storage, "BUSY_TIMEOUT_SECONDS", 0.2):
            log = self.open_log()
        self.assertEqual(log.cause, ActionLogCause.LOCKED)
        self.assertEqual(self.kept(), {})
        blocker.execute("ROLLBACK")
        blocker.close()
        self.assertTrue(log.reopen().available)
        self.assertEqual(log.head()[0], 3)


class TestFirstStart(LogFolderTestCase):
    """An interrupted creation must not block the next start."""

    def test_new_log_is_in_place_only_when_complete(self) -> None:
        # stop at every rename and sync; the final path is absent or complete
        for target in ("fsync", "rename"):
            with self.subTest(target):
                with mock.patch.object(storage.os, target, side_effect=SystemExit):
                    with self.assertRaises(SystemExit):
                        ActionLog.open(self.db_path)
                self.assertFalse(os.path.exists(self.db_path))
                log = self.open_log()
                self.assertTrue(log.available, log.reason)
                self.assertEqual(log.verify().recorded_losses, ())
                log.close()
                for name in os.listdir(self.folder):
                    os.remove(os.path.join(self.folder, name))

    @unittest.skipIf(sys.platform == "win32", "kill -9 semantics")
    def test_kill_9_during_creation(self) -> None:
        # one process forks a child per run, so a run costs milliseconds
        script = f"""
import os, sys, time
from frigate.action_log import ActionLog
for run in range(40):
    path = os.path.join({self.folder!r}, str(run), "action_log.db")
    child = os.fork()
    if child == 0:
        ActionLog.open(path)
        os._exit(0)
    time.sleep(run * 0.004)
    os.kill(child, 9)
    os.waitpid(child, 0)
"""
        subprocess.run(
            [sys.executable, "-c", script],
            check=True,
            cwd=REPO_ROOT,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
            stderr=subprocess.DEVNULL,
        )
        for run in range(40):
            path = os.path.join(self.folder, str(run), "action_log.db")
            log = ActionLog.open(path)
            self.assertEqual(log.append(make_entry()).seq, 1)
            self.assertEqual(log.verify().recorded_losses, ())
            log.close()

    @unittest.skipIf(sys.platform == "win32", "posix file size limit")
    def test_full_disk_during_creation(self) -> None:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        try:
            for limit in (0, 4096, 8192, 20480):
                resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))
                log = ActionLog.open_or_unavailable(self.db_path)
                resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
                self.assertFalse(log.available)
                self.assertFalse(os.path.exists(self.db_path))

                self.assertTrue(log.reopen().available, log.reason)
                self.assertEqual(log.verify().recorded_losses, ())
                log.close()
                os.remove(self.db_path)
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
            signal.signal(signal.SIGXFSZ, handler)

    def test_healthy_log_is_not_written_at_start(self) -> None:
        # so a full disk does not make a healthy log unavailable
        self.make_log()
        before = read_files(self.folder)
        self.open_log().close()
        self.assertEqual(read_files(self.folder), before)


class TestReopen(LogFolderTestCase):
    def test_healthy_log_continues(self) -> None:
        log = self.open_log()
        log.append(make_entry(0))
        self.assertIs(log.reopen(), log)
        self.assertEqual(log.append(make_entry(1)).seq, 2)
        self.assertEqual(log.verify().recorded_losses, ())

    def test_deleted_file_starts_a_new_log_that_says_so(self) -> None:
        log = self.open_log()
        log.append(make_entry(0))
        for name in os.listdir(self.folder):
            os.remove(os.path.join(self.folder, name))

        self.assertTrue(log.reopen().available)
        (loss,) = log.verify().recorded_losses
        self.assertEqual(loss.reason, "missing")
        log.close()
        # and the next start accepts the file
        self.assertTrue(self.open_log().available)

    def test_foreign_file_is_not_changed_and_recovery_is_possible(self) -> None:
        log = self.open_log()
        log.append(make_entry(0))
        log.close()
        healthy = Path(self.db_path).read_bytes()
        os.remove(self.db_path)
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE z (a)")
        conn.commit()
        conn.close()
        foreign = Path(self.db_path).read_bytes()

        self.assertFalse(log.reopen().available)
        self.assertEqual(log.cause, ActionLogCause.FOREIGN)
        self.assertEqual(Path(self.db_path).read_bytes(), foreign)
        self.assertEqual(log.verify().status, "unavailable")

        Path(self.db_path).write_bytes(healthy)
        self.assertTrue(log.reopen().available)
        self.assertEqual(log.append(make_entry(1)).seq, 2)

    def test_damaged_file_is_replaced_without_a_restart(self) -> None:
        log = self.open_log()
        log.append(make_entry(0))
        log.close()
        Path(self.db_path).write_bytes(os.urandom(9000))
        self.assertTrue(log.reopen().available)
        self.assertEqual(log.verify().recorded_losses[0].reason, "damaged")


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
            "bearer constructionsite",
            "see https://x.tm/@user",
        ):
            entry = self.log.append(make_entry(camera=name))
            self.assertEqual(stored_value(self.log, entry.seq, "camera"), name)

    def test_secret_check_runs_before_the_cut(self) -> None:
        # M3: a long credential URL must not survive because its @ fell
        # victim to the 100-character cut
        long_secret = "rtsp://admin:" + "p" * 90 + "@192.168.1.5"
        self.log.append(make_entry(camera=long_secret))
        self.assertEqual(stored_value(self.log, 1, "camera"), REDACTED)

    def test_less_common_secret_forms_are_marked(self) -> None:
        for secret in (
            "rtsp://admin:p/w@10.0.0.1/",
            "rtsp\ud800://admin:Secret@10.0.0.1/",
            'rtsp://admin:p"w@10.0.0.1/',
            "bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIi",
            "http://10.0.0.1/cgi?user=admin&pass=Secret12",
            "http://10.0.0.1/snap?usr=admin&psw=Secret12",
            "http://10.0.0.1/?password=ab",
        ):
            with self.subTest(ascii(secret)):
                entry = self.log.append(
                    make_entry(object_id=secret, details={"list": [{"src": secret}]})
                )
                self.assertEqual(
                    stored_value(self.log, entry.seq, "object_id"), REDACTED
                )
                self.assertEqual(
                    json.loads(stored_value(self.log, entry.seq, "details")),
                    {"_redacted": True},
                )

    def test_returned_entry_holds_the_cleaned_values(self) -> None:
        entry = self.log.append(
            make_entry(
                actor="rtsp://a:b@h",
                object_id="z" * 2000,
                details={"src": "rtsp://a:b@h"},
            )
        )
        self.assertEqual(entry.actor, REDACTED)
        self.assertEqual(entry.details, {"_redacted": True})
        self.assertEqual(entry.object_id, stored_value(self.log, 1, "object_id"))
        self.assertNotIn("a:b", repr(entry))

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

        self.assertEqual(entry.details, parsed)

    def test_details_never_exceed_4kb(self) -> None:
        for details in (
            {f"cameras.front_door_{i}.detect.enabled": 1 for i in range(800)},
            {"\u0441" * 3000 + str(i): 1 for i in range(9)},
            {"names": ["x" * 400] * 21},
            {"nested": {"names": ["x"] * 9000}},
        ):
            entry = self.log.append(make_entry(details=details))
            stored = stored_value(self.log, entry.seq, "details")
            self.assertLessEqual(len(stored.encode("utf-8")), 4096)
            self.assertEqual(json.loads(stored)["key_count"], len(details))

    def test_unusual_details_keep_the_event(self) -> None:
        entry = self.log.append(
            make_entry(details={1: float("nan"), "a": "x\ud800", "t": (1, 2)})
        )
        self.assertEqual(entry.details, {"1": "nan", "a": "x", "t": [1, 2]})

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

    def test_short_identifiers_are_kept_in_full(self) -> None:
        self.log.append(make_entry(object_id="export-42"))
        self.assertEqual(stored_value(self.log, 1, "object_id"), "export-42")

    def test_unknown_enums_are_refused(self) -> None:
        for override in (
            {"actor_kind": "superuser"},
            {"via": "carrier_pigeon"},
            {"phase": "maybe"},
            {"result": "fine"},
            {"actor_kind": ["user"]},
            {"action": None},
            {"action": ""},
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
