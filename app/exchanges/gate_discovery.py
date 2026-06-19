from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import orjson

from app.config import Settings
from app.db import Database
from app.exchanges.gate_contract_client import GateContractClient, GateContractMetadata
from app.exchanges.gate_ws_client import gate_websocket_reader
from app.models import FundingTicker, InstrumentInfo
from app.utils import now_ms, parse_float, parse_int


logger = logging.getLogger(__name__)


class GateFundingDiscovery:
    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self._reader_tasks: list[asyncio.Task[None]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=settings.queue_maxsize)
        self._reader_stop_event = asyncio.Event()
        self._active_symbols: set[str] = set()
        self._metadata: dict[str, GateContractMetadata] = {}
        self._metadata_task: asyncio.Task[None] | None = None

    async def run(self, stop_event: asyncio.Event) -> None:
        self._active_symbols = await asyncio.to_thread(self.db.get_active_symbols, "gate")
        symbols = sorted(self._active_symbols)
        if not symbols:
            logger.info("Gate discovery is idle: no active gate symbols")
            while not stop_event.is_set():
                await asyncio.sleep(30)
            return

        self._metadata_task = asyncio.create_task(self._metadata_refresh_loop(symbols, stop_event))
        self._start_readers(symbols)
        try:
            while not stop_event.is_set():
                try:
                    raw_message = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except TimeoutError:
                    continue
                try:
                    await self._process_message(raw_message)
                except Exception:
                    logger.exception("Failed to process Gate discovery message")
                finally:
                    self._queue.task_done()
        finally:
            self._reader_stop_event.set()
            for task in self._reader_tasks:
                task.cancel()
            await asyncio.gather(*self._reader_tasks, return_exceptions=True)
            if self._metadata_task is not None:
                self._metadata_task.cancel()
                await asyncio.gather(self._metadata_task, return_exceptions=True)

    async def _metadata_refresh_loop(self, symbols: list[str], stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self._refresh_metadata_once(symbols)
            except Exception:
                logger.exception("Gate contract metadata refresh failed")
            await asyncio.sleep(self.settings.gate_contract_metadata_refresh_s)

    async def _refresh_metadata_once(self, symbols: list[str]) -> None:
        loaded = 0
        async with GateContractClient(self.settings) as client:
            for symbol in symbols:
                try:
                    metadata = await client.get_contract_metadata(symbol)
                except Exception:
                    logger.warning("Gate contract metadata failed for %s", symbol, exc_info=True)
                    continue
                if metadata is None:
                    continue
                self._metadata[symbol] = metadata
                loaded += 1
        logger.info("Gate contract metadata refreshed for %s/%s symbols", loaded, len(symbols))

    def _start_readers(self, symbols: list[str]) -> None:
        chunk_size = max(1, self.settings.gate_max_discovery_symbols_per_connection)
        for index in range(0, len(symbols), chunk_size):
            chunk = symbols[index : index + chunk_size]
            self._reader_tasks.append(
                asyncio.create_task(
                    gate_websocket_reader(
                        self.settings,
                        f"gate_discovery:{index // chunk_size + 1}",
                        {"futures.tickers": chunk},
                        self._queue,
                        self._reader_stop_event,
                    )
                )
            )
        logger.info("Gate discovery started for %s symbols in %s connections", len(symbols), len(self._reader_tasks))

    async def _process_message(self, raw_message: str) -> None:
        message = orjson.loads(raw_message)
        if message.get("channel") != "futures.tickers" or message.get("event") != "update":
            return
        result = message.get("result")
        if isinstance(result, dict):
            items = [result]
        elif isinstance(result, list):
            items = [item for item in result if isinstance(item, dict)]
        else:
            return

        for item in items:
            ticker = self._parse_ticker(item, message)
            if ticker is None:
                continue
            await asyncio.to_thread(self._record_ticker, ticker, item)

    def _record_ticker(self, ticker: FundingTicker, raw_item: dict[str, Any]) -> None:
        abs_rate = abs(ticker.funding_rate)
        if abs_rate >= self.settings.funding_enter_threshold:
            reason = (
                f"Gate WS abs funding {abs_rate:.6f} >= "
                f"{self.settings.funding_enter_threshold:.6f}"
            )
            self.db.upsert_event_from_ticker(
                ticker=ticker,
                instrument=_gate_instrument(ticker.symbol, raw_item),
                status="ELIGIBLE",
                source="gate_ws_tickers",
                reason=reason,
                exchange="gate",
            )
            self.db.insert_funding_observation(ticker, "ELIGIBLE", reason, exchange="gate")
            self._active_symbols.add(ticker.symbol)
        elif ticker.symbol in self._active_symbols and abs_rate < self.settings.funding_exit_threshold:
            reason = (
                f"Gate WS abs funding {abs_rate:.6f} dropped below "
                f"{self.settings.funding_exit_threshold:.6f}"
            )
            self.db.insert_funding_observation(ticker, "DROPPED_FUNDING_NORMALIZED", reason, exchange="gate")
            self.db.mark_symbol_dropped(ticker.symbol, reason, exchange="gate")
            self._active_symbols.discard(ticker.symbol)
        elif ticker.symbol in self._active_symbols:
            self.db.insert_funding_observation(
                ticker,
                "WATCHING",
                "Gate active symbol still above exit threshold",
                exchange="gate",
            )

    def _parse_ticker(self, item: dict[str, Any], message: dict[str, Any]) -> FundingTicker | None:
        symbol = str(item.get("contract") or "")
        funding_rate = parse_float(item.get("funding_rate"))
        if not symbol or funding_rate is None:
            return None
        ts_exchange = parse_int(item.get("t")) or parse_int(message.get("time_ms")) or now_ms()
        metadata = self._metadata.get(symbol)
        next_funding_ts = (
            metadata.next_funding_ts
            if metadata is not None and metadata.next_funding_ts is not None
            else next_gate_funding_ts_ms(ts_exchange, self.settings.gate_funding_interval_h)
        )
        return FundingTicker(
            symbol=symbol,
            funding_rate=funding_rate,
            next_funding_ts=next_funding_ts,
            bid=parse_float(item.get("highest_bid")),
            ask=parse_float(item.get("lowest_ask")),
            last_price=parse_float(item.get("last")),
            mark_price=parse_float(item.get("mark_price")),
            index_price=parse_float(item.get("index_price")),
            raw=item,
        )

def next_gate_funding_ts_ms(ts_ms: int, interval_hours: int) -> int:
    dt = datetime.fromtimestamp(ts_ms / 1000, tz=UTC)
    base = dt.replace(minute=0, second=0, microsecond=0)
    interval = max(1, interval_hours)
    next_hour = ((base.hour // interval) + 1) * interval
    days = next_hour // 24
    hour = next_hour % 24
    next_dt = (base + timedelta(days=days)).replace(hour=hour)
    return int(next_dt.timestamp() * 1000)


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
