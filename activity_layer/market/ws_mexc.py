from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import orjson

from activity_layer.market.ws_loop import make_backoff, multiplex_wait
from app.utils import now_ms
from exchanges.mexc.orderbook import apply_mexc_futures_depth_message
from exchanges.mexc.spot_proto import parse_mexc_spot_book_ticker
from exchanges.mexc.ws import MexcFuturesWsConnection, MexcSpotWsConnection


if TYPE_CHECKING:
    from activity_layer.config import ActivitySettings
    from activity_layer.market.ws_pool import WsPool


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class UnassignResult:
    shard_id: int
    resubscribe: bool
    remove_shard: bool


@dataclass
class MexcShardRuntime:
    stop: asyncio.Event
    resubscribe: asyncio.Event
    task: asyncio.Task[None] | None = None
    disconnect_ts: int | None = None
    symbols: set[str] = field(default_factory=set)


class MexcShardPool:
    """Shard manager for one MEXC WS endpoint (futures or spot)."""

    def __init__(
        self,
        settings: ActivitySettings,
        *,
        loop_name_prefix: str,
        record_gaps: bool,
    ) -> None:
        self.settings = settings
        self.loop_name_prefix = loop_name_prefix
        self.record_gaps = record_gaps
        self.shards: dict[int, MexcShardRuntime] = {}
        self.symbol_shard: dict[str, int] = {}
        self._next_shard_id = 0

    def assign(self, symbol: str) -> int:
        max_subs = self.settings.mexc_ws_max_subs_per_connection
        for shard_id, shard in self.shards.items():
            if len(shard.symbols) < max_subs:
                shard.symbols.add(symbol)
                self.symbol_shard[symbol] = shard_id
                return shard_id
        shard_id = self._next_shard_id
        self.shards[shard_id] = MexcShardRuntime(
            stop=asyncio.Event(),
            resubscribe=asyncio.Event(),
            symbols={symbol},
        )
        self.symbol_shard[symbol] = shard_id
        self._next_shard_id += 1
        return shard_id

    def unassign(self, symbol: str) -> UnassignResult | None:
        shard_id = self.symbol_shard.pop(symbol, None)
        if shard_id is None:
            return None
        shard = self.shards.get(shard_id)
        if shard is None:
            return None
        shard.symbols.discard(symbol)
        if shard.symbols:
            return UnassignResult(shard_id=shard_id, resubscribe=True, remove_shard=False)
        shard.stop.set()
        shard.resubscribe.set()
        return UnassignResult(shard_id=shard_id, resubscribe=False, remove_shard=True)

    def resubscribe_shard(self, shard_id: int) -> None:
        shard = self.shards.get(shard_id)
        if shard is None:
            return
        shard.resubscribe.set()

    async def finalize_empty_shard(self, shard_id: int) -> None:
        shard = self.shards.get(shard_id)
        if shard is None:
            return
        shard.stop.set()
        shard.resubscribe.set()
        task = shard.task
        if task is not None and not task.done():
            await asyncio.gather(task, return_exceptions=True)
        self.shards.pop(shard_id, None)

    def start_loop(self, pool: WsPool, symbol: str, *, restart: bool, spot: bool) -> None:
        if symbol not in self.symbol_shard:
            self.assign(symbol)
            restart = True
        shard_id = self.symbol_shard[symbol]
        shard = self.shards[shard_id]
        loop_factory = run_spot_loop if spot else run_futures_loop
        if shard.task is None or shard.task.done():
            shard.stop.clear()
            shard.task = asyncio.create_task(
                loop_factory(pool, self, shard_id),
                name=f"{self.loop_name_prefix}_{shard_id}",
            )
        elif restart:
            shard.resubscribe.set()

    def resubscribe_all(self) -> None:
        for shard in self.shards.values():
            shard.resubscribe.set()

    def symbols_for_shard(self, shard_id: int) -> list[str]:
        shard = self.shards.get(shard_id)
        if shard is None or not shard.symbols:
            return []
        return sorted(shard.symbols)

    def stop_all(self) -> None:
        for shard in self.shards.values():
            shard.stop.set()
            shard.resubscribe.set()

    def collect_tasks(self) -> list[asyncio.Task[None]]:
        tasks: list[asyncio.Task[None]] = []
        for shard in self.shards.values():
            if shard.task is not None:
                tasks.append(shard.task)
        return tasks

    def clear(self) -> None:
        self.shards.clear()
        self.symbol_shard.clear()
        self._next_shard_id = 0


