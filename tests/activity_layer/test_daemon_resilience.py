from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase
from activity_layer.main import ActivityDaemon
from app.utils import now_ms


class IsolatedInstrumentRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.settings = ActivitySettings()
        self.db = MagicMock(spec=ActivityDatabase)
        self.daemon = ActivityDaemon(self.db)
        self.daemon.notifier.notify = AsyncMock()
        self.daemon.recorder.release_ws_for_exchange = AsyncMock()

    async def test_bybit_failure_still_refreshes_okx(self) -> None:
        calls: list[str] = []

        async def refresh_exchange(exchange: str, client: httpx.AsyncClient) -> None:
            calls.append(exchange)
            if exchange == "bybit":
                raise httpx.TimeoutException("bybit down")

        self.daemon.resolver.refresh_exchange = refresh_exchange  # type: ignore[method-assign]

        await self.daemon._refresh_instruments_isolated()

        self.assertEqual(calls, ["bybit", "mexc", "okx"])
        self.assertTrue(self.daemon.exchange_health.is_available("bybit"))
        self.assertTrue(self.daemon.exchange_health.is_available("okx"))
        self.daemon.recorder.release_ws_for_exchange.assert_not_awaited()

    async def test_bybit_down_after_repeated_failures(self) -> None:
        async def refresh_exchange(exchange: str, client: httpx.AsyncClient) -> None:
            if exchange == "bybit":
                raise httpx.TimeoutException("bybit down")

        self.daemon.resolver.refresh_exchange = refresh_exchange  # type: ignore[method-assign]

        for _ in range(self.settings.exchange_max_consecutive_failures):
            await self.daemon._refresh_instruments_isolated()

        self.assertFalse(self.daemon.exchange_health.is_available("bybit"))
        self.daemon.recorder.release_ws_for_exchange.assert_awaited_with("bybit")

    async def test_recovery_notifies_once(self) -> None:
        for _ in range(self.settings.exchange_max_consecutive_failures):
            self.daemon.exchange_health.record_failure("bybit")
        self.daemon.exchange_health._states["bybit"].next_retry_at_ms = now_ms() - 1

        async def refresh_exchange(exchange: str, client: httpx.AsyncClient) -> None:
            if exchange == "bybit":
                return

        self.daemon.resolver.refresh_exchange = refresh_exchange  # type: ignore[method-assign]

        with patch.object(self.daemon, "_retry_pending_instruments", AsyncMock()):
            await self.daemon._refresh_instruments_isolated()

        self.assertTrue(self.daemon.exchange_health.is_available("bybit"))
        notify_types = [
            call.kwargs.get("notification_type")
            for call in self.daemon.notifier.notify.await_args_list
        ]
        self.assertIn("exchange_recovered", notify_types)


if __name__ == "__main__":
    unittest.main()
