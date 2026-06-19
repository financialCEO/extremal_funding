from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from dataclasses import replace
from typing import Any

import orjson

from app.config import Settings
from app.db import Database
from app.exchanges.bybit_ws_client import websocket_reader
from app.exchanges.gate_ws_client import gate_websocket_reader
from app.exchanges.okx_ws_client import okx_websocket_reader
from app.models import FundingEvent, OrderbookState, SnapshotBundle, TickerState
from app.utils import now_ms, parse_float, parse_int


logger = logging.getLogger(__name__)


class MarketState:
    def __init__(self, symbols: list[str], depth: int, exchange: str = "bybit") -> None:
        self.depth = depth
        self.exchange = exchange
        self._lock = asyncio.Lock()
        self.tickers: dict[str, TickerState] = {symbol: TickerState(symbol=symbol) for symbol in symbols}
        self.orderbooks: dict[str, OrderbookState] = {
            symbol: OrderbookState(symbol=symbol) for symbol in symbols
        }

    async def apply_ticker_message(self, message: dict[str, Any]) -> None:
        if self.exchange == "gate":
            await self._apply_gate_ticker_message(message)
            return
        if self.exchange == "okx":
            await self._apply_okx_ticker_message(message)
            return
        topic = str(message.get("topic") or "")
        if not topic.startswith("tickers."):
            return
        data = message.get("data")
        if not isinstance(data, dict):
            return
        symbol = str(data.get("symbol") or topic.split(".", 1)[1])
        async with self._lock:
            state = self.tickers.setdefault(symbol, TickerState(symbol=symbol))
            state.ts_exchange = parse_int(message.get("ts")) or state.ts_exchange
            state.raw.update(data)
            _update_ticker_state(state, data)

    async def apply_orderbook_message(self, message: dict[str, Any]) -> None:
        if self.exchange == "gate":
            await self._apply_gate_orderbook_message(message)
            return
        if self.exchange == "okx":
            await self._apply_okx_orderbook_message(message)
            return
        topic = str(message.get("topic") or "")
        if not topic.startswith("orderbook."):
            return
        data = message.get("data")
        if not isinstance(data, dict):
            return
        symbol = str(data.get("s") or topic.rsplit(".", 1)[-1])
        msg_type = str(message.get("type") or "")
        async with self._lock:
            state = self.orderbooks.setdefault(symbol, OrderbookState(symbol=symbol))
            state.ts_exchange = parse_int(message.get("ts")) or state.ts_exchange
            state.cts = parse_int(message.get("cts")) or state.cts
            state.update_id = parse_int(data.get("u")) or state.update_id
            state.seq = parse_int(data.get("seq")) or state.seq
            if msg_type == "snapshot" or data.get("u") == 1:
                state.bids = _levels_to_dict(data.get("b", []))
                state.asks = _levels_to_dict(data.get("a", []))
                state.is_ready = True
                return
            if msg_type == "delta":
                _apply_delta(state.bids, data.get("b", []))
                _apply_delta(state.asks, data.get("a", []))
                state.is_ready = True

    async def _apply_gate_ticker_message(self, message: dict[str, Any]) -> None:
        if message.get("channel") != "futures.tickers" or message.get("event") != "update":
            return
        result = message.get("result")
        if isinstance(result, dict):
            items = [result]
        elif isinstance(result, list):
            items = [item for item in result if isinstance(item, dict)]
        else:
            return

        async with self._lock:
            for data in items:
                symbol = str(data.get("contract") or "")
                if not symbol:
                    continue
                state = self.tickers.setdefault(symbol, TickerState(symbol=symbol))
                state.ts_exchange = parse_int(data.get("t")) or parse_int(message.get("time_ms")) or state.ts_exchange
                state.raw.update(data)
                _update_gate_ticker_state(state, data)

    async def _apply_gate_orderbook_message(self, message: dict[str, Any]) -> None:
        if message.get("channel") != "futures.obu" or message.get("event") != "update":
            return
        data = message.get("result")
        if not isinstance(data, dict):
            return
        symbol = _gate_orderbook_symbol(data)
        if not symbol:
            return
        async with self._lock:
            state = self.orderbooks.setdefault(symbol, OrderbookState(symbol=symbol))
            state.ts_exchange = parse_int(data.get("t")) or parse_int(message.get("time_ms")) or state.ts_exchange
            state.update_id = parse_int(data.get("u")) or state.update_id
            state.seq = parse_int(data.get("u")) or state.seq
            if data.get("full") is True:
                state.bids = _levels_to_dict(data.get("b", []))
                state.asks = _levels_to_dict(data.get("a", []))
                state.is_ready = True
                return
            _apply_delta(state.bids, data.get("b", []))
            _apply_delta(state.asks, data.get("a", []))
            state.is_ready = True

    async def _apply_okx_ticker_message(self, message: dict[str, Any]) -> None:
        arg = message.get("arg")
        if not isinstance(arg, dict) or arg.get("channel") != "tickers":
            return
        data_items = message.get("data")
        if not isinstance(data_items, list):
            return
        async with self._lock:
            for data in data_items:
                if not isinstance(data, dict):
                    continue
                symbol = str(data.get("instId") or arg.get("instId") or "")
                if not symbol:
                    continue
                state = self.tickers.setdefault(symbol, TickerState(symbol=symbol))
                state.ts_exchange = parse_int(data.get("ts")) or state.ts_exchange
                state.raw.update(data)
                _update_okx_ticker_state(state, data)

    async def _apply_okx_orderbook_message(self, message: dict[str, Any]) -> None:
        arg = message.get("arg")
        channel = str(arg.get("channel") or "") if isinstance(arg, dict) else ""
        if not isinstance(arg, dict) or not channel.startswith("books"):
            return
        symbol = str(arg.get("instId") or "")
        if not symbol:
            return
        data_items = message.get("data")
        if not isinstance(data_items, list):
            return
        action = str(message.get("action") or "")
        async with self._lock:
            state = self.orderbooks.setdefault(symbol, OrderbookState(symbol=symbol))
            for data in data_items:
                if not isinstance(data, dict):
                    continue
                state.ts_exchange = parse_int(data.get("ts")) or state.ts_exchange
                state.update_id = parse_int(data.get("seqId")) or state.update_id
                state.seq = parse_int(data.get("seqId")) or state.seq
                if action == "snapshot" or not state.is_ready:
                    state.bids = _levels_to_dict(data.get("bids", []))
                    state.asks = _levels_to_dict(data.get("asks", []))
                    state.is_ready = True
                else:
                    _apply_delta(state.bids, data.get("bids", []))
                    _apply_delta(state.asks, data.get("asks", []))
                    state.is_ready = True

    async def make_snapshot(self, event: FundingEvent, ts_local: int) -> SnapshotBundle | None:
        async with self._lock:
            ticker = self.tickers.get(event.symbol)
            orderbook = self.orderbooks.get(event.symbol)
            if orderbook is None or not orderbook.is_ready:
                return None
            if ticker is None:
                ticker_copy = None
                ts_exchange_ticker = None
            else:
                ticker_copy = replace(ticker)
                ticker_copy.raw = deepcopy(ticker.raw)
                ts_exchange_ticker = ticker.ts_exchange
            bids = _top_bids(orderbook.bids, self.depth)
            asks = _top_asks(orderbook.asks, self.depth)
            seconds_to_funding = (ts_local - event.next_funding_ts) / 1000
            return SnapshotBundle(
                event_id=event.id,
                symbol=event.symbol,
                ts_local=ts_local,
                ts_exchange_ticker=ts_exchange_ticker,
                ts_exchange_orderbook=orderbook.ts_exchange,
                seconds_to_funding=seconds_to_funding,
                ticker=ticker_copy,
                bids=bids,
                asks=asks,
                orderbook_update_id=orderbook.update_id,
                orderbook_seq=orderbook.seq,
                orderbook_cts=orderbook.cts,
            )

    async def active_ticker_symbols_below_exit(self, exit_threshold: float) -> list[tuple[str, float]]:
        dropped: list[tuple[str, float]] = []
        async with self._lock:
            for symbol, ticker in self.tickers.items():
                if ticker.funding_rate is None:
                    continue
                if abs(ticker.funding_rate) < exit_threshold:
                    dropped.append((symbol, ticker.funding_rate))
        return dropped


