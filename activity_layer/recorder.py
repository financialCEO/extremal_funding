from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Literal

from activity_layer.batch_writer import ActivityBatchWriter
from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase
from activity_layer.market import MarketDataLayer, gather_basis
from activity_layer.models import BasisSnapshotRow, FundingSnapshotRow, MarketSample, OrderbookFeatureRow
from activity_layer.resilience import ExchangeHealthTracker, is_terminal_recorder_error
from activity_layer.telegram_notifier import TelegramNotifier
from app.utils import now_ms, parse_float


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class WatchlistTarget:
    watchlist_id: int
    activity_id: int
    activity_symbol_id: int
    exchange: str
    base_symbol: str
    spot_symbol: str
    perp_symbol: str
    activity_type: str
    recording_mode: str


class ActivityRecorder:
    def __init__(
        self,
        settings: ActivitySettings,
        db: ActivityDatabase,
        writer: ActivityBatchWriter,
        notifier: TelegramNotifier,
        *,
        exchange_health: ExchangeHealthTracker | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.writer = writer
        self.notifier = notifier
        self.exchange_health = exchange_health
        self.market = MarketDataLayer(settings, db)
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._next_funding_time: dict[int, int | None] = {}
        self._listing_started_at: dict[int, int] = {}
        self._stop_events: dict[int, asyncio.Event] = {}
        self._finalized: dict[int, bool] = {}
        self._finalize_locks: dict[int, asyncio.Lock] = {}
        self._targets: dict[int, WatchlistTarget] = {}
        self._synced_mode: dict[int, str] = {}
        self._active_transport: dict[int, Literal["rest", "ws", "ws_warmup"]] = {}
        self._transport_locks: dict[int, asyncio.Lock] = {}
        self._consecutive_errors: dict[int, int] = {}

    async def release_ws_for_exchange(self, exchange: str) -> None:
        for watchlist_id, target in list(self._targets.items()):
            if target.exchange != exchange:
                continue
            await self.market.release_ws(watchlist_id)
            self._active_transport[watchlist_id] = "rest"

    async def sync_watchlist(self, rows: list[WatchlistTarget]) -> None:
        active_ids = {row.watchlist_id for row in rows}
        for watchlist_id, task in list(self._tasks.items()):
            if watchlist_id not in active_ids:
                task.cancel()
                await self.market.release_ws(watchlist_id)
                self._tasks.pop(watchlist_id, None)
                self._targets.pop(watchlist_id, None)
                self._synced_mode.pop(watchlist_id, None)
                self._active_transport.pop(watchlist_id, None)
                self._transport_locks.pop(watchlist_id, None)
                self._consecutive_errors.pop(watchlist_id, None)
        for row in rows:
            if row.watchlist_id in self._tasks:
                continue
            self._targets[row.watchlist_id] = row
            self._synced_mode[row.watchlist_id] = row.recording_mode
            self._tasks[row.watchlist_id] = asyncio.create_task(self._record_symbol(row))

    async def shutdown(self) -> None:
        for watchlist_id, event in list(self._stop_events.items()):
            event.set()
        tasks = list(self._tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for watchlist_id in list(self._tasks.keys()):
            await self.market.release_ws(watchlist_id)
        self._tasks.clear()
        self._stop_events.clear()
        self._targets.clear()
        self._synced_mode.clear()
        self._active_transport.clear()
        self._transport_locks.clear()
        self._consecutive_errors.clear()
        logger.info("Activity recorder shutdown complete")

    def sync_recording_modes(self) -> None:
        for watchlist_id, target in list(self._targets.items()):
            if watchlist_id not in self._tasks:
                continue
            if self._finalized.get(watchlist_id):
                continue
            mode = self._resolve_mode(target)
            if self._synced_mode.get(watchlist_id) == mode:
                continue
            self.db.update_watchlist_status(
                watchlist_id,
                recording_status="active",
                recording_mode=mode,
            )
            self._synced_mode[watchlist_id] = mode
            logger.info(
                "Synced recording_mode watchlist_id=%s %s/%s mode=%s",
                watchlist_id,
                target.exchange,
                target.base_symbol,
                mode,
            )

    async def _record_symbol(self, target: WatchlistTarget) -> None:
        self._finalized[target.watchlist_id] = False
        self._stop_events[target.watchlist_id] = asyncio.Event()

        open_log = self.db.get_open_recording_log(target.activity_symbol_id)
        if open_log is not None:
            log_id = int(open_log["id"])
            self._listing_started_at[target.watchlist_id] = int(open_log["started_at"])
            logger.info(
                "Resuming recording log %s for %s/%s",
                log_id,
                target.exchange,
                target.base_symbol,
            )
        else:
            log_id = self.db.start_recording_log(
                activity_symbol_id=target.activity_symbol_id,
                exchange=target.exchange,
                recording_status="active",
                recording_mode=target.recording_mode,
            )
            self.db.update_watchlist_status(target.watchlist_id, recording_status="active")
            await self.notifier.notify(
                notification_type="recording_started",
                message=(
                    f"Activity recording started\n"
                    f"exchange={target.exchange}\n"
                    f"base={target.base_symbol}\n"
                    f"spot={target.spot_symbol}\n"
                    f"perp={target.perp_symbol}\n"
                    f"mode={target.recording_mode}"
                ),
                activity_id=target.activity_id,
                activity_symbol_id=target.activity_symbol_id,
                exchange=target.exchange,
            )
            self._listing_started_at[target.watchlist_id] = now_ms()

        try:
            await asyncio.gather(
                self._orderbook_loop(target, log_id),
                self._basis_loop(target, log_id),
                self._funding_loop(target, log_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Unexpected activity recorder failure for %s/%s",
                target.exchange,
                target.base_symbol,
            )
            if not self._finalized.get(target.watchlist_id):
                await self._fail_recording(
                    target,
                    log_id,
                    reason="unexpected_recorder_error",
                )
        finally:
            await self.market.release_ws(target.watchlist_id)
            self._tasks.pop(target.watchlist_id, None)
            self._stop_events.pop(target.watchlist_id, None)
            self._finalized.pop(target.watchlist_id, None)
            self._finalize_locks.pop(target.watchlist_id, None)
            self._listing_started_at.pop(target.watchlist_id, None)
            self._next_funding_time.pop(target.watchlist_id, None)
            self._targets.pop(target.watchlist_id, None)
            self._synced_mode.pop(target.watchlist_id, None)
            self._active_transport.pop(target.watchlist_id, None)
            self._transport_locks.pop(target.watchlist_id, None)
            self._consecutive_errors.pop(target.watchlist_id, None)

    def _exchange_available(self, exchange: str) -> bool:
        if self.exchange_health is None:
            return True
        return self.exchange_health.is_available(exchange)

    def _record_tick_success(self, watchlist_id: int) -> None:
        self._consecutive_errors[watchlist_id] = 0

    async def _handle_tick_error(
        self,
        target: WatchlistTarget,
        log_id: int,
        exc: BaseException,
        *,
        loop_name: str,
    ) -> bool:
        """Handle a tick error. Return True when recording should stop."""
        if self._finalized.get(target.watchlist_id):
            return True
        watchlist_id = target.watchlist_id
        ts = now_ms()
        self.db.append_recording_gap(
            log_id,
            {
                "from_ts": ts,
                "to_ts": ts,
                "reason": "tick_error",
                "loop": loop_name,
                "error": type(exc).__name__,
                "exchange": target.exchange,
            },
        )
        if is_terminal_recorder_error(exc):
            logger.error(
                "Terminal recorder error watchlist_id=%s %s/%s loop=%s: %s",
                watchlist_id,
                target.exchange,
                target.base_symbol,
                loop_name,
                exc,
            )
            await self._fail_recording(target, log_id, reason=f"terminal_error:{type(exc).__name__}")
            return True

        count = self._consecutive_errors.get(watchlist_id, 0) + 1
        self._consecutive_errors[watchlist_id] = count
        logger.warning(
            "Transient recorder error watchlist_id=%s %s/%s loop=%s count=%s: %s",
            watchlist_id,
            target.exchange,
            target.base_symbol,
            loop_name,
            count,
            exc,
        )
        if count >= self.settings.recorder_max_consecutive_errors:
            await self._fail_recording(
                target,
                log_id,
                reason=f"consecutive_errors:{count}",
            )
            return True
        return False

    async def _fail_recording(self, target: WatchlistTarget, log_id: int, reason: str) -> None:
        lock = self._finalize_locks.setdefault(target.watchlist_id, asyncio.Lock())
        async with lock:
            if self._finalized.get(target.watchlist_id):
                return
            self._finalized[target.watchlist_id] = True
            self._stop_events[target.watchlist_id].set()
            self.db.complete_recording_log(log_id, recording_status="failed")
            self.db.update_watchlist_status(target.watchlist_id, recording_status="failed")
            await self.notifier.notify(
                notification_type="recording_failed",
                message=(
                    f"Activity recording failed\n"
                    f"exchange={target.exchange}\n"
                    f"base={target.base_symbol}\n"
                    f"reason={reason}"
                ),
                activity_id=target.activity_id,
                activity_symbol_id=target.activity_symbol_id,
                exchange=target.exchange,
            )
            logger.error(
                "Recording failed for %s/%s: %s",
                target.exchange,
                target.base_symbol,
                reason,
            )

    async def _sync_ws_transport(
        self,
        target: WatchlistTarget,
        log_id: int,
    ) -> Literal["rest", "ws", "ws_warmup"]:
        """Ensure or release WS subscription on transport transitions (thread-safe for parallel loops)."""
        lock = self._transport_locks.setdefault(target.watchlist_id, asyncio.Lock())
        async with lock:
            new_transport = self._resolve_transport(target)
            old_transport = self._active_transport.get(target.watchlist_id, "rest")
            needs_ws = new_transport in ("ws", "ws_warmup")
            had_ws = old_transport in ("ws", "ws_warmup")
            if needs_ws and not had_ws:
                await self.market.ensure_ws(target, log_id)
            elif not needs_ws and had_ws:
                await self.market.release_ws(target.watchlist_id)
            self._active_transport[target.watchlist_id] = new_transport
            return new_transport

    async def _wait_if_exchange_down(self, target: WatchlistTarget, log_id: int) -> bool:
        """Return True when tick should be skipped because the exchange is down."""
        if self._exchange_available(target.exchange):
            return False
        if await self._check_and_finalize(target, log_id):
            return True
        await self._interruptible_sleep(target.watchlist_id, self.settings.daemon_loop_interval_s)
        return True

    async def _handle_loop_tick_error(
        self,
        target: WatchlistTarget,
        log_id: int,
        exc: BaseException,
        *,
        loop_name: str,
    ) -> bool:
        """Return True when the loop should stop after a tick error."""
        if isinstance(exc, asyncio.CancelledError):
            raise exc
        return await self._handle_tick_error(target, log_id, exc, loop_name=loop_name)

    async def _orderbook_loop(self, target: WatchlistTarget, log_id: int) -> None:
        while not self._finalized.get(target.watchlist_id):
            if await self._check_and_finalize(target, log_id):
                return
            if await self._wait_if_exchange_down(target, log_id):
                continue
            mode = self._resolve_mode(target)
            interval = self._orderbook_interval(mode)
            try:
                transport = await self._sync_ws_transport(target, log_id)
                read_transport: Literal["rest", "ws", "ws_warmup"] = (
                    "rest" if transport == "ws_warmup" else transport
                )
                ts = now_ms()
                t0 = time.perf_counter()
                tick = await self.market.build_orderbook_tick(
                    activity_symbol_id=target.activity_symbol_id,
                    ts=ts,
                    exchange=target.exchange,
                    perp_symbol=target.perp_symbol,
                    transport=read_transport,
                )
                compute_ms = (time.perf_counter() - t0) * 1000
                if compute_ms > interval * 1000 * self.settings.ws_compute_warn_ratio:
                    logger.warning(
                        "Orderbook tick slow watchlist_id=%s %s/%s compute_ms=%.1f interval=%.1fs",
                        target.watchlist_id,
                        target.exchange,
                        target.base_symbol,
                        compute_ms,
                        interval,
                    )
                features = tick.features
                raw_row = tick.raw_row
                feature_row = OrderbookFeatureRow(
                    activity_symbol_id=target.activity_symbol_id,
                    ts=ts,
                    exchange=target.exchange,
                    best_bid=parse_float(features.get("best_bid")),
                    best_ask=parse_float(features.get("best_ask")),
                    mid=parse_float(features.get("mid")),
                    spread_bps=parse_float(features.get("spread_bps")),
                    depth_bid_25bps=parse_float(features.get("depth_bid_25bps")),
                    depth_ask_25bps=parse_float(features.get("depth_ask_25bps")),
                    impact_buy_500=parse_float(features.get("impact_buy_500")),
                    impact_sell_500=parse_float(features.get("impact_sell_500")),
                    impact_buy_1000=parse_float(features.get("impact_buy_1000")),
                    impact_sell_1000=parse_float(features.get("impact_sell_1000")),
                )
                await self.writer.enqueue(MarketSample(kind="orderbook_raw", row=raw_row))
                await self.writer.enqueue(MarketSample(kind="orderbook", row=feature_row))
                self.db.touch_recording_log(log_id)
                self._record_tick_success(target.watchlist_id)
            except Exception as exc:
                if await self._handle_loop_tick_error(target, log_id, exc, loop_name="orderbook"):
                    return
            if await self._check_and_finalize(target, log_id):
                return
            await self._interruptible_sleep(target.watchlist_id, interval)

    async def _basis_loop(self, target: WatchlistTarget, log_id: int) -> None:
        while not self._finalized.get(target.watchlist_id):
            if await self._check_and_finalize(target, log_id):
                return
            if await self._wait_if_exchange_down(target, log_id):
                continue
            mode = self._resolve_mode(target)
            interval = self._basis_interval(mode)
            try:
                transport = await self._sync_ws_transport(target, log_id)
                read_transport: Literal["rest", "ws", "ws_warmup"] = (
                    "rest" if transport == "ws_warmup" else transport
                )
                ts = now_ms()
                spot_mid, perp_mid, basis, basis_bps = await gather_basis(
                    self.market,
                    target.exchange,
                    target.spot_symbol,
                    target.perp_symbol,
                    transport=read_transport,
                )
                basis_row = BasisSnapshotRow(
                    activity_symbol_id=target.activity_symbol_id,
                    ts=ts,
                    exchange=target.exchange,
                    spot_mid=spot_mid,
                    perp_mid=perp_mid,
                    basis=basis,
                    basis_bps=basis_bps,
                )
                await self.writer.enqueue(MarketSample(kind="basis", row=basis_row))
                self.db.touch_recording_log(log_id)
                self._record_tick_success(target.watchlist_id)
            except Exception as exc:
                if await self._handle_loop_tick_error(target, log_id, exc, loop_name="basis"):
                    return
            if await self._check_and_finalize(target, log_id):
                return
            await self._interruptible_sleep(target.watchlist_id, interval)

    async def _funding_loop(self, target: WatchlistTarget, log_id: int) -> None:
        while not self._finalized.get(target.watchlist_id):
            if await self._check_and_finalize(target, log_id):
                return
            if await self._wait_if_exchange_down(target, log_id):
                continue
            mode = self._resolve_mode(target)
            interval = self._funding_interval(mode)
            try:
                ts = now_ms()
                fetched_rate, fetched_next_funding, _ = await self.market.fetch_funding(
                    target.exchange,
                    target.perp_symbol,
                )
                self._next_funding_time[target.watchlist_id] = fetched_next_funding
                funding_row = FundingSnapshotRow(
                    target.activity_symbol_id,
                    ts,
                    target.exchange,
                    fetched_rate,
                    fetched_next_funding,
                )
                await self.writer.enqueue(MarketSample(kind="funding", row=funding_row))
                self.db.touch_recording_log(log_id)
                if (
                    fetched_rate is not None
                    and abs(fetched_rate) >= self.settings.extreme_funding_threshold
                ):
                    await self.notifier.notify(
                        notification_type="extreme_funding_detected",
                        message=(
                            f"Extreme funding detected\n"
                            f"exchange={target.exchange}\n"
                            f"symbol={target.perp_symbol}\n"
                            f"funding_rate={fetched_rate:.6f}"
                        ),
                        activity_id=target.activity_id,
                        activity_symbol_id=target.activity_symbol_id,
                        exchange=target.exchange,
                    )
                self._record_tick_success(target.watchlist_id)
            except Exception as exc:
                if await self._handle_loop_tick_error(target, log_id, exc, loop_name="funding"):
                    return
            if await self._check_and_finalize(target, log_id):
                return
            await self._interruptible_sleep(target.watchlist_id, interval)

    def _stop_reason(self, target: WatchlistTarget) -> str | None:
        if target.activity_type == "listing":
            listing_started = self._listing_started_at.get(target.watchlist_id, now_ms())
            duration_ms = int(self.settings.listing_launch_duration_s * 1000)
            if now_ms() - listing_started >= duration_ms:
                return "listing_launch_expired"
            return None

        end_time = self.db.get_activity_end_time_for_symbol(target.activity_symbol_id)
        if end_time is not None and end_time <= now_ms():
            return "campaign_ended"
        return None

    async def _check_and_finalize(self, target: WatchlistTarget, log_id: int) -> bool:
        if self._finalized.get(target.watchlist_id):
            return True
        reason = self._stop_reason(target)
        if reason is None:
            return False
        await self._finalize_recording(target, log_id, reason)
        return True

    async def _finalize_recording(self, target: WatchlistTarget, log_id: int, reason: str) -> None:
        lock = self._finalize_locks.setdefault(target.watchlist_id, asyncio.Lock())
        async with lock:
            if self._finalized.get(target.watchlist_id):
                return
            self._finalized[target.watchlist_id] = True
            self._stop_events[target.watchlist_id].set()

            self.db.complete_recording_log(log_id)
            self.db.update_watchlist_status(target.watchlist_id, recording_status="completed")
            await self.notifier.notify(
                notification_type="recording_completed",
                message=(
                    f"#recording_completed #{target.exchange} #{target.base_symbol}\n"
                    f"#activity_id_{target.activity_id} "
                    f"#activity_type_{target.activity_type}\n"
                    f"reason={reason}\n"
                    f"exchange={target.exchange}\n"
                    f"base={target.base_symbol}"
                ),
                activity_id=target.activity_id,
                activity_symbol_id=target.activity_symbol_id,
                exchange=target.exchange,
            )
            logger.info(
                "Recording completed for %s/%s: %s",
                target.exchange,
                target.base_symbol,
                reason,
            )

    async def _interruptible_sleep(self, watchlist_id: int, seconds: float) -> None:
        if self._finalized.get(watchlist_id):
            return
        event = self._stop_events[watchlist_id]
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except TimeoutError:
            return

    def _supports_ws(self, exchange: str) -> bool:
        return exchange in ("bybit", "okx", "mexc")

    def _should_warmup_ws(self, target: WatchlistTarget) -> bool:
        if not self._supports_ws(target.exchange):
            return False
        if self._resolve_mode(target) != "normal":
            return False
        next_funding = self._next_funding_time.get(target.watchlist_id)
        if next_funding is None:
            return False
        funding_window_start = next_funding - int(self.settings.funding_window_before_s * 1000)
        warmup_start = funding_window_start - int(self.settings.ws_warmup_before_s * 1000)
        now = now_ms()
        return warmup_start <= now < funding_window_start

    def _resolve_transport(self, target: WatchlistTarget) -> Literal["rest", "ws", "ws_warmup"]:
        if not self._supports_ws(target.exchange):
            return "rest"
        mode = self._resolve_mode(target)
        if mode in ("listing_launch", "funding_window"):
            return "ws"
        if self._should_warmup_ws(target):
            return "ws_warmup"
        return "rest"

    def _resolve_mode(self, target: WatchlistTarget) -> str:
        if target.activity_type == "unclassified":
            return "unclassified_low_priority"
        listing_started = self._listing_started_at.get(target.watchlist_id, now_ms())
        if target.activity_type == "listing" and now_ms() - listing_started <= int(
            self.settings.listing_launch_duration_s * 1000
        ):
            return "listing_launch"
        next_funding = self._next_funding_time.get(target.watchlist_id)
        if next_funding is not None:
            delta_ms = next_funding - now_ms()
            before_ms = int(self.settings.funding_window_before_s * 1000)
            after_ms = int(self.settings.funding_window_after_s * 1000)
            if -after_ms <= delta_ms <= before_ms:
                return "funding_window"
        return "normal"

    def _orderbook_interval(self, mode: str) -> float:
        if mode == "funding_window":
            return self.settings.funding_window_orderbook_interval_s
        if mode == "listing_launch":
            return self.settings.listing_launch_orderbook_interval_s
        return self.settings.normal_orderbook_interval_s

    def _basis_interval(self, mode: str) -> float:
        if mode == "funding_window":
            return self.settings.funding_window_basis_interval_s
        if mode == "listing_launch":
            return self.settings.listing_launch_basis_interval_s
        return self.settings.normal_basis_interval_s

    def _funding_interval(self, mode: str) -> float:
        if mode == "funding_window":
            return self.settings.funding_window_funding_interval_s
        if mode == "listing_launch":
            return self.settings.listing_launch_funding_interval_s
        return self.settings.normal_funding_interval_s
