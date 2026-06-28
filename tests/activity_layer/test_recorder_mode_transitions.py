from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

from activity_layer.config import ActivitySettings
from activity_layer.recorder import ActivityRecorder, WatchlistTarget


class RecorderModeTransitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_warmup_funding_window_normal_lifecycle(self) -> None:
        settings = replace(
            ActivitySettings(),
            normal_orderbook_interval_s=60.0,
            normal_basis_interval_s=61.0,
            normal_funding_interval_s=300.0,
            funding_window_orderbook_interval_s=1.0,
            funding_window_basis_interval_s=2.0,
            funding_window_funding_interval_s=45.0,
            funding_window_before_s=600.0,
            funding_window_after_s=600.0,
            ws_warmup_before_s=20.0,
        )
        recorder = ActivityRecorder(settings, MagicMock(), MagicMock(), MagicMock())
        recorder.market.ensure_ws = AsyncMock()
        recorder.market.release_ws = AsyncMock()
        target = WatchlistTarget(
            watchlist_id=1,
            activity_id=10,
            activity_symbol_id=100,
            exchange="bybit",
            base_symbol="BTC",
            spot_symbol="BTCUSDT",
            perp_symbol="BTCUSDT",
            activity_type="campaign",
            recording_mode="normal",
        )
        next_funding = 1_000_000
        recorder._next_funding_time[target.watchlist_id] = next_funding
        clock = {"now": 0}

        def fake_now_ms() -> int:
            return clock["now"]

        with patch("activity_layer.recorder.now_ms", side_effect=fake_now_ms):
            clock["now"] = 379_999
            self.assertEqual(recorder._resolve_mode(target), "normal")
            self.assertEqual(await recorder._sync_ws_transport(target, log_id=7), "rest")
            self.assertEqual(recorder._orderbook_interval("normal"), 60.0)
            self.assertEqual(recorder._basis_interval("normal"), 61.0)
            self.assertEqual(recorder._funding_interval("normal"), 300.0)

            clock["now"] = 390_000
            self.assertEqual(recorder._resolve_mode(target), "normal")
            self.assertEqual(await recorder._sync_ws_transport(target, log_id=7), "ws_warmup")

            clock["now"] = 400_000
            self.assertEqual(recorder._resolve_mode(target), "funding_window")
            self.assertEqual(await recorder._sync_ws_transport(target, log_id=7), "ws")
            self.assertEqual(recorder._orderbook_interval("funding_window"), 1.0)
            self.assertEqual(recorder._basis_interval("funding_window"), 2.0)
            self.assertEqual(recorder._funding_interval("funding_window"), 45.0)

            clock["now"] = 1_600_001
            self.assertEqual(recorder._resolve_mode(target), "normal")
            self.assertEqual(await recorder._sync_ws_transport(target, log_id=7), "rest")

        recorder.market.ensure_ws.assert_awaited_once_with(target, 7)
        recorder.market.release_ws.assert_awaited_once_with(target.watchlist_id)
        self.assertEqual(recorder._active_transport[target.watchlist_id], "rest")


if __name__ == "__main__":
    unittest.main()