class FundingRecorder:
    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db

    async def record_events(self, events: list[FundingEvent]) -> None:
        if not events:
            logger.warning("No events to record")
            return
        exchanges = {event.exchange for event in events}
        if len(exchanges) != 1:
            raise ValueError(f"FundingRecorder can record one exchange per task, got {sorted(exchanges)}")
        exchange = exchanges.pop()
        symbols = sorted({event.symbol for event in events})
        state = MarketState(symbols, self.settings.orderbook_depth, exchange=exchange)
        ticker_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self.settings.queue_maxsize)
        orderbook_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self.settings.queue_maxsize)
        db_queue: asyncio.Queue[SnapshotBundle] = asyncio.Queue(maxsize=self.settings.queue_maxsize)
        stop_event = asyncio.Event()

        if exchange == "gate":
            gate_orderbook_payload = [f"ob.{symbol}.{self.settings.orderbook_depth}" for symbol in symbols]
            reader_tasks = [
                asyncio.create_task(
                    gate_websocket_reader(
                        self.settings,
                        "gate_ticker",
                        {"futures.tickers": symbols},
                        ticker_queue,
                        stop_event,
                    )
                ),
                asyncio.create_task(
                    gate_websocket_reader(
                        self.settings,
                        "gate_orderbook",
                        {"futures.obu": gate_orderbook_payload},
                        orderbook_queue,
                        stop_event,
                    )
                ),
            ]
        elif exchange == "okx":
            ticker_args = [{"channel": "tickers", "instId": symbol} for symbol in symbols]
            orderbook_args = [
                {"channel": self.settings.okx_orderbook_channel, "instId": symbol}
                for symbol in symbols
            ]
            reader_tasks = [
                asyncio.create_task(
                    okx_websocket_reader(self.settings, "okx_ticker", ticker_args, ticker_queue, stop_event)
                ),
                asyncio.create_task(
                    okx_websocket_reader(self.settings, "okx_orderbook", orderbook_args, orderbook_queue, stop_event)
                ),
            ]
        else:
            ticker_topics = [f"tickers.{symbol}" for symbol in symbols]
            orderbook_topics = [f"orderbook.{self.settings.orderbook_depth}.{symbol}" for symbol in symbols]
            reader_tasks = [
                asyncio.create_task(websocket_reader(self.settings, "ticker", ticker_topics, ticker_queue, stop_event)),
                asyncio.create_task(
                    websocket_reader(self.settings, "orderbook", orderbook_topics, orderbook_queue, stop_event)
                ),
            ]
        worker_tasks = [
            asyncio.create_task(_ticker_processor(ticker_queue, state, stop_event)),
            asyncio.create_task(_orderbook_processor(orderbook_queue, state, stop_event)),
            asyncio.create_task(_sampler(self.settings, events, state, db_queue, stop_event)),
            asyncio.create_task(_db_writer(self.settings, self.db, db_queue, stop_event)),
            asyncio.create_task(_watch_funding_exit(self.settings, self.db, state, stop_event, exchange)),
        ]

        for event in events:
            self.db.update_event_status(event.id, "CAPTURING_PRE")

        try:
            latest_end_ts = max(event.next_funding_ts for event in events) + int(
                self.settings.capture_post_window_s * 1000
            )
            while now_ms() < latest_end_ts:
                await asyncio.sleep(0.5)
        finally:
            stop_event.set()
            for task in reader_tasks:
                task.cancel()
            await asyncio.gather(*reader_tasks, return_exceptions=True)
            await asyncio.gather(*worker_tasks, return_exceptions=True)
            for event in events:
                if now_ms() >= event.next_funding_ts + int(self.settings.capture_post_window_s * 1000):
                    self.db.update_event_status(event.id, "RECORDED")


