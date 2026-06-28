from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from activity_layer.instrument_resolver import (
    InstrumentResolver,
    _bybit_linear_index,
    _bybit_spot_index,
    _fetch_bybit_instrument_items,
    _mexc_perp_index,
)
from activity_layer.config import ActivitySettings
from app.rate_limiter import TokenBucket


class BybitSpotIndexTests(unittest.TestCase):
    def test_prefers_usdt_spot_over_usd1(self) -> None:
        items = [
            {
                "status": "Trading",
                "baseCoin": "BTC",
                "quoteCoin": "USD1",
                "symbol": "BTCUSD1",
            },
            {
                "status": "Trading",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "symbol": "BTCUSDT",
            },
        ]
        index = _bybit_spot_index(items)
        self.assertEqual(index["BTC"], "BTCUSDT")

    def test_ignores_non_trading(self) -> None:
        items = [
            {
                "status": "Settling",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "symbol": "BTCUSDT",
            },
        ]
        self.assertEqual(_bybit_spot_index(items), {})


class BybitLinearIndexTests(unittest.TestCase):
    def test_prefers_usdt_perpetual_over_dated_future(self) -> None:
        items = [
            {
                "status": "Trading",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "contractType": "LinearFutures",
                "symbol": "BTCUSDT-31JUL26",
            },
            {
                "status": "Trading",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "contractType": "LinearPerpetual",
                "symbol": "BTCUSDT",
            },
        ]
        index = _bybit_linear_index(items)
        self.assertEqual(index["BTC"], "BTCUSDT")

    def test_excludes_usdc_settled_perpetual(self) -> None:
        items = [
            {
                "status": "Trading",
                "baseCoin": "BTC",
                "quoteCoin": "USDC",
                "settleCoin": "USDC",
                "contractType": "LinearPerpetual",
                "symbol": "BTCPERP",
            },
        ]
        self.assertEqual(_bybit_linear_index(items), {})


class BybitPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetches_all_pages(self) -> None:
        page_one = {
            "result": {
                "list": [
                    {
                        "status": "Trading",
                        "baseCoin": "ETH",
                        "quoteCoin": "USDT",
                        "symbol": "ETHUSDT",
                    },
                ],
                "nextPageCursor": "cursor-2",
            },
        }
        page_two = {
            "result": {
                "list": [
                    {
                        "status": "Trading",
                        "baseCoin": "BTC",
                        "quoteCoin": "USDT",
                        "settleCoin": "USDT",
                        "contractType": "LinearPerpetual",
                        "symbol": "BTCUSDT",
                    },
                ],
                "nextPageCursor": "",
            },
        }
        response_one = MagicMock()
        response_one.raise_for_status = MagicMock()
        response_one.json.return_value = page_one
        response_two = MagicMock()
        response_two.raise_for_status = MagicMock()
        response_two.json.return_value = page_two

        client = AsyncMock()
        client.get = AsyncMock(side_effect=[response_one, response_two])
        limiter = TokenBucket(100.0, 100.0)

        items = await _fetch_bybit_instrument_items(
            client,
            "https://api.bybit.com",
            limiter,
            category="linear",
        )
        self.assertEqual(len(items), 2)
        self.assertEqual(client.get.await_count, 2)
        second_call_params = client.get.await_args_list[1].kwargs["params"]
        self.assertEqual(second_call_params["cursor"], "cursor-2")

    async def test_paginated_linear_index_resolves_btc_from_second_page(self) -> None:
        page_one = {
            "result": {
                "list": [
                    {
                        "status": "Trading",
                        "baseCoin": "BTC",
                        "quoteCoin": "USDT",
                        "settleCoin": "USDT",
                        "contractType": "LinearFutures",
                        "symbol": "BTCUSDT-31JUL26",
                    },
                ],
                "nextPageCursor": "cursor-2",
            },
        }
        page_two = {
            "result": {
                "list": [
                    {
                        "status": "Trading",
                        "baseCoin": "BTC",
                        "quoteCoin": "USDT",
                        "settleCoin": "USDT",
                        "contractType": "LinearPerpetual",
                        "symbol": "BTCUSDT",
                    },
                ],
                "nextPageCursor": "",
            },
        }
        response_one = MagicMock()
        response_one.raise_for_status = MagicMock()
        response_one.json.return_value = page_one
        response_two = MagicMock()
        response_two.raise_for_status = MagicMock()
        response_two.json.return_value = page_two

        client = AsyncMock()
        client.get = AsyncMock(side_effect=[response_one, response_two])
        limiter = TokenBucket(100.0, 100.0)
        items = await _fetch_bybit_instrument_items(
            client,
            "https://api.bybit.com",
            limiter,
            category="linear",
        )
        index = _bybit_linear_index(items)
        self.assertEqual(index["BTC"], "BTCUSDT")