async def run_futures_loop(pool: WsPool, shard_pool: MexcShardPool, shard_id: int) -> None:
    shard = shard_pool.shards[shard_id]
    backoff = make_backoff(pool.settings)
    ping_interval = pool.settings.mexc_ws_ping_interval_s
    while not shard.stop.is_set():
        symbols = shard_pool.symbols_for_shard(shard_id)
        if not symbols:
            await asyncio.sleep(0.5)
            continue
        controlled_reconnect = False
        pool.invalidate_books("mexc", set(symbols))
        try:
            async with MexcFuturesWsConnection(
                pool.settings.mexc_futures_ws_url,
                f"al_mexc_futures_{shard_id}",
            ) as connection:
                await connection.subscribe_depth(symbols)
                backoff.reset()
                if shard_pool.record_gaps and shard.disconnect_ts is not None:
                    symbols = set(shard_pool.symbols_for_shard(shard_id))
                    log_ids = pool._active_log_ids_for_symbols("mexc", symbols)
                    pool._record_gaps(
                        "mexc",
                        shard.disconnect_ts,
                        now_ms(),
                        log_ids=log_ids,
                    )
                    shard.disconnect_ts = None
                while not shard.stop.is_set():
                    try:
                        outcome = await multiplex_wait(
                            shard.stop,
                            shard.resubscribe,
                            asyncio.wait_for(connection.recv(), timeout=ping_interval),
                        )
                    except TimeoutError:
                        await connection.ping()
                        continue
                    if outcome == "stopped":
                        return
                    if outcome == "resubscribe":
                        controlled_reconnect = True
                        break
                    process_futures_message(pool, outcome)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("MEXC futures WS shard %s disconnected", shard_id)
            if shard_pool.record_gaps and shard.disconnect_ts is None:
                shard.disconnect_ts = now_ms()
            await backoff.wait(shard.stop)
            continue
        if controlled_reconnect:
            continue


async def run_spot_loop(pool: WsPool, shard_pool: MexcShardPool, shard_id: int) -> None:
    shard = shard_pool.shards[shard_id]
    backoff = make_backoff(pool.settings)
    ping_interval = pool.settings.mexc_ws_ping_interval_s
    while not shard.stop.is_set():
        symbols = shard_pool.symbols_for_shard(shard_id)
        if not symbols:
            await asyncio.sleep(0.5)
            continue
        controlled_reconnect = False
        pool.invalidate_spot_quotes("mexc", set(symbols))
        try:
            async with MexcSpotWsConnection(
                pool.settings.mexc_spot_ws_url,
                f"al_mexc_spot_{shard_id}",
            ) as connection:
                await connection.subscribe_book_tickers(symbols)
                backoff.reset()
                while not shard.stop.is_set():
                    try:
                        outcome = await multiplex_wait(
                            shard.stop,
                            shard.resubscribe,
                            asyncio.wait_for(connection.recv(), timeout=ping_interval),
                        )
                    except TimeoutError:
                        await connection.send_ping()
                        continue
                    if outcome == "stopped":
                        return
                    if outcome == "resubscribe":
                        controlled_reconnect = True
                        break
                    action = spot_control_action(outcome)
                    if action == "ignore":
                        continue
                    if action == "pong":
                        await connection.send_pong()
                        continue
                    process_spot_message(pool, outcome)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("MEXC spot WS shard %s disconnected", shard_id)
            await backoff.wait(shard.stop)
            continue
        if controlled_reconnect:
            continue


def spot_control_action(raw_message: bytes | str) -> str | None:
    if isinstance(raw_message, bytes):
        return None
    if raw_message == "ping":
        return "pong"
    try:
        message = orjson.loads(raw_message)
    except orjson.JSONDecodeError:
        return None
    if not isinstance(message, dict):
        return None
    msg = str(message.get("msg") or "")
    if msg == "PONG" or message.get("method") == "PONG":
        return "ignore"
    if msg == "ping" or message.get("method") == "ping":
        return "pong"
    if message.get("code") == 0 and "bookTicker" in msg:
        return "ignore"
    return None


def process_spot_message(pool: WsPool, raw_message: bytes | str) -> None:
    if not isinstance(raw_message, bytes):
        return
    parsed = parse_mexc_spot_book_ticker(raw_message)
    if parsed is None:
        return
    symbol, bid, ask = parsed
    if bid is None and ask is None:
        return
    pool.set_spot_quote("mexc", symbol, bid, ask, updated_at_ms=now_ms())


def process_futures_message(pool: WsPool, raw_message: str) -> None:
    try:
        message = orjson.loads(raw_message)
    except orjson.JSONDecodeError:
        logger.debug("Skipping non-JSON MEXC futures WS message")
        return
    if not isinstance(message, dict):
        return
    if str(message.get("channel") or "") == "pong":
        return
    symbol = str(message.get("symbol") or "")
    if not symbol:
        return
    state = pool._books.get(("mexc", symbol))
    if state is None:
        return
    apply_mexc_futures_depth_message(state, message)