async def _ticker_processor(
    queue: asyncio.Queue[str],
    state: MarketState,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set() or not queue.empty():
        try:
            raw_message = await asyncio.wait_for(queue.get(), timeout=0.5)
        except TimeoutError:
            continue
        try:
            message = orjson.loads(raw_message)
            await state.apply_ticker_message(message)
        except Exception:
            logger.exception("Failed to process ticker message")
        finally:
            queue.task_done()


async def _orderbook_processor(
    queue: asyncio.Queue[str],
    state: MarketState,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set() or not queue.empty():
        try:
            raw_message = await asyncio.wait_for(queue.get(), timeout=0.5)
        except TimeoutError:
            continue
        try:
            message = orjson.loads(raw_message)
            await state.apply_orderbook_message(message)
        except Exception:
            logger.exception("Failed to process orderbook message")
        finally:
            queue.task_done()


async def _sampler(
    settings: Settings,
    events: list[FundingEvent],
    state: MarketState,
    db_queue: asyncio.Queue[SnapshotBundle],
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        ts_local = now_ms()
        next_interval = settings.sample_interval_post_s
        for event in events:
            if not _should_sample_event(settings, event, ts_local):
                continue
            snapshot = await state.make_snapshot(event, ts_local)
            if snapshot is not None:
                await db_queue.put(snapshot)
            next_interval = min(next_interval, _sample_interval_for(settings, event, ts_local))
        await asyncio.sleep(next_interval)


async def _db_writer(
    settings: Settings,
    db: Database,
    queue: asyncio.Queue[SnapshotBundle],
    stop_event: asyncio.Event,
) -> None:
    batch: list[SnapshotBundle] = []
    last_flush = asyncio.get_running_loop().time()
    while not stop_event.is_set() or not queue.empty() or batch:
        timeout = max(0.05, settings.db_flush_interval_s)
        try:
            item = await asyncio.wait_for(queue.get(), timeout=timeout)
            batch.append(item)
            queue.task_done()
        except TimeoutError:
            pass

        should_flush = (
            len(batch) >= settings.db_batch_size
            or asyncio.get_running_loop().time() - last_flush >= settings.db_flush_interval_s
            or (stop_event.is_set() and not queue.qsize())
        )
        if batch and should_flush:
            flush_batch = batch
            batch = []
            await asyncio.to_thread(db.insert_snapshot_batch, flush_batch)
            last_flush = asyncio.get_running_loop().time()
            logger.debug("Wrote %s snapshot bundles", len(flush_batch))


async def _watch_funding_exit(
    settings: Settings,
    db: Database,
    state: MarketState,
    stop_event: asyncio.Event,
    exchange: str,
) -> None:
    already_dropped: set[str] = set()
    while not stop_event.is_set():
        for symbol, funding_rate in await state.active_ticker_symbols_below_exit(settings.funding_exit_threshold):
            if symbol in already_dropped:
                continue
            reason = (
                f"WS funding {funding_rate:.6f} dropped below "
                f"{settings.funding_exit_threshold:.6f}"
            )
            affected = await asyncio.to_thread(db.mark_symbol_dropped, symbol, reason, exchange)
            if affected:
                already_dropped.add(symbol)
                logger.info("Marked %s as dropped: %s", symbol, reason)
        await asyncio.sleep(1)


def _should_sample_event(settings: Settings, event: FundingEvent, ts_local: int) -> bool:
    seconds_to_funding = (ts_local - event.next_funding_ts) / 1000
    return -settings.capture_pre_window_s <= seconds_to_funding <= settings.capture_post_window_s


def _sample_interval_for(settings: Settings, event: FundingEvent, ts_local: int) -> float:
    seconds_to_funding = (ts_local - event.next_funding_ts) / 1000
    if seconds_to_funding < -120:
        return settings.sample_interval_early_s
    if seconds_to_funding < settings.capture_core_start_s:
        return settings.sample_interval_pre_s
    if seconds_to_funding <= settings.capture_core_end_s:
        if event.exchange == "okx":
            return max(settings.sample_interval_core_s, settings.okx_sample_interval_core_s)
        return settings.sample_interval_core_s
    if seconds_to_funding <= settings.capture_post_fast_end_s:
        return settings.sample_interval_post_fast_s
    return settings.sample_interval_post_s


def _update_ticker_state(state: TickerState, data: dict[str, Any]) -> None:
    state.funding_rate = parse_float(data.get("fundingRate")) if "fundingRate" in data else state.funding_rate
    state.next_funding_ts = parse_int(data.get("nextFundingTime")) if "nextFundingTime" in data else state.next_funding_ts
    state.bid = parse_float(data.get("bid1Price")) if "bid1Price" in data else state.bid
    state.ask = parse_float(data.get("ask1Price")) if "ask1Price" in data else state.ask
    state.bid_size = parse_float(data.get("bid1Size")) if "bid1Size" in data else state.bid_size
    state.ask_size = parse_float(data.get("ask1Size")) if "ask1Size" in data else state.ask_size
    state.last_price = parse_float(data.get("lastPrice")) if "lastPrice" in data else state.last_price
    state.mark_price = parse_float(data.get("markPrice")) if "markPrice" in data else state.mark_price
    state.index_price = parse_float(data.get("indexPrice")) if "indexPrice" in data else state.index_price


def _update_gate_ticker_state(state: TickerState, data: dict[str, Any]) -> None:
    state.funding_rate = parse_float(data.get("funding_rate")) if "funding_rate" in data else state.funding_rate
    state.bid = parse_float(data.get("highest_bid")) if "highest_bid" in data else state.bid
    state.ask = parse_float(data.get("lowest_ask")) if "lowest_ask" in data else state.ask
    state.last_price = parse_float(data.get("last")) if "last" in data else state.last_price
    state.mark_price = parse_float(data.get("mark_price")) if "mark_price" in data else state.mark_price
    state.index_price = parse_float(data.get("index_price")) if "index_price" in data else state.index_price


def _update_okx_ticker_state(state: TickerState, data: dict[str, Any]) -> None:
    state.bid = parse_float(data.get("bidPx")) if "bidPx" in data else state.bid
    state.ask = parse_float(data.get("askPx")) if "askPx" in data else state.ask
    state.bid_size = parse_float(data.get("bidSz")) if "bidSz" in data else state.bid_size
    state.ask_size = parse_float(data.get("askSz")) if "askSz" in data else state.ask_size
    state.last_price = parse_float(data.get("last")) if "last" in data else state.last_price


def _levels_to_dict(levels: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(levels, list):
        return result
    for level in levels:
        price, size = _level_price_size(level)
        if price is None or size is None:
            continue
        if size != "0":
            result[price] = size
    return result


def _apply_delta(book_side: dict[str, str], levels: Any) -> None:
    if not isinstance(levels, list):
        return
    for level in levels:
        price, size = _level_price_size(level)
        if price is None or size is None:
            continue
        if size == "0":
            book_side.pop(price, None)
        else:
            book_side[price] = size


def _top_bids(levels: dict[str, str], depth: int) -> list[list[str]]:
    prices = sorted(levels.keys(), key=float, reverse=True)[:depth]
    return [[price, levels[price]] for price in prices]


def _top_asks(levels: dict[str, str], depth: int) -> list[list[str]]:
    prices = sorted(levels.keys(), key=float)[:depth]
    return [[price, levels[price]] for price in prices]


def _level_price_size(level: Any) -> tuple[str | None, str | None]:
    if isinstance(level, list) and len(level) >= 2:
        return str(level[0]), str(level[1])
    if isinstance(level, dict):
        price = level.get("p") or level.get("price")
        size = level.get("s") or level.get("size")
        if price is not None and size is not None:
            return str(price), str(size)
    return None, None


def _gate_symbol_from_stream(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    parts = value.split(".")
    if len(parts) >= 3 and parts[0] == "ob":
        return parts[1]
    return ""


def _gate_orderbook_symbol(data: dict[str, Any]) -> str:
    contract = data.get("contract")
    if isinstance(contract, str) and contract:
        return contract
    for key in ("s", "name"):
        symbol = _gate_symbol_from_stream(data.get(key))
        if symbol:
            return symbol
    raw_symbol = data.get("s")
    return str(raw_symbol) if raw_symbol else ""