class MexcPerpIndexTests(unittest.TestCase):
    def test_prefers_usdt_perp_over_usd1(self) -> None:
        items = [
            {
                "state": "0",
                "baseCoin": "BTC",
                "quoteCoin": "USD1",
                "settleCoin": "USD1",
                "symbol": "BTC_USD1",
            },
            {
                "state": "0",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "symbol": "BTC_USDT",
            },
        ]
        payload = {"data": items}
        index = _mexc_perp_index(payload)
        self.assertEqual(index["BTC"], "BTC_USDT")


class ResolveIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_bybit_btc_resolves_usdt_spot_and_perp(self) -> None:
        resolver = InstrumentResolver(ActivitySettings())
        resolver._bybit_spot = _bybit_spot_index(
            [
                {
                    "status": "Trading",
                    "baseCoin": "BTC",
                    "quoteCoin": "USD1",
                    "symbol": "BTCUSD1",
                },
                {
                    "status": "Trading",
                    "baseCoin": "BTC",
                    "quoteCoin": "USDT",
                    "symbol": "BTCUSDT",
                },
            ]
        )
        resolver._bybit_linear = _bybit_linear_index(
            [
                {
                    "status": "Trading",
                    "baseCoin": "BTC",
                    "quoteCoin": "USDT",
                    "settleCoin": "USDT",
                    "contractType": "LinearFutures",
                    "symbol": "BTCUSDT-31JUL26",
                },
                {
                    "status": "Trading",
                    "baseCoin": "BTC",
                    "quoteCoin": "USDT",
                    "settleCoin": "USDT",
                    "contractType": "LinearPerpetual",
                    "symbol": "BTCUSDT",
                },
            ]
        )
        resolved = await resolver.resolve("bybit", "BTC")
        self.assertEqual(resolved.spot_symbol, "BTCUSDT")
        self.assertEqual(resolved.perp_symbol, "BTCUSDT")
        self.assertEqual(resolved.status, "spot_and_perp")

    async def test_mexc_btc_resolves_usdt_spot_and_perp(self) -> None:
        resolver = InstrumentResolver(ActivitySettings())
        resolver._mexc_spot = {"BTC": "BTCUSDT"}
        resolver._mexc_perp = _mexc_perp_index(
            {
                "data": [
                    {
                        "state": "0",
                        "baseCoin": "BTC",
                        "quoteCoin": "USD1",
                        "settleCoin": "USD1",
                        "symbol": "BTC_USD1",
                    },
                    {
                        "state": "0",
                        "baseCoin": "BTC",
                        "quoteCoin": "USDT",
                        "settleCoin": "USDT",
                        "symbol": "BTC_USDT",
                    },
                ],
            }
        )
        resolved = await resolver.resolve("mexc", "BTC")
        self.assertEqual(resolved.spot_symbol, "BTCUSDT")
        self.assertEqual(resolved.perp_symbol, "BTC_USDT")
        self.assertEqual(resolved.status, "spot_and_perp")


if __name__ == "__main__":
    unittest.main()
