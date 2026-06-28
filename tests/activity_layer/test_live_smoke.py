from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from activity_layer.config import ActivitySettings
from activity_layer.instrument_resolver import InstrumentResolver
from activity_layer.market.provider import MarketDataLayer
from activity_layer.market.rest_provider import RestProvider
from activity_layer.market.ws_pool import WsBookTarget


pytestmark = pytest.mark.live
EXCHANGES = ("bybit", "okx", "mexc")


async def _resolve_btc(settings: ActivitySettings, exchange: str):
    resolver = InstrumentResolver(settings)
    await resolver.refresh({exchange})
    resolved = await resolver.resolve(exchange, "BTC")
    assert resolved.recording_enabled
    assert resolved.spot_symbol is not None
    assert resolved.perp_symbol is not None
    return resolved


@pytest.mark.parametrize("exchange", EXCHANGES)
def test_public_rest_market_smoke(exchange: str) -> None:
    async def run() -> None:
        settings = replace(ActivitySettings(), http_timeout_s=15.0)
        resolved = await _resolve_btc(settings, exchange)
        provider = RestProvider(settings)
        bids, asks = await provider.fetch_perp_book(exchange, resolved.perp_symbol)
        spot_mid = await provider.fetch_spot_mid(exchange, resolved.spot_symbol)
        funding_rate, next_funding_time, _ = await provider.fetch_funding(
            exchange,
            resolved.perp_symbol,
        )
        assert bids and asks
        assert bids[0][0] > 0 and asks[0][0] > 0
        assert spot_mid is not None and spot_mid > 0
        assert funding_rate is not None
        assert next_funding_time is not None and next_funding_time > 0

    asyncio.run(asyncio.wait_for(run(), timeout=45.0))


@pytest.mark.parametrize("exchange", EXCHANGES)
def test_public_ws_orderbook_smoke(exchange: str) -> None:
    async def run() -> None:
        settings = replace(ActivitySettings(), http_timeout_s=15.0)
        resolved = await _resolve_btc(settings, exchange)
        market = MarketDataLayer(settings, db=MagicMock())
        target = WsBookTarget(
            watchlist_id=1,
            log_id=1,
            exchange=exchange,
            perp_symbol=resolved.perp_symbol,
            spot_symbol=resolved.spot_symbol,
        )
        try:
            await market.ws_pool.ensure(target)
            deadline = asyncio.get_running_loop().time() + 30.0
            while asyncio.get_running_loop().time() < deadline:
                state = market.ws_pool.get_book(exchange, resolved.perp_symbol)
                if state is not None and state.is_ready:
                    bids, asks = state.levels()
                    if bids and asks:
                        assert bids[0][0] > 0 and asks[0][0] > 0
                        return
                await asyncio.sleep(0.1)
            raise AssertionError(f"{exchange} WS orderbook did not become ready")
        finally:
            await market.ws_pool.release(target.watchlist_id)
            await market.shutdown()

    asyncio.run(asyncio.wait_for(run(), timeout=45.0))
