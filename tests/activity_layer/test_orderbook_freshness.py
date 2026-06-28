from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from activity_layer.config import ActivitySettings
from activity_layer.market.provider import MarketDataLayer
from exchanges.common.orderbook_state import LiveOrderbookState, is_book_fresh


class IsBookFreshTests(unittest.TestCase):
    def test_ready_but_old_ts_is_not_fresh(self) -> None:
        state = LiveOrderbookState(symbol="BTCUSDT")
        state.is_ready = True
        state.updated_at_ms = 1
        state.bids["100"] = "1"
        self.assertFalse(is_book_fresh(state, max_age_ms=3000, now_ms=10_000))

    def test_recent_update_is_fresh(self) -> None:
        state = LiveOrderbookState(symbol="BTCUSDT")
        state.is_ready = True
        state.updated_at_ms = 9970
        state.bids["100"] = "1"
        self.assertTrue(is_book_fresh(state, max_age_ms=3000, now_ms=10_000))

    def test_invalidate_clears_ready(self) -> None:
        state = LiveOrderbookState(symbol="CAPUSDT")
        state.is_ready = True
        state.updated_at_ms = 9999
        state.bids["1"] = "1"
        state.invalidate()
        self.assertFalse(state.is_ready)
        self.assertIsNone(state.updated_at_ms)
        self.assertFalse(state.bids)


class GetPerpBookFreshnessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.settings = ActivitySettings()
        self.market = MarketDataLayer(self.settings, db=MagicMock())

    async def test_stale_ws_book_returns_empty(self) -> None:
        state = LiveOrderbookState(symbol="BTCUSDT")
        state.is_ready = True
        state.updated_at_ms = 1
        state.bids["100"] = "1"
        state.asks["101"] = "1"
        self.market.ws_pool._books[("bybit", "BTCUSDT")] = state

        bids, asks = await self.market.get_perp_book("bybit", "BTCUSDT", transport="ws")
        self.assertEqual(bids, [])
        self.assertEqual(asks, [])


if __name__ == "__main__":
    unittest.main()
