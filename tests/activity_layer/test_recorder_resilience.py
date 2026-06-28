from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.recorder import ActivityRecorder, WatchlistTarget


def _target(**overrides: object) -> WatchlistTarget:
    defaults = {
        "watchlist_id": 1,
        "activity_id": 10,
        "activity_symbol_id": 100,
        "exchange": "bybit",
        "base_symbol": "BTC",
        "spot_symbol": "BTCUSDT",
        "perp_symbol": "BTCUSDT",
        "activity_type": "campaign",
        "recording_mode": "normal",
    }
    defaults.update(overrides)
    return WatchlistTarget(**defaults)  # type: ignore[arg-type]


class RecorderTickResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.settings = ActivitySettings()
        self.db = MagicMock()
        self.notifier = MagicMock()
        self.notifier.notify = AsyncMock()
        self.recorder = ActivityRecorder(
            settings=self.settings,
            db=self.db,
            writer=MagicMock(),
            notifier=self.notifier,
        )
        self.target = _target()
        self.recorder._stop_events[self.target.watchlist_id] = __import__("asyncio").Event()

    async def test_transient_error_records_gap_and_continues(self) -> None:
        should_stop = await self.recorder._handle_tick_error(
            self.target,
            log_id=7,
            exc=httpx.TimeoutException("timeout"),
            loop_name="orderbook",
        )
        self.assertFalse(should_stop)
        self.db.append_recording_gap.assert_called_once()
        self.assertEqual(self.recorder._consecutive_errors[self.target.watchlist_id], 1)
        self.notifier.notify.assert_not_awaited()

    async def test_terminal_error_fails_immediately(self) -> None:
        should_stop = await self.recorder._handle_tick_error(
            self.target,
            log_id=7,
            exc=ValueError("bad payload"),
            loop_name="basis",
        )
        self.assertTrue(should_stop)
        self.db.complete_recording_log.assert_called_once_with(7, recording_status="failed")
        notify_types = [call.kwargs["notification_type"] for call in self.notifier.notify.await_args_list]
        self.assertIn("recording_failed", notify_types)

    async def test_consecutive_errors_reach_limit(self) -> None:
        limit = self.settings.recorder_max_consecutive_errors
        for i in range(limit - 1):
            stop = await self.recorder._handle_tick_error(
                self.target,
                log_id=7,
                exc=httpx.ConnectError("down"),
                loop_name="funding",
            )
            self.assertFalse(stop)

        stop = await self.recorder._handle_tick_error(
            self.target,
            log_id=7,
            exc=httpx.ConnectError("down"),
            loop_name="funding",
        )
        self.assertTrue(stop)
        self.assertEqual(self.db.append_recording_gap.call_count, limit)


if __name__ == "__main__":
    unittest.main()
