from __future__ import annotations

import logging
from typing import Any

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.models import ResolvedInstrument
from app.rate_limiter import TokenBucket


logger = logging.getLogger(__name__)

_BYBIT_ACTIVE_STATUS = "Trading"
_BYBIT_LINEAR_PERPETUAL = "LinearPerpetual"
_USDT = "USDT"


class InstrumentResolver:
    def __init__(self, settings: ActivitySettings) -> None:
        self.settings = settings
        self._bybit_spot: dict[str, str] = {}
        self._bybit_linear: dict[str, str] = {}
        self._okx_spot: dict[str, str] = {}
        self._okx_swap: dict[str, str] = {}
        self._mexc_spot: dict[str, str] = {}
        self._mexc_perp: dict[str, str] = {}
        self._bybit_limiter = TokenBucket(settings.bybit_safe_rps, settings.bybit_safe_rps)
        self._okx_limiter = TokenBucket(settings.okx_public_safe_rps, settings.okx_public_safe_rps)
        self._mexc_limiter = TokenBucket(settings.mexc_safe_rps, settings.mexc_safe_rps)
        self._mexc_futures_limiter = TokenBucket(
            settings.mexc_futures_safe_rps, settings.mexc_futures_safe_rps
        )

    async def refresh(self, exchanges: set[str]) -> None:
        timeout = self.settings.http_timeout_s
        async with httpx.AsyncClient(timeout=timeout) as client:
            for exchange in sorted(exchanges):
                await self.refresh_exchange(exchange, client)

    async def refresh_exchange(self, exchange: str, client: httpx.AsyncClient) -> None:
        if exchange == "bybit":
            await self._refresh_bybit(client)
        elif exchange == "okx":
            await self._refresh_okx(client)
        elif exchange == "mexc":
            await self._refresh_mexc(client)
        else:
            logger.warning("Instrument refresh skipped unknown exchange: %s", exchange)

    async def resolve(self, exchange: str, base_symbol: str) -> ResolvedInstrument:
        base = base_symbol.upper().replace("USDT", "").replace("-SWAP", "").replace("_USDT", "")
        if exchange == "bybit":
            spot_symbol = self._bybit_spot.get(base)
            perp_symbol = self._bybit_linear.get(base)
        elif exchange == "okx":
            spot_symbol = self._okx_spot.get(base)
            perp_symbol = self._okx_swap.get(base)
        elif exchange == "mexc":
            spot_symbol = self._mexc_spot.get(base)
            perp_symbol = self._mexc_perp.get(base)
        else:
            spot_symbol = None
            perp_symbol = None

        has_spot = spot_symbol is not None
        has_perp = perp_symbol is not None
        if has_spot and has_perp:
            status = "spot_and_perp"
            recording_enabled = True
        elif has_spot:
            status = "spot_only"
            recording_enabled = False
        elif has_perp:
            status = "perp_only"
            recording_enabled = False
        else:
            status = "instrument_not_found"
            recording_enabled = False

        return ResolvedInstrument(
            exchange=exchange,
            base_symbol=base,
            spot_symbol=spot_symbol,
            perp_symbol=perp_symbol,
            has_spot=has_spot,
            has_perp=has_perp,
            status=status,
            recording_enabled=recording_enabled,
        )

    async def _refresh_bybit(self, client: httpx.AsyncClient) -> None:
        spot_items = await _fetch_bybit_instrument_items(
            client,
            self.settings.bybit_rest_base_url,
            self._bybit_limiter,
            category="spot",
        )
        linear_items = await _fetch_bybit_instrument_items(
            client,
            self.settings.bybit_rest_base_url,
            self._bybit_limiter,
            category="linear",
        )
        self._bybit_spot = _bybit_spot_index(spot_items)
        self._bybit_linear = _bybit_linear_index(linear_items)
        logger.info(
            "Bybit instruments refreshed: spot=%s linear=%s",
            len(self._bybit_spot),
            len(self._bybit_linear),
        )

    async def _refresh_okx(self, client: httpx.AsyncClient) -> None:
        await self._okx_limiter.acquire()
        spot_resp = await client.get(
            f"{self.settings.okx_rest_base_url}/api/v5/public/instruments",
            params={"instType": "SPOT"},
        )
        spot_resp.raise_for_status()
        spot_payload = spot_resp.json()
        await self._okx_limiter.acquire()
        swap_resp = await client.get(
            f"{self.settings.okx_rest_base_url}/api/v5/public/instruments",
            params={"instType": "SWAP"},
        )
        swap_resp.raise_for_status()
        swap_payload = swap_resp.json()
        self._okx_spot = _okx_index(spot_payload, quote_suffix=_USDT, scope="okx_spot")
        self._okx_swap = _okx_index(swap_payload, quote_suffix=_USDT, scope="okx_swap")
        logger.info("OKX instruments refreshed: spot=%s swap=%s", len(self._okx_spot), len(self._okx_swap))

    async def _refresh_mexc(self, client: httpx.AsyncClient) -> None:
        await self._mexc_limiter.acquire()
        spot_resp = await client.get(f"{self.settings.mexc_rest_base_url}/api/v3/exchangeInfo")
        spot_resp.raise_for_status()
        spot_payload = spot_resp.json()
        await self._mexc_futures_limiter.acquire()
        perp_resp = await client.get(f"{self.settings.mexc_futures_base_url}/api/v1/contract/detail")
        perp_resp.raise_for_status()
        perp_payload = perp_resp.json()
        self._mexc_spot = _mexc_spot_index(spot_payload)
        self._mexc_perp = _mexc_perp_index(perp_payload)
        logger.info("MEXC instruments refreshed: spot=%s perp=%s", len(self._mexc_spot), len(self._mexc_perp))


