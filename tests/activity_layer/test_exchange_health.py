from __future__ import annotations

import unittest

from activity_layer.config import ActivitySettings
from activity_layer.resilience import ExchangeHealthTracker, is_terminal_recorder_error


class ExchangeHealthTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = ActivitySettings()
        self.tracker = ExchangeHealthTracker(self.settings)

    def test_starts_available(self) -> None:
        self.assertTrue(self.tracker.is_available("bybit"))

    def test_marks_down_after_max_failures(self) -> None:
        max_failures = self.settings.exchange_max_consecutive_failures
        for i in range(max_failures - 1):
            newly_down = self.tracker.record_failure("bybit")
            self.assertFalse(newly_down)
            self.assertTrue(self.tracker.is_available("bybit"))

        newly_down = self.tracker.record_failure("bybit")
        self.assertTrue(newly_down)
        self.assertFalse(self.tracker.is_available("bybit"))

    def test_success_recovers_exchange(self) -> None:
        for _ in range(self.settings.exchange_max_consecutive_failures):
            self.tracker.record_failure("okx")
        self.assertFalse(self.tracker.is_available("okx"))

        recovered = self.tracker.record_success("okx")
        self.assertTrue(recovered)
        self.assertTrue(self.tracker.is_available("okx"))

    def test_failures_on_one_exchange_do_not_affect_other(self) -> None:
        for _ in range(self.settings.exchange_max_consecutive_failures):
            self.tracker.record_failure("bybit")
        self.assertFalse(self.tracker.is_available("bybit"))
        self.assertTrue(self.tracker.is_available("mexc"))


class TerminalRecorderErrorTests(unittest.TestCase):
    def test_value_error_is_terminal(self) -> None:
        self.assertTrue(is_terminal_recorder_error(ValueError("bad contract")))

    def test_timeout_is_not_terminal(self) -> None:
        self.assertFalse(is_terminal_recorder_error(TimeoutError()))


if __name__ == "__main__":
    unittest.main()
