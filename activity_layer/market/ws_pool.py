from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase
from activity_layer.market import ws_bybit, ws_okx
from activity_layer.market.ws_loop import LoopControl, cancel_tasks, start_loop
from activity_layer.market.ws_mexc import MexcShardPool, UnassignResult
from exchanges.bybit.orderbook import orderbook_topic
from exchanges.common.orderbook_state import LiveOrderbookState


logger = logging.getLogger(__name__)

SUPPORTED_WS_EXCHANGES = frozenset({"bybit", "okx", "mexc"})


@dataclass(slots=True)
class WsBookTarget:
    watchlist_id: int
    log_id: int
    exchange: str
    perp_symbol: str
    spot_symbol: str = ""


@dataclass(slots=True)
class _Subscription:
    watchlist_id: int
    log_id: int
    exchange: str
    perp_symbol: str
    topic: str
    spot_symbol: str = ""


class WsPool:
    """Shared WebSocket orderbook pool with reconnect and recording gaps."""

    def __init__(self, settings: ActivitySettings, db: ActivityDatabase) -> None:
        self.settings = settings
        self.db = db
        self._lock = asyncio.Lock()
        self._books: dict[tuple[str, str], LiveOrderbookState] = {}
        self._subscriptions: dict[int, _Subscription] = {}
        self._symbol_refs: dict[tuple[str, str], set[int]] = {}
        self._bybit = LoopControl(stop=asyncio.Event(), resubscribe=asyncio.Event())
        self._okx = LoopControl(stop=asyncio.Event(), resubscribe=asyncio.Event())
        self._mexc_futures = MexcShardPool(
            settings,
            loop_name_prefix="al_mexc_futures_ws",
            record_gaps=True,
        )
        self._mexc_spot = MexcShardPool(
            settings,
            loop_name_prefix="al_mexc_spot_ws",
            record_gaps=False,
        )
        self._spot_quotes: dict[tuple[str, str], tuple[float | None, float | None]] = {}
        self._spot_quote_updated_at: dict[tuple[str, str], int] = {}
        self._spot_symbol_refs: dict[tuple[str, str], set[int]] = {}

    async def ensure(self, target: WsBookTarget) -> None:
        if target.exchange not in SUPPORTED_WS_EXCHANGES:
            return
        restart = False
        async with self._lock:
            key = (target.exchange, target.perp_symbol)
            if target.watchlist_id in self._subscriptions:
                return
            if target.exchange == "bybit":
                topic = orderbook_topic(target.perp_symbol, self.settings.orderbook_raw_depth)
            else:
                topic = target.perp_symbol
            self._subscriptions[target.watchlist_id] = _Subscription(
                watchlist_id=target.watchlist_id,
                log_id=target.log_id,
                exchange=target.exchange,
                perp_symbol=target.perp_symbol,
                topic=topic,
                spot_symbol=target.spot_symbol,
            )
            refs = self._symbol_refs.setdefault(key, set())
            is_new_symbol = not refs
            refs.add(target.watchlist_id)
            if is_new_symbol:
                self._books[key] = LiveOrderbookState(symbol=target.perp_symbol)
                restart = True
            if target.exchange == "bybit":
                start_loop(
                    self._bybit,
                    name="al_bybit_ws_pool",
                    coro_factory=lambda: ws_bybit.run_loop(self, self._bybit),
                    restart=restart,
                )
            elif target.exchange == "okx":
                start_loop(
                    self._okx,
                    name="al_okx_ws_pool",
                    coro_factory=lambda: ws_okx.run_loop(self, self._okx),
                    restart=restart,
                )
                if target.spot_symbol:
                    spot_key = (target.exchange, target.spot_symbol)
                    spot_refs = self._spot_symbol_refs.setdefault(spot_key, set())
                    is_new_spot = not spot_refs
                    spot_refs.add(target.watchlist_id)
                    if is_new_spot:
                        self._okx.resubscribe.set()
            else:
                self._mexc_futures.start_loop(
                    self,
                    target.perp_symbol,
                    restart=restart,
                    spot=False,
                )
                if target.spot_symbol:
                    spot_key = (target.exchange, target.spot_symbol)
                    spot_refs = self._spot_symbol_refs.setdefault(spot_key, set())
                    is_new_spot = not spot_refs
                    spot_refs.add(target.watchlist_id)
                    if is_new_spot:
                        self._mexc_spot.start_loop(
                            self,
                            target.spot_symbol,
                            restart=True,
                            spot=True,
                        )

    async def release(self, watchlist_id: int) -> None:
        exchange: str | None = None
        resubscribe = False
        spot_resubscribe = False
        spot_resubscribe_exchange: str | None = None
        mexc_futures_action: UnassignResult | None = None
        mexc_spot_action: UnassignResult | None = None
        async with self._lock:
            subscription = self._subscriptions.pop(watchlist_id, None)
            if subscription is None:
                return
            exchange = subscription.exchange
            key = (subscription.exchange, subscription.perp_symbol)
            refs = self._symbol_refs.get(key)
            if refs is not None:
                refs.discard(watchlist_id)
                if not refs:
                    self._symbol_refs.pop(key, None)
                    self._books.pop(key, None)
                    if exchange == "mexc":
                        mexc_futures_action = self._mexc_futures.unassign(subscription.perp_symbol)
                    else:
                        resubscribe = True
            if subscription.spot_symbol:
                spot_key = (subscription.exchange, subscription.spot_symbol)
                spot_refs = self._spot_symbol_refs.get(spot_key)
                if spot_refs is not None:
                    spot_refs.discard(watchlist_id)
                    if not spot_refs:
                        self._spot_symbol_refs.pop(spot_key, None)
                        self._spot_quotes.pop(spot_key, None)
                        self._spot_quote_updated_at.pop(spot_key, None)
                        spot_resubscribe_exchange = subscription.exchange
                        if exchange == "mexc":
                            mexc_spot_action = self._mexc_spot.unassign(subscription.spot_symbol)
                        else:
                            spot_resubscribe = True
        if resubscribe and exchange == "bybit":
            self._bybit.resubscribe.set()
        elif resubscribe and exchange == "okx":
            self._okx.resubscribe.set()
        elif mexc_futures_action is not None:
            await self._apply_mexc_unassign(self._mexc_futures, mexc_futures_action)
        if spot_resubscribe and spot_resubscribe_exchange == "okx":
            self._okx.resubscribe.set()
        elif mexc_spot_action is not None:
            await self._apply_mexc_unassign(self._mexc_spot, mexc_spot_action)

    async def _apply_mexc_unassign(
        self,
        shard_pool: MexcShardPool,
        action: UnassignResult,
    ) -> None:
        if action.remove_shard:
            await shard_pool.finalize_empty_shard(action.shard_id)
        elif action.resubscribe:
            shard_pool.resubscribe_shard(action.shard_id)

    async def shutdown(self) -> None:
        self._bybit.stop.set()
        self._bybit.resubscribe.set()
        self._okx.stop.set()
        self._okx.resubscribe.set()
        self._mexc_futures.stop_all()
        self._mexc_spot.stop_all()
        tasks: list[asyncio.Task[None]] = []
        if self._bybit.task is not None:
            tasks.append(self._bybit.task)
        if self._okx.task is not None:
            tasks.append(self._okx.task)
        tasks.extend(self._mexc_futures.collect_tasks())
        tasks.extend(self._mexc_spot.collect_tasks())
        await cancel_tasks(tasks)
        self._bybit.task = None
        self._okx.task = None
        self._mexc_futures.clear()
        self._mexc_spot.clear()
        self._spot_quotes.clear()
        self._spot_quote_updated_at.clear()
        self._spot_symbol_refs.clear()

    def invalidate_books(self, exchange: str, symbols: set[str] | None = None) -> None:
        for key, state in self._books.items():
            if key[0] != exchange:
                continue
            if symbols is not None and key[1] not in symbols:
                continue
            state.invalidate()

    def invalidate_spot_quotes(self, exchange: str, symbols: set[str] | None = None) -> None:
        for key in list(self._spot_quotes.keys()):
            if key[0] != exchange:
                continue
            if symbols is not None and key[1] not in symbols:
                continue
            self._spot_quotes.pop(key, None)
            self._spot_quote_updated_at.pop(key, None)

    def set_spot_quote(
        self,
        exchange: str,
        symbol: str,
        bid: float | None,
        ask: float | None,
        *,
        updated_at_ms: int,
    ) -> None:
        key = (exchange, symbol)
        self._spot_quotes[key] = (bid, ask)
        self._spot_quote_updated_at[key] = updated_at_ms

    def is_spot_quote_fresh(self, exchange: str, symbol: str, *, now_ms: int, max_age_ms: int) -> bool:
        key = (exchange, symbol)
        updated_at = self._spot_quote_updated_at.get(key)
        if updated_at is None:
            return False
        if key not in self._spot_quotes:
            return False
        return now_ms - updated_at <= max_age_ms

    def get_book(self, exchange: str, perp_symbol: str) -> LiveOrderbookState | None:
        return self._books.get((exchange, perp_symbol))

    def get_spot_quote(self, exchange: str, spot_symbol: str) -> tuple[float | None, float | None]:
        return self._spot_quotes.get((exchange, spot_symbol), (None, None))

    def _active_log_ids(self, exchange: str) -> list[int]:
        return sorted(
            {
                subscription.log_id
                for subscription in self._subscriptions.values()
                if subscription.exchange == exchange
            }
        )

    def _active_log_ids_for_symbols(self, exchange: str, symbols: set[str]) -> list[int]:
        if not symbols:
            return []
        return sorted(
            {
                subscription.log_id
                for subscription in self._subscriptions.values()
                if subscription.exchange == exchange and subscription.perp_symbol in symbols
            }
        )

    def _record_gaps(
        self,
        exchange: str,
        from_ts: int,
        to_ts: int,
        *,
        log_ids: list[int] | None = None,
    ) -> None:
        gap = {
            "from_ts": from_ts,
            "to_ts": to_ts,
            "reason": "ws_disconnect",
            "exchange": exchange,
        }
        target_log_ids = log_ids if log_ids is not None else self._active_log_ids(exchange)
        for log_id in target_log_ids:
            self.db.append_recording_gap(log_id, gap)
        logger.warning(
            "Recorded WS gap for %s: from_ts=%s to_ts=%s logs=%s",
            exchange,
            from_ts,
            to_ts,
            len(target_log_ids),
        )
