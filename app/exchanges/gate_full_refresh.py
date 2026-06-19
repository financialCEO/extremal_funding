from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import orjson

from app.config import Settings
from app.db import Database
from app.exchanges.gate_contract_client import GateContractClient
from app.exchanges.gate_discovery import next_gate_funding_ts_ms
from app.exchanges.gate_ws_client import GateWsConnection
from app.models import FundingTicker, InstrumentInfo
from app.utils import now_ms, parse_float, parse_int


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class GateRefreshResult:
    received: int
    added_or_updated: int
    observed: int


class GateFullRefresh:
    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db

    async def run_once(self) -> GateRefreshResult:
        tickers = await self._collect_all_tickers()
        rows = sorted(tickers.values(), key=_abs_funding_from_raw, reverse=True)
        added_or_updated = 0
        observed = 0
        async with GateContractClient(self.settings) as contract_client:
            for raw in rows:
                funding_rate = parse_float(raw.get("funding_rate"))
                symbol = str(raw.get("contract") or "")
                if not symbol or funding_rate is None:
                    continue
                abs_rate = abs(funding_rate)
                if abs_rate < self.settings.funding_enter_threshold:
                    continue
                ticker = await self._build_ticker(raw, contract_client)
                if ticker is None:
                    continue
                reason = (
                    f"Gate !all WS abs funding {abs(ticker.funding_rate):.6f} >= "
                    f"{self.settings.funding_enter_threshold:.6f}"
                )
                self.db.upsert_event_from_ticker(
                    ticker=ticker,
                    instrument=_gate_instrument(ticker.symbol, raw),
                    status="ELIGIBLE",
                    source="gate_ws_all_tickers",
                    reason=reason,
                    exchange="gate",
                )
                self.db.insert_funding_observation(ticker, "ELIGIBLE", reason, exchange="gate")
                added_or_updated += 1
                observed += 1

        logger.info(
            "Gate full refresh complete: received=%s added_or_updated=%s observed=%s",
            len(tickers),
            added_or_updated,
            observed,
        )
        return GateRefreshResult(
            received=len(tickers),
            added_or_updated=added_or_updated,
            observed=observed,
        )

    async def _collect_all_tickers(self) -> dict[str, dict[str, Any]]:
        tickers: dict[str, dict[str, Any]] = {}
        async with GateWsConnection(self.settings, "gate_full_refresh") as ws:
            await ws.subscribe("futures.tickers", ["!all"])
            deadline = asyncio.get_running_loop().time() + self.settings.gate_full_refresh_timeout_s
            while asyncio.get_running_loop().time() < deadline:
                remaining = max(0.1, deadline - asyncio.get_running_loop().time())
                try:
                    raw_message = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except TimeoutError:
                    break
                message = orjson.loads(raw_message)
                if message.get("channel") != "futures.tickers" or message.get("event") != "update":
                    continue
                result = message.get("result")
                items = result if isinstance(result, list) else [result]
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    symbol = str(item.get("contract") or "")
                    if symbol:
                        tickers[symbol] = item
        return tickers

    async def _build_ticker(
        self,
        raw: dict[str, Any],
        contract_client: GateContractClient,
    ) -> FundingTicker | None:
        symbol = str(raw.get("contract") or "")
        funding_rate = parse_float(raw.get("funding_rate"))
        if not symbol or funding_rate is None:
            return None
        ts_exchange = parse_int(raw.get("t")) or now_ms()
        next_funding_ts = next_gate_funding_ts_ms(ts_exchange, self.settings.gate_funding_interval_h)
        try:
            metadata = await contract_client.get_contract_metadata(symbol)
        except Exception:
            logger.warning("Gate full refresh metadata failed for %s", symbol, exc_info=True)
        else:
            if metadata is not None and metadata.next_funding_ts is not None:
                next_funding_ts = metadata.next_funding_ts

        return FundingTicker(
            symbol=symbol,
            funding_rate=funding_rate,
            next_funding_ts=next_funding_ts,
            bid=parse_float(raw.get("highest_bid")),
            ask=parse_float(raw.get("lowest_ask")),
            last_price=parse_float(raw.get("last")),
            mark_price=parse_float(raw.get("mark_price")),
            index_price=parse_float(raw.get("index_price")),
            raw=raw,
        )


def _abs_funding_from_raw(raw: dict[str, Any]) -> float:
    funding_rate = parse_float(raw.get("funding_rate"))
    return abs(funding_rate) if funding_rate is not None else 0.0


def _gate_instrument(symbol: str, raw: dict[str, Any]) -> InstrumentInfo:
    if "_" in symbol:
        base_asset, quote_asset = symbol.split("_", 1)
    else:
        base_asset, quote_asset = symbol, "USDT"
    return InstrumentInfo(
        symbol=symbol,
        base_asset=base_asset,
        quote_asset=quote_asset,
        settle_coin="USDT",
        contract_type="LinearPerpetual",
        status="Trading",
        raw=raw,
    )
