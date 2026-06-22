from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timedelta

import orjson

from app.config import settings
from app.db import Database
from app.exchanges.bybit_rest_client import BybitRestClient
from app.exchanges.bybit_scanner import FundingScanner
from app.exchanges.bybit_ws_client import websocket_reader
from app.exchanges.gate_discovery import GateFundingDiscovery
from app.exchanges.gate_full_refresh import GateFullRefresh
from app.exchanges.okx_rest_client import OkxRestClient
from app.exchanges.okx_scanner import OkxFundingScanner
from app.models import FundingEvent
from app.recorder import FundingRecorder
from app.utils import now_ms, parse_float, setup_logging


logger = logging.getLogger(__name__)


class FundingDaemon:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.enabled_exchanges = set(settings.enabled_exchanges)
        self.active_recordings: dict[int, asyncio.Task[None]] = {}
        self.active_recording_exchanges: dict[int, str] = {}
        self.last_scan_ms = 0
        self.last_drop_check_ms = now_ms()
        self.rescan_requested_by_exchange: set[str] = set(self.enabled_exchanges)
        self.next_hourly_scan_at = _next_hourly_scan_time()
        self.watchlist_symbols: set[str] = set()
        self.watchlist_stop_event: asyncio.Event | None = None
        self.watchlist_tasks: dict[str, asyncio.Task[None]] = {}
        self.background_stop_event = asyncio.Event()
        self.gate_discovery_task: asyncio.Task[None] | None = None
        self.gate_full_refresh_task: asyncio.Task[None] | None = None

    async def run(self) -> None:
        self.db.init_schema()
        logger.info("Funding daemon started")
        logger.info("Enabled exchanges: %s", sorted(self.enabled_exchanges))
        logger.info("Initial scan will run now")

        self._start_background_tasks()
        try:
            while True:
                await self._maybe_scan()
                self._cleanup_finished_recordings()
                await self._start_ready_recordings()
                await self._maybe_request_rescan_after_drop()
                if "gate" in self.enabled_exchanges:
                    self._restart_gate_discovery_if_needed()
                await asyncio.sleep(settings.daemon_loop_interval_s)
        finally:
            await self._stop_background_tasks()

    async def _maybe_scan(self) -> None:
        current_ms = now_ms()
        current_time = datetime.now()
        hourly_scan_due = current_time >= self.next_hourly_scan_at
        debounce_passed = (
            current_ms - self.last_scan_ms
        ) >= int(settings.scan_rescan_min_interval_s * 1000)

        if not self.rescan_requested_by_exchange and not hourly_scan_due:
            return
        if self.last_scan_ms and not hourly_scan_due and not debounce_passed:
            return

        reason = "hourly" if hourly_scan_due else "requested"
        requested = (
            set(self.enabled_exchanges)
            if hourly_scan_due
            else set(self.rescan_requested_by_exchange) & self.enabled_exchanges
        )
        logger.info("Running exchange scans, reason=%s exchanges=%s", reason, sorted(requested))
        try:
            if "bybit" in requested:
                await self._scan_bybit()
            if "okx" in requested:
                await self._scan_okx()
            if "gate" in requested:
                self._start_gate_full_refresh_if_needed()
        finally:
            self.last_scan_ms = now_ms()
            self.rescan_requested_by_exchange.difference_update(requested - {"gate"})
            await self._restart_watchlist_ticker_if_needed()
            if hourly_scan_due:
                self.next_hourly_scan_at = _next_hourly_scan_time(after=current_time + timedelta(minutes=1))
                logger.info("Next hourly scan scheduled at %s", self.next_hourly_scan_at)

    async def _scan_bybit(self) -> None:
        try:
            async with BybitRestClient(settings) as rest:
                scanner = FundingScanner(settings, self.db, rest)
                result = await scanner.scan_once(top_limit=10)
            logger.info(
                "Bybit scan result: added_or_updated=%s dropped=%s observed=%s",
                result.added_or_updated,
                result.dropped,
                result.observed,
            )
        except Exception:
            logger.exception("Bybit scan failed")

    async def _scan_okx(self) -> None:
        try:
            async with OkxRestClient(settings) as rest:
                scanner = OkxFundingScanner(settings, self.db, rest)
                result = await scanner.scan_once(top_limit=10)
            logger.info(
                "OKX scan result: added_or_updated=%s dropped=%s observed=%s",
                result.added_or_updated,
                result.dropped,
                result.observed,
            )
        except Exception:
            logger.exception("OKX scan failed")

    def _start_gate_full_refresh_if_needed(self) -> None:
        if "gate" not in self.enabled_exchanges:
            self.rescan_requested_by_exchange.discard("gate")
            return
        if self.gate_full_refresh_task is not None and not self.gate_full_refresh_task.done():
            logger.info("Gate full refresh already running; keeping current task")
            self.rescan_requested_by_exchange.discard("gate")
            return
        self.rescan_requested_by_exchange.discard("gate")
        self.gate_full_refresh_task = asyncio.create_task(self._run_gate_full_refresh())
        logger.info("Gate full refresh task started")

    async def _run_gate_full_refresh(self) -> None:
        try:
            result = await GateFullRefresh(settings, self.db).run_once()
            logger.info(
                "Gate full refresh result: received=%s added_or_updated=%s observed=%s",
                result.received,
                result.added_or_updated,
                result.observed,
            )
            await self._restart_gate_discovery_now()
        except Exception:
            logger.exception("Gate full refresh failed")
            if "gate" in self.enabled_exchanges:
                self.rescan_requested_by_exchange.add("gate")

    async def _start_ready_recordings(self) -> None:
        current_ms = now_ms()
        events = self.db.get_ready_events(current_ms, lookahead_s=settings.capture_pre_window_s)
        for event in events:
            if event.exchange not in self.enabled_exchanges:
                continue
            if event.id in self.active_recordings:
                continue
            if event.exchange == "gate" and self._active_recording_count("gate") >= settings.gate_max_active_recorders:
                logger.warning(
                    "Gate recorder limit reached; event_id=%s symbol=%s waits",
                    event.id,
                    event.symbol,
                )
                continue
            if event.exchange == "okx" and self._active_recording_count("okx") >= settings.okx_max_active_recorders:
                logger.warning(
                    "OKX recorder limit reached; event_id=%s symbol=%s waits",
                    event.id,
                    event.symbol,
                )
                continue
            if current_ms > event.next_funding_ts + int(settings.capture_post_window_s * 1000):
                continue
            self.active_recordings[event.id] = asyncio.create_task(self._record_one_event(event))
            self.active_recording_exchanges[event.id] = event.exchange
            logger.info(
                "Started recorder for exchange=%s event_id=%s symbol=%s next_funding_ts=%s",
                event.exchange,
                event.id,
                event.symbol,
                event.next_funding_ts,
            )

    async def _record_one_event(self, event: FundingEvent) -> None:
        try:
            recorder = FundingRecorder(settings, self.db)
            await recorder.record_events([event])
        except Exception:
            logger.exception("Recorder failed for event_id=%s symbol=%s", event.id, event.symbol)
            self.db.update_event_status(event.id, "ERROR_API", "recorder task failed")
        finally:
            if event.exchange in self.enabled_exchanges:
                self.rescan_requested_by_exchange.add(event.exchange)

    def _cleanup_finished_recordings(self) -> None:
        finished_event_ids = [
            event_id for event_id, task in self.active_recordings.items() if task.done()
        ]
        for event_id in finished_event_ids:
            task = self.active_recordings.pop(event_id)
            self.active_recording_exchanges.pop(event_id, None)
            if task.exception() is not None:
                logger.error("Recording task finished with error for event_id=%s", event_id)
            else:
                logger.info("Recording task finished for event_id=%s", event_id)

    async def _maybe_request_rescan_after_drop(self) -> None:
        dropped_exchanges = await asyncio.to_thread(self.db.get_dropped_exchanges_after, self.last_drop_check_ms)
        self.last_drop_check_ms = now_ms()
        if dropped_exchanges:
            enabled_dropped = dropped_exchanges & self.enabled_exchanges
            if enabled_dropped:
                logger.info(
                    "Detected dropped events; rescan requested for exchanges=%s",
                    sorted(enabled_dropped),
                )
                self.rescan_requested_by_exchange.update(enabled_dropped)

    async def _restart_watchlist_ticker_if_needed(self) -> None:
        if "bybit" not in self.enabled_exchanges:
            await self._stop_watchlist_ticker()
            self.watchlist_symbols = set()
            return
        symbols = self.db.get_active_symbols(exchange="bybit")
        if symbols == self.watchlist_symbols:
            return

        await self._stop_watchlist_ticker()
        self.watchlist_symbols = symbols
        if not symbols:
            logger.info("Watchlist ticker is idle: no active symbols")
            return

        self.watchlist_stop_event = asyncio.Event()
        for symbol in sorted(symbols):
            self.watchlist_tasks[symbol] = asyncio.create_task(
                self._watchlist_ticker_loop(symbol, self.watchlist_stop_event)
            )
        logger.info("Watchlist ticker started with %s per-symbol connections", len(symbols))

    async def _stop_watchlist_ticker(self) -> None:
        if self.watchlist_stop_event is not None:
            self.watchlist_stop_event.set()
        for task in self.watchlist_tasks.values():
            task.cancel()
        if self.watchlist_tasks:
            await asyncio.gather(*self.watchlist_tasks.values(), return_exceptions=True)
        self.watchlist_stop_event = None
        self.watchlist_tasks = {}

    async def _watchlist_ticker_loop(self, symbol: str, stop_event: asyncio.Event) -> None:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=settings.queue_maxsize)
        topics = [f"tickers.{symbol}"]
        reader_task = asyncio.create_task(
            websocket_reader(settings, f"watchlist_ticker:{symbol}", topics, queue, stop_event)
        )
        already_dropped = False
        try:
            while not stop_event.is_set():
                try:
                    raw_message = await asyncio.wait_for(queue.get(), timeout=1.0)
                except TimeoutError:
                    continue
                try:
                    message = orjson.loads(raw_message)
                    data = message.get("data")
                    if not isinstance(data, dict):
                        continue
                    message_symbol = str(data.get("symbol") or "")
                    funding_rate = parse_float(data.get("fundingRate"))
                    if message_symbol != symbol or funding_rate is None:
                        continue
                    if already_dropped:
                        continue
                    if abs(funding_rate) < settings.funding_exit_threshold:
                        reason = (
                            f"WS watchlist funding {funding_rate:.6f} dropped below "
                            f"{settings.funding_exit_threshold:.6f}"
                        )
                        affected = await asyncio.to_thread(self.db.mark_symbol_dropped, symbol, reason, "bybit")
                        if affected:
                            already_dropped = True
                            logger.info("Watchlist dropped %s: %s", symbol, reason)
                            self.rescan_requested_by_exchange.add("bybit")
                except Exception:
                    logger.exception("Failed to process watchlist ticker message")
                finally:
                    queue.task_done()
        finally:
            stop_event.set()
            reader_task.cancel()
            await asyncio.gather(reader_task, return_exceptions=True)

    def _start_background_tasks(self) -> None:
        if "gate" not in self.enabled_exchanges:
            return
        self.gate_discovery_task = asyncio.create_task(
            GateFundingDiscovery(settings, self.db).run(self.background_stop_event)
        )

    def _restart_gate_discovery_if_needed(self) -> None:
        if "gate" not in self.enabled_exchanges:
            return
        if self.gate_discovery_task is None:
            self._start_background_tasks()
            return
        if not self.gate_discovery_task.done():
            return
        error = self.gate_discovery_task.exception()
        if error is not None:
            logger.error("Gate discovery task failed: %r", error)
        logger.info("Restarting Gate discovery task")
        self.gate_discovery_task = asyncio.create_task(
            GateFundingDiscovery(settings, self.db).run(self.background_stop_event)
        )

    async def _restart_gate_discovery_now(self) -> None:
        if "gate" not in self.enabled_exchanges or self.background_stop_event.is_set():
            return
        if self.gate_discovery_task is not None:
            self.gate_discovery_task.cancel()
            await asyncio.gather(self.gate_discovery_task, return_exceptions=True)
        self.gate_discovery_task = asyncio.create_task(
            GateFundingDiscovery(settings, self.db).run(self.background_stop_event)
        )
        logger.info("Gate discovery restarted after full refresh")

    async def _stop_background_tasks(self) -> None:
        self.background_stop_event.set()
        await self._stop_watchlist_ticker()
        if self.gate_discovery_task is not None:
            self.gate_discovery_task.cancel()
            await asyncio.gather(self.gate_discovery_task, return_exceptions=True)
        if self.gate_full_refresh_task is not None:
            self.gate_full_refresh_task.cancel()
            await asyncio.gather(self.gate_full_refresh_task, return_exceptions=True)

    def _active_recording_count(self, exchange: str) -> int:
        return sum(1 for value in self.active_recording_exchanges.values() if value == exchange)


def _next_hourly_scan_time(after: datetime | None = None) -> datetime:
    base_time = after or datetime.now()
    candidate = base_time.replace(
        minute=settings.scan_hourly_minute,
        second=0,
        microsecond=0,
    )
    if candidate <= base_time:
        candidate += timedelta(hours=1)
    return candidate


def main() -> None:
    parser = argparse.ArgumentParser(description="Run continuous extreme funding watcher/recorder.")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    setup_logging(args.log_level)

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.db_path)

    try:
        asyncio.run(FundingDaemon(db).run())
    except KeyboardInterrupt:
        logger.info("Funding daemon stopped by user")


if __name__ == "__main__":
    main()
