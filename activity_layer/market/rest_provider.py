from __future__ import annotations

import logging
from typing import Any

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.orderbook_features import compute_basis, mid_from_best
from app.rate_limiter import RateLimiterRegistry
from app.utils import parse_float, parse_int


logger = logging.getLogger(__name__)


class RestProvider:
    """REST-based market snapshot fetcher for Activity Layer."""

    def __init__(self, settings: ActivitySettings) -> None:
        self.settings = settings
        self._limiters = RateLimiterRegistry()
        self._limiters.add("bybit", "public", settings.bybit_safe_rps)
        self._limiters.add("okx", "public", settings.okx_public_safe_rps)
        self._limiters.add("okx", "funding", settings.okx_funding_safe_rps)
        self._limiters.add("mexc", "spot", settings.mexc_safe_rps)
        self._limiters.add("mexc", "futures", settings.mexc_futures_safe_rps)

    async def fetch_perp_book(
        self,
        exchange: str,
        perp_symbol: str,
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        async with httpx.AsyncClient(timeout=self.settings.http_timeout_s) as client:
            if exchange == "bybit":
                bids, asks = await self._bybit_orderbook(client, perp_symbol, category="linear")
            elif exchange == "okx":
                bids, asks = await self._okx_orderbook(client, perp_symbol)
            elif exchange == "mexc":
                bids, asks = await self._mexc_perp_orderbook(client, perp_symbol)
            else:
                return [], []
        bids.sort(key=lambda item: item[0], reverse=True)
        asks.sort(key=lambda item: item[0])
        return bids, asks

    async def fetch_spot_mid(self, exchange: str, spot_symbol: str) -> float | None:
        async with httpx.AsyncClient(timeout=self.settings.http_timeout_s) as client:
            if exchange == "bybit":
                bid, ask = await self._bybit_ticker(client, spot_symbol, category="spot")
            elif exchange == "okx":
                bid, ask = await self._okx_ticker(client, spot_symbol)
            elif exchange == "mexc":
                bid, ask = await self._mexc_spot_ticker(client, spot_symbol)
            else:
                bid, ask = None, None
        return mid_from_best(bid, ask)

    async def fetch_funding(
        self,
        exchange: str,
        perp_symbol: str,
    ) -> tuple[float | None, int | None, float | None]:
        async with httpx.AsyncClient(timeout=self.settings.http_timeout_s) as client:
            if exchange == "bybit":
                return await self._bybit_funding(client, perp_symbol)
            if exchange == "okx":
                return await self._okx_funding(client, perp_symbol)
            if exchange == "mexc":
                return await self._mexc_funding(client, perp_symbol)
        return None, None, None

    async def fetch_basis_inputs(
        self,
        exchange: str,
        spot_symbol: str,
        perp_symbol: str,
    ) -> tuple[float | None, float | None, float | None]:
        perp_bids, perp_asks = await self.fetch_perp_book(exchange, perp_symbol)
        perp_mid = mid_from_best(
            perp_bids[0][0] if perp_bids else None,
            perp_asks[0][0] if perp_asks else None,
        )
        spot_mid = await self.fetch_spot_mid(exchange, spot_symbol)
        if exchange == "bybit":
            _, _, direct_basis = await self.fetch_funding(exchange, perp_symbol)
        else:
            direct_basis = None
        return spot_mid, perp_mid, direct_basis

    async def _bybit_orderbook(
        self,
        client: httpx.AsyncClient,
        symbol: str,
        *,
        category: str,
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        await self._limiters.acquire("bybit", "public")
        response = await client.get(
            f"{self.settings.bybit_rest_base_url}/v5/market/orderbook",
            params={"category": category, "symbol": symbol, "limit": 50},
        )
        response.raise_for_status()
        payload = response.json()
        result = payload.get("result", {})
        return _levels(result.get("b", [])), _levels(result.get("a", []))

    async def _bybit_ticker(
        self,
        client: httpx.AsyncClient,
        symbol: str,
        *,
        category: str,
    ) -> tuple[float | None, float | None]:
        await self._limiters.acquire("bybit", "public")
        response = await client.get(
            f"{self.settings.bybit_rest_base_url}/v5/market/tickers",
            params={"category": category, "symbol": symbol},
        )
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("result", {}).get("list", [])
        if not rows:
            return None, None
        row = rows[0]
        return parse_float(row.get("bid1Price")), parse_float(row.get("ask1Price"))

    async def _bybit_funding(
        self,
        client: httpx.AsyncClient,
        symbol: str,
    ) -> tuple[float | None, int | None, float | None]:
        await self._limiters.acquire("bybit", "public")
        response = await client.get(
            f"{self.settings.bybit_rest_base_url}/v5/market/tickers",
            params={"category": "linear", "symbol": symbol},
        )
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("result", {}).get("list", [])
        if not rows:
            return None, None, None
        row = rows[0]
        return (
            parse_float(row.get("fundingRate")),
            parse_int(row.get("nextFundingTime")),
            parse_float(row.get("basisRate")) or parse_float(row.get("basis")),
        )

    async def _okx_orderbook(
        self,
        client: httpx.AsyncClient,
        inst_id: str,
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        await self._limiters.acquire("okx", "public")
        response = await client.get(
            f"{self.settings.okx_rest_base_url}/api/v5/market/books",
            params={"instId": inst_id, "sz": 50},
        )
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("data", [])
        if not rows:
            return [], []
        row = rows[0]
        return _levels(row.get("bids", [])), _levels(row.get("asks", []))

    async def _okx_ticker(
        self,
        client: httpx.AsyncClient,
        inst_id: str,
    ) -> tuple[float | None, float | None]:
        await self._limiters.acquire("okx", "public")
        response = await client.get(
            f"{self.settings.okx_rest_base_url}/api/v5/market/ticker",
            params={"instId": inst_id},
        )
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("data", [])
        if not rows:
            return None, None
        row = rows[0]
        return parse_float(row.get("bidPx")), parse_float(row.get("askPx"))

    async def _okx_funding(
        self,
        client: httpx.AsyncClient,
        inst_id: str,
    ) -> tuple[float | None, int | None, float | None]:
        await self._limiters.acquire("okx", "funding")
        response = await client.get(
            f"{self.settings.okx_rest_base_url}/api/v5/public/funding-rate",
            params={"instId": inst_id},
        )
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("data", [])
        if not rows:
            return None, None, None
        row = rows[0]
        return (
            parse_float(row.get("fundingRate")),
            parse_int(row.get("nextFundingTime")) or parse_int(row.get("fundingTime")),
            None,
        )

    async def _mexc_spot_ticker(
        self,
        client: httpx.AsyncClient,
        symbol: str,
    ) -> tuple[float | None, float | None]:
        await self._limiters.acquire("mexc", "spot")
        response = await client.get(
            f"{self.settings.mexc_rest_base_url}/api/v3/ticker/bookTicker",
            params={"symbol": symbol},
        )
        response.raise_for_status()
        payload = response.json()
        return parse_float(payload.get("bidPrice")), parse_float(payload.get("askPrice"))

    async def _mexc_perp_orderbook(
        self,
        client: httpx.AsyncClient,
        symbol: str,
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        await self._limiters.acquire("mexc", "futures")
        response = await client.get(
            f"{self.settings.mexc_futures_base_url}/api/v1/contract/depth/{symbol}",
        )
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data", {})
        return _levels(data.get("bids", [])), _levels(data.get("asks", []))

    async def _mexc_funding(
        self,
        client: httpx.AsyncClient,
        symbol: str,
    ) -> tuple[float | None, int | None, float | None]:
        await self._limiters.acquire("mexc", "futures")
        response = await client.get(
            f"{self.settings.mexc_futures_base_url}/api/v1/contract/funding_rate/{symbol}",
        )
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data", {})
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            return None, None, None
        return (
            parse_float(data.get("fundingRate")),
            parse_int(data.get("nextSettleTime")) or parse_int(data.get("timestamp")),
            None,
        )


# Backward-compatible alias
MarketDataFetcher = RestProvider


def _levels(raw_levels: Any) -> list[tuple[float, float]]:
    levels: list[tuple[float, float]] = []
    if not isinstance(raw_levels, list):
        return levels
    for level in raw_levels:
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            continue
        price = parse_float(level[0])
        size = parse_float(level[1])
        if price is None or size is None or price <= 0 or size <= 0:
            continue
        levels.append((price, size))
    return levels


async def gather_basis(
    provider: RestProvider,
    exchange: str,
    spot_symbol: str,
    perp_symbol: str,
) -> tuple[float | None, float | None, float | None, float | None]:
    spot_mid, perp_mid, direct_basis = await provider.fetch_basis_inputs(
        exchange, spot_symbol, perp_symbol
    )
    basis, basis_bps = compute_basis(spot_mid=spot_mid, perp_mid=perp_mid, direct_basis=direct_basis)
    return spot_mid, perp_mid, basis, basis_bps
