"""Tests for the in-memory grouping rules of the action log."""

import asyncio
import threading
import unittest
from unittest.mock import Mock, patch

from frigate.action_log import grouping as grouping_module
from frigate.action_log.api import flush_failed_logins
from frigate.action_log.grouping import (
    GROUP_MAX_AGE_SECONDS,
    GROUP_WINDOW_SECONDS,
    FailedLoginGrouping,
    ViewGrouping,
)
from frigate.models import Event, Recordings, ReviewSegment, User
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.test.test_action_log_api import read_entries


class FakeClockTestCase(unittest.TestCase):
    """Moves the clock of the grouping module by hand."""

    def setUp(self) -> None:
        self.now = 1000.0
        clock = patch.object(grouping_module, "time", Mock(monotonic=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)


class TestViewGrouping(FakeClockTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.grouping = ViewGrouping()

    def entries_at(self, *seconds: float) -> list[float]:
        """Times, from the start of the test, at which an entry is written."""
        written = []
        for second in seconds:
            self.now = 1000.0 + second
            if self.grouping.begin(("key",)):
                written.append(second)
        return written

    def test_requests_extend_the_group(self) -> None:
        # never ten minutes of silence between two of them
        self.assertEqual(self.entries_at(0, 300, 590, 620, 1200), [0])

    def test_silence_ends_the_group(self) -> None:
        edge = GROUP_WINDOW_SECONDS
        self.assertEqual(self.entries_at(0, edge, 2 * edge + 1), [0, 2 * edge + 1])

    def test_a_monitor_writes_one_entry_per_hour(self) -> None:
        # one request per second for three hours
        written = self.entries_at(*range(3 * GROUP_MAX_AGE_SECONDS))
        step = GROUP_MAX_AGE_SECONDS + 1
        self.assertEqual(written, [0, step, 2 * step])

    def test_keys_do_not_share_a_group(self) -> None:
        self.assertTrue(self.grouping.begin(("ok",)))
        self.assertTrue(self.grouping.begin(("error",)))

    def test_failed_write_is_tried_again(self) -> None:
        self.assertTrue(self.grouping.begin(("key",)))
        self.grouping.cancel(("key",))
        self.assertTrue(self.grouping.begin(("key",)))
        self.assertFalse(self.grouping.begin(("key",)))

    def test_parallel_first_requests_write_once(self) -> None:
        barrier = threading.Barrier(16)
        results = []

        def request() -> None:
            barrier.wait()
            results.append(self.grouping.begin(("key",)))

        threads = [threading.Thread(target=request) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count(True), 1)

    def test_memory_drops_the_longest_silent_group(self) -> None:
        grouping = ViewGrouping(limit=2)
        for key in ("a", "b", "a", "c"):
            grouping.begin((key,))
        self.assertFalse(grouping.begin(("a",)))
        self.assertTrue(grouping.begin(("b",)))


class TestFailedLoginGrouping(FakeClockTestCase):
    def test_final_count_is_due_after_the_window(self) -> None:
        grouping = FailedLoginGrouping()
        logged = [grouping.record("10.0.0.9") for _ in range(60)]
        self.assertEqual(logged, [1, 2, 3, 4, 5, 6] + [None] * 54)

        self.now += 600
        self.assertEqual(grouping.close_expired(), [])
        self.now += 1
        self.assertEqual(grouping.close_expired(), [("10.0.0.9", 60)])
        self.assertEqual(grouping.close_expired(), [])

    def test_no_final_count_when_the_log_already_has_it(self) -> None:
        grouping = FailedLoginGrouping()
        for _ in range(6):
            grouping.record("10.0.0.9")
        self.now += 601
        self.assertEqual(grouping.close_expired(), [])
        # and the next failure opens a new window
        self.assertEqual(grouping.record("10.0.0.9"), 1)


class TestFinalCountInTheLog(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment, User])
        self.minimal_config["auth"] = {
            "enabled": True,
            "failed_login_rate_limit": None,
        }
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)
        with patch("frigate.api.auth.hash_password"):
            for _ in range(9):
                self.client.post("/login", json={"user": "zz", "password": "x"})

    def last_details(self) -> str:
        return str(read_entries(self.app.action_log)[-1]["details"])

    def test_any_later_request_writes_it(self) -> None:
        self.assertIn('"attempts":6', self.last_details())
        later = grouping_module.time.monotonic() + 601
        with patch.object(grouping_module, "time", Mock(monotonic=lambda: later)):
            self.client.get("/version")
        self.assertIn('"attempts":9', self.last_details())
        self.assertIn('"final":true', self.last_details())

    def test_shutdown_writes_it(self) -> None:
        asyncio.run(flush_failed_logins(self.app, everything=True))
        self.assertIn('"attempts":9', self.last_details())


if __name__ == "__main__":
    unittest.main()
