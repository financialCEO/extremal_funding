from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings
from app.models import FundingTicker, InstrumentInfo
from app.rate_limiter import TokenBucket
from app.utils import parse_float, parse_int


logger = logging.getLogger(__name__)


class OkxRestError(RuntimeError):
    pass


class OkxRestClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.okx_rest_base_url,
            timeout=settings.http_timeout_s,
        )
        self._public_limiter = TokenBucket(settings.okx_public_safe_rps, settings.okx_public_safe_rps)
        self._funding_limiter = TokenBucket(settings.okx_funding_safe_rps, settings.okx_funding_safe_rps)

    async def __aenter__(self) -> "OkxRestClient":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any], *, funding: bool = False) -> dict[str, Any]:
        limiter = self._funding_limiter if funding else self._public_limiter
        await limiter.acquire()
        response = await self._client.get(path, params=params)
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != "0":
            raise OkxRestError(f"OKX REST error {payload.get('code')}: {payload.get('msg')}")
        return payload

    async def get_swap_instruments(self) -> dict[str, InstrumentInfo]:
        payload = await self._get("/api/v5/public/instruments", {"instType": "SWAP"})
        instruments: dict[str, InstrumentInfo] = {}
        for item in payload.get("data", []):
            instrument = _parse_instrument(item)
            if instrument is not None:
                instruments[instrument.symbol] = instrument
        logger.info("Loaded %s OKX USDT swap instruments", len(instruments))
        return instruments

    async def get_all_funding_rates(self) -> dict[str, dict[str, Any]]:
        payload = await self._get(
            "/api/v5/public/funding-rate",
            {"instId": "ANY"},
            funding=True,
        )
        rows = {
            str(item.get("instId")): item
            for item in payload.get("data", [])
            if item.get("instId")
        }
        logger.info("Loaded %s OKX funding rows", len(rows))
        return rows

    async def get_swap_tickers(self) -> dict[str, dict[str, Any]]:
        payload = await self._get("/api/v5/market/tickers", {"instType": "SWAP"})
        rows = {
            str(item.get("instId")): item
            for item in payload.get("data", [])
            if item.get("instId")
        }
        logger.info("Loaded %s OKX swap tickers", len(rows))
        return rows


def build_okx_ticker(funding: dict[str, Any], ticker: dict[str, Any] | None = None) -> FundingTicker | None:
    ticker = ticker or {}
    symbol = str(funding.get("instId") or ticker.get("instId") or "")
    funding_rate = parse_float(funding.get("fundingRate"))
    next_funding_ts = parse_int(funding.get("nextFundingTime"))
    if not symbol or funding_rate is None or next_funding_ts is None:
        return None
    raw = {"funding": funding, "ticker": ticker}
    return FundingTicker(
        symbol=symbol,
        funding_rate=funding_rate,
        next_funding_ts=next_funding_ts,
        bid=parse_float(ticker.get("bidPx")),
        ask=parse_float(ticker.get("askPx")),
        last_price=parse_float(ticker.get("last")),
        mark_price=parse_float(funding.get("markPx")),
        index_price=None,
        raw=raw,
    )


def _parse_instrument(item: dict[str, Any]) -> InstrumentInfo | None:
    symbol = str(item.get("instId") or "")
    if not symbol:
        return None
    inst_type = str(item.get("instType") or "")
    state = str(item.get("state") or "")
    settle_coin = str(item.get("settleCcy") or "")
    quote_asset = str(item.get("quoteCcy") or "")
    if inst_type != "SWAP":
        return None
    if state != "live":
        return None
    if settle_coin != "USDT" and quote_asset != "USDT":
        return None
    return InstrumentInfo(
        symbol=symbol,
        base_asset=str(item.get("baseCcy") or symbol.split("-", 1)[0]),
        quote_asset=quote_asset or "USDT",
        settle_coin=settle_coin,
        contract_type=inst_type,
        status=state,
        raw=item,
    )
