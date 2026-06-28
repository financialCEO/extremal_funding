from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from activity_layer.config import ActivitySettings
from activity_layer.recorder import ActivityRecorder, WatchlistTarget


def _campaign_target(**overrides: object) -> WatchlistTarget:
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


class WsTransportSyncTests(unittest.IsolatedAsyncioTestCase):
    ensure_ws: AsyncMock
    release_ws: AsyncMock

    async def asyncSetUp(self) -> None:
        self.settings = ActivitySettings()
        self.recorder = ActivityRecorder(
            settings=self.settings,
            db=MagicMock(),
            writer=MagicMock(),
            notifier=MagicMock(),
        )
        self.ensure_ws = AsyncMock()
        self.release_ws = AsyncMock()
        self.recorder.market.ensure_ws = self.ensure_ws
        self.recorder.market.release_ws = self.release_ws
        self.target = _campaign_target()

    async def test_rest_to_ws_warmup_ensures_once(self) -> None:
        calls = ["rest", "ws_warmup", "ws_warmup"]
        self.recorder._resolve_transport = lambda _t: calls.pop(0)  # type: ignore[method-assign]

        for _ in range(3):
            await self.recorder._sync_ws_transport(self.target, log_id=7)

        self.ensure_ws.assert_awaited_once_with(self.target, 7)
        self.release_ws.assert_not_awaited()

    async def test_ws_to_rest_releases_once(self) -> None:
        self.recorder._active_transport[self.target.watchlist_id] = "ws"
        self.recorder._resolve_transport = lambda _t: "rest"  # type: ignore[method-assign]

        await self.recorder._sync_ws_transport(self.target, log_id=7)
        await self.recorder._sync_ws_transport(self.target, log_id=7)

        self.release_ws.assert_awaited_once_with(self.target.watchlist_id)
        self.ensure_ws.assert_not_awaited()

    async def test_ws_warmup_to_ws_keeps_subscription(self) -> None:
        self.recorder._active_transport[self.target.watchlist_id] = "ws_warmup"
        self.recorder._resolve_transport = lambda _t: "ws"  # type: ignore[method-assign]

        await self.recorder._sync_ws_transport(self.target, log_id=7)

        self.ensure_ws.assert_not_awaited()
        self.release_ws.assert_not_awaited()
        self.assertEqual(self.recorder._active_transport[self.target.watchlist_id], "ws")

    async def test_funding_window_lifecycle(self) -> None:
        transports = ["rest", "ws_warmup", "ws", "ws", "rest", "rest", "ws_warmup"]
        idx = 0

        def next_transport(_target: WatchlistTarget) -> str:
            nonlocal idx
            value = transports[min(idx, len(transports) - 1)]
            idx += 1
            return value

        self.recorder._resolve_transport = next_transport  # type: ignore[method-assign]

        for _ in transports:
            await self.recorder._sync_ws_transport(self.target, log_id=7)

        self.assertEqual(self.ensure_ws.await_count, 2)
        self.assertEqual(self.release_ws.await_count, 1)

    async def test_concurrent_sync_on_release_is_single_call(self) -> None:
        self.recorder._active_transport[self.target.watchlist_id] = "ws"
        self.recorder._resolve_transport = lambda _t: "rest"  # type: ignore[method-assign]

        await asyncio.gather(
            self.recorder._sync_ws_transport(self.target, log_id=7),
            self.recorder._sync_ws_transport(self.target, log_id=7),
        )

        self.release_ws.assert_awaited_once_with(self.target.watchlist_id)

    async def test_concurrent_sync_on_ensure_is_single_call(self) -> None:
        self.recorder._resolve_transport = lambda _t: "ws"  # type: ignore[method-assign]

        await asyncio.gather(
            self.recorder._sync_ws_transport(self.target, log_id=7),
            self.recorder._sync_ws_transport(self.target, log_id=7),
        )

        self.ensure_ws.assert_awaited_once_with(self.target, 7)


if __name__ == "__main__":
    unittest.main()