async def _fetch_bybit_instrument_items(
    client: httpx.AsyncClient,
    base_url: str,
    limiter: TokenBucket,
    *,
    category: str,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    url = f"{base_url}/v5/market/instruments-info"
    while True:
        await limiter.acquire()
        params: dict[str, str] = {"category": category}
        if cursor:
            params["cursor"] = cursor
        response = await client.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
        result = payload.get("result")
        if not isinstance(result, dict):
            break
        page_items = result.get("list")
        if isinstance(page_items, list):
            for item in page_items:
                if isinstance(item, dict):
                    items.append(item)
        next_cursor = str(result.get("nextPageCursor") or "").strip()
        if not next_cursor:
            break
        cursor = next_cursor
    return items


def _register_index_entry(
    result: dict[str, str],
    *,
    base: str,
    symbol: str,
    scope: str,
) -> None:
    key = base.upper()
    existing = result.get(key)
    if existing is None:
        result[key] = symbol
        return
    if existing == symbol:
        return
    logger.warning(
        "Instrument index collision scope=%s base=%s kept=%s ignored=%s",
        scope,
        key,
        existing,
        symbol,
    )


def _bybit_spot_index(items: list[dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        if str(item.get("status")) != _BYBIT_ACTIVE_STATUS:
            continue
        if str(item.get("quoteCoin") or "") != _USDT:
            continue
        base = str(item.get("baseCoin") or "")
        symbol = str(item.get("symbol") or "")
        if not base or not symbol:
            continue
        _register_index_entry(result, base=base, symbol=symbol, scope="bybit_spot")
    return result


def _bybit_linear_index(items: list[dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        if str(item.get("status")) != _BYBIT_ACTIVE_STATUS:
            continue
        if str(item.get("contractType") or "") != _BYBIT_LINEAR_PERPETUAL:
            continue
        if str(item.get("settleCoin") or "") != _USDT:
            continue
        base = str(item.get("baseCoin") or "")
        symbol = str(item.get("symbol") or "")
        if not base or not symbol:
            continue
        _register_index_entry(result, base=base, symbol=symbol, scope="bybit_linear")
    return result


def _okx_index(payload: dict[str, Any], *, quote_suffix: str, scope: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in payload.get("data", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("state")) not in {"live", "preopen"}:
            continue
        inst_id = str(item.get("instId") or "")
        if not inst_id.endswith(f"-{quote_suffix}") and f"-{quote_suffix}-" not in inst_id:
            continue
        base = str(item.get("baseCcy") or inst_id.split("-", 1)[0]).upper()
        if not base:
            continue
        _register_index_entry(result, base=base, symbol=inst_id, scope=scope)
    return result


def _mexc_spot_index(payload: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in payload.get("symbols", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("status")) != "1":
            continue
        if str(item.get("quoteAsset")) != _USDT:
            continue
        if not item.get("isSpotTradingAllowed", True):
            continue
        base = str(item.get("baseAsset") or "")
        symbol = str(item.get("symbol") or "")
        if not base or not symbol:
            continue
        _register_index_entry(result, base=base, symbol=symbol, scope="mexc_spot")
    return result


def _mexc_perp_index(payload: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in payload.get("data", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("state")) not in {"0", "1", "enabled", "online", "NORMAL"}:
            continue
        base = str(item.get("baseCoin") or "")
        symbol = str(item.get("symbol") or "")
        if not base or not symbol:
            continue
        if str(item.get("quoteCoin") or _USDT) != _USDT:
            continue
        if str(item.get("settleCoin") or _USDT) != _USDT:
            continue
        expected_symbol = f"{base.upper()}_USDT"
        if symbol.upper() != expected_symbol:
            continue
        _register_index_entry(result, base=base, symbol=symbol, scope="mexc_perp")
    return result
