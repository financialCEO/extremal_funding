from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings
from app.models import FundingTicker, InstrumentInfo
from app.rate_limiter import TokenBucket
from app.utils import parse_float, parse_int


logger = logging.getLogger(__name__)


class BybitRestError(RuntimeError):
    pass


class BybitRestClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.bybit_rest_base_url,
            timeout=settings.http_timeout_s,
        )
        self._rate_limiter = TokenBucket(settings.bybit_safe_rps, settings.bybit_safe_rps)

    async def __aenter__(self) -> "BybitRestClient":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        await self._rate_limiter.acquire()
        response = await self._client.get(path, params=params)
        response.raise_for_status()
        payload = response.json()
        if payload.get("retCode") != 0:
            raise BybitRestError(f"Bybit REST error {payload.get('retCode')}: {payload.get('retMsg')}")
        return payload

    async def get_server_time_ms(self) -> int | None:
        payload = await self._get("/v5/market/time", {})
        result = payload.get("result", {})
        server_time = parse_int(result.get("timeSecond"))
        if server_time is not None:
            return server_time * 1000
        time_nano = parse_int(result.get("timeNano"))
        if time_nano is not None:
            return time_nano // 1_000_000
        return None

    async def get_linear_instruments(self) -> dict[str, InstrumentInfo]:
        instruments: dict[str, InstrumentInfo] = {}
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {
                "category": "linear",
                "limit": 1000,
            }
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/v5/market/instruments-info", params)
            result = payload.get("result", {})
            for item in result.get("list", []):
                instrument = _parse_instrument(item)
                if instrument is None:
                    continue
                instruments[instrument.symbol] = instrument
            cursor = result.get("nextPageCursor") or None
            if not cursor:
                break
        logger.info("Loaded %s Bybit linear USDT perpetual instruments", len(instruments))
        return instruments

    async def get_linear_tickers(self) -> list[FundingTicker]:
        payload = await self._get("/v5/market/tickers", {"category": "linear"})
        result = payload.get("result", {})
        tickers: list[FundingTicker] = []
        for item in result.get("list", []):
            ticker = _parse_ticker(item)
            if ticker is not None:
                tickers.append(ticker)
        logger.info("Loaded %s Bybit linear tickers", len(tickers))
        return tickers


def _parse_instrument(item: dict[str, Any]) -> InstrumentInfo | None:
    symbol = str(item.get("symbol") or "")
    if not symbol:
        return None
    contract_type = str(item.get("contractType") or "")
    status = str(item.get("status") or "")
    settle_coin = str(item.get("settleCoin") or "")
    quote_asset = str(item.get("quoteCoin") or "")
    if status != "Trading":
        return None
    if contract_type != "LinearPerpetual":
        return None
    if settle_coin != "USDT" and quote_asset != "USDT":
        return None
    return InstrumentInfo(
        symbol=symbol,
        base_asset=str(item.get("baseCoin") or ""),
        quote_asset=quote_asset or "USDT",
        settle_coin=settle_coin,
        contract_type=contract_type,
        status=status,
        raw=item,
    )


def _parse_ticker(item: dict[str, Any]) -> FundingTicker | None:
    symbol = str(item.get("symbol") or "")
    funding_rate = parse_float(item.get("fundingRate"))
    next_funding_ts = parse_int(item.get("nextFundingTime"))
    if not symbol or funding_rate is None or next_funding_ts is None:
        return None
    return FundingTicker(
        symbol=symbol,
        funding_rate=funding_rate,
        next_funding_ts=next_funding_ts,
        bid=parse_float(item.get("bid1Price")),
        ask=parse_float(item.get("ask1Price")),
        last_price=parse_float(item.get("lastPrice")),
        mark_price=parse_float(item.get("markPrice")),
        index_price=parse_float(item.get("indexPrice")),
        raw=item,
    )
