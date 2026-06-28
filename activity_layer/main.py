from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import httpx
from loguru import logger

from activity_layer.activity_filter import is_listing_recording_ready, should_reject_activity
from activity_layer.batch_writer import ActivityBatchWriter, BatchWriterFatalError
from activity_layer.classifier import classify_activity
from activity_layer.config import settings
from activity_layer.db import ActivityDatabase
from activity_layer.exchange_announcements.bybit_announcements import BybitAnnouncementClient
from activity_layer.exchange_announcements.mexc_announcements import MexcAnnouncementClient
from activity_layer.exchange_announcements.okx_announcements import OkxAnnouncementClient
from activity_layer.instrument_resolver import InstrumentResolver
from activity_layer.models import RawActivity, ResolvedInstrument
from activity_layer.recorder import ActivityRecorder, WatchlistTarget
from activity_layer.resilience import ExchangeHealthTracker, run_guarded_loop
from activity_layer.telegram_notifier import TelegramNotifier
from exchanges.common.reconnect import ReconnectBackoff


def _resolved_for_listing_activity(
    resolved: ResolvedInstrument,
    activity_type: str,
) -> ResolvedInstrument:
    if resolved.recording_enabled or activity_type != "listing":
        return resolved
    return ResolvedInstrument(
        exchange=resolved.exchange,
        base_symbol=resolved.base_symbol,
        spot_symbol=resolved.spot_symbol,
        perp_symbol=resolved.perp_symbol,
        has_spot=resolved.has_spot,
        has_perp=resolved.has_perp,
        status="waiting_for_instrument",
        recording_enabled=False,
    )


class _InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame_depth = 6
        logger.opt(depth=frame_depth, exception=record.exc_info).log(level, record.getMessage())


def configure_logging(level: str = "INFO") -> None:
    logger.remove()
    logger.add(
        sys.stdout,
        level=level.upper(),
        format="{time:YYYY-MM-DD HH:mm:ss} | {level:<8} | {name}:{function}:{line} | {message}",
    )
    logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)


class ActivityDaemon:
    def __init__(self, db: ActivityDatabase) -> None:
        self.db = db
        self.resolver = InstrumentResolver(settings)
        self.notifier = TelegramNotifier(settings, db)
        self.writer = ActivityBatchWriter(settings, db)
        self.exchange_health = ExchangeHealthTracker(settings)
        self.recorder = ActivityRecorder(
            settings,
            db,
            self.writer,
            self.notifier,
            exchange_health=self.exchange_health,
        )
        self._clients = {
            "bybit": BybitAnnouncementClient(settings),
            "okx": OkxAnnouncementClient(settings),
            "mexc": MexcAnnouncementClient(settings),
        }
        self._stop_event = asyncio.Event()

    async def run(self) -> None:
        self.db.init_schema()
        logger.info("Activity Layer daemon started")
        logger.info("Database: {}", settings.db_path)
        logger.info("Enabled exchanges: {}", sorted(settings.enabled_exchanges))
        self._stop_event.clear()
        writer_task = asyncio.create_task(self._run_batch_writer(), name="batch_writer")
        background_tasks = [
            asyncio.create_task(self._instrument_refresh_loop(), name="instrument_refresh"),
            asyncio.create_task(self._announcement_poll_loop(), name="announcement_poll"),
            asyncio.create_task(self._watchlist_sync_loop(), name="watchlist_sync"),
            asyncio.create_task(self._recording_mode_sync_loop(), name="recording_mode_sync"),
        ]
        try:
            await asyncio.gather(writer_task, *background_tasks)
        finally:
            await self._graceful_shutdown(writer_task, background_tasks)

    async def _run_batch_writer(self) -> None:
        try:
            await self.writer.start(self._stop_event)
        except BatchWriterFatalError as exc:
            await self._notify_batch_writer_fatal(exc)
            raise

    async def _notify_batch_writer_fatal(self, exc: BatchWriterFatalError) -> None:
        cause = exc.cause
        cause_text = f"{type(cause).__name__}: {cause}" if cause is not None else "unknown"
        await self.notifier.notify(
            notification_type="batch_writer_fatal",
            message=(
                "Activity batch writer stopped — market data is not being persisted\n"
                f"consecutive_flush_failures={exc.consecutive_flush_failures}\n"
                f"queue_size={exc.queue_size}\n"
                f"buffered_rows={exc.buffered_rows}\n"
                f"last_error={cause_text}\n"
                "daemon shutting down"
            ),
        )
        logger.critical("Batch writer fatal: %s", exc)

    async def _graceful_shutdown(
        self,
        writer_task: asyncio.Task[None],
        background_tasks: list[asyncio.Task[None]],
    ) -> None:
        logger.info("Activity Layer graceful shutdown started")
        await self.recorder.shutdown()
        await self.writer.shutdown()
        self._stop_event.set()
        for task in background_tasks:
            task.cancel()
        await asyncio.gather(writer_task, *background_tasks, return_exceptions=True)
        logger.info("Activity Layer graceful shutdown complete")

    async def _interruptible_sleep(self, seconds: float) -> None:
        if self._stop_event.is_set():
            return
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        except TimeoutError:
            return

    async def _instrument_refresh_loop(self) -> None:
        loop_backoff = ReconnectBackoff(
            initial_s=settings.daemon_loop_error_backoff_initial_s,
            max_s=settings.daemon_loop_error_backoff_max_s,
        )
        await run_guarded_loop(
            "instrument_refresh",
            self._stop_event,
            settings.instrument_refresh_interval_s,
            self._refresh_instruments_isolated,
            interruptible_sleep=self._interruptible_sleep,
            error_backoff=loop_backoff,
        )

    async def _announcement_poll_loop(self) -> None:
        loop_backoff = ReconnectBackoff(
            initial_s=settings.daemon_loop_error_backoff_initial_s,
            max_s=settings.daemon_loop_error_backoff_max_s,
        )
        await run_guarded_loop(
            "announcement_poll",
            self._stop_event,
            settings.announcement_poll_interval_s,
            self._poll_announcements,
            interruptible_sleep=self._interruptible_sleep,
            error_backoff=loop_backoff,
        )

    async def _watchlist_sync_loop(self) -> None:
        loop_backoff = ReconnectBackoff(
            initial_s=settings.daemon_loop_error_backoff_initial_s,
            max_s=settings.daemon_loop_error_backoff_max_s,
        )
        await run_guarded_loop(
            "watchlist_sync",
            self._stop_event,
            settings.daemon_loop_interval_s,
            self._sync_recorders,
            interruptible_sleep=self._interruptible_sleep,
            error_backoff=loop_backoff,
        )

    async def _recording_mode_sync_loop(self) -> None:
        loop_backoff = ReconnectBackoff(
            initial_s=settings.daemon_loop_error_backoff_initial_s,
            max_s=settings.daemon_loop_error_backoff_max_s,
        )
        await run_guarded_loop(
            "recording_mode_sync",
            self._stop_event,
            settings.recording_mode_sync_interval_s,
            self._sync_recording_modes_safe,
            interruptible_sleep=self._interruptible_sleep,
            error_backoff=loop_backoff,
        )

    async def _sync_recording_modes_safe(self) -> None:
        self.recorder.sync_recording_modes()

    async def _refresh_instruments_isolated(self) -> None:
        timeout = settings.http_timeout_s
        async with httpx.AsyncClient(timeout=timeout) as client:
            for exchange in sorted(settings.enabled_exchanges):
                if not self.exchange_health.is_available(exchange):
                    logger.info("Skipping instrument refresh for down exchange %s", exchange)
                    continue
                try:
                    await self.resolver.refresh_exchange(exchange, client)
                except Exception:
                    logger.exception("%s instrument refresh failed", exchange)
                    if self.exchange_health.record_failure(exchange):
                        await self._notify_exchange_down(exchange, context="instrument_refresh")
                        await self.recorder.release_ws_for_exchange(exchange)
                    continue
                if self.exchange_health.record_success(exchange):
                    await self._notify_exchange_recovered(exchange)

        await self._retry_pending_instruments()

    async def _notify_exchange_down(self, exchange: str, *, context: str) -> None:
        await self.notifier.notify(
            notification_type="exchange_down",
            message=(
                f"Exchange marked down\n"
                f"exchange={exchange}\n"
                f"context={context}\n"
                f"failures>={settings.exchange_max_consecutive_failures}"
            ),
            exchange=exchange,
        )

    async def _notify_exchange_recovered(self, exchange: str) -> None:
        await self.notifier.notify(
            notification_type="exchange_recovered",
            message=f"Exchange recovered\nexchange={exchange}",
            exchange=exchange,
        )

    async def _poll_announcements(self) -> None:
        logger.info(
            "Polling announcements for exchanges: {}",
            ", ".join(sorted(settings.enabled_exchanges)),
        )
        for exchange in sorted(settings.enabled_exchanges):
            if not self.exchange_health.is_available(exchange):
                logger.info("Skipping announcement poll for down exchange %s", exchange)
                continue
            client = self._clients.get(exchange)
            if client is None:
                continue
            try:
                activities = await client.fetch_latest()
            except Exception:
                logger.exception("{} announcement poll failed", exchange)
                if self.exchange_health.record_failure(exchange):
                    await self._notify_exchange_down(exchange, context="announcement_poll")
                    await self.recorder.release_ws_for_exchange(exchange)
                continue
            if self.exchange_health.record_success(exchange):
                await self._notify_exchange_recovered(exchange)
            for raw in activities:
                try:
                    await self._process_activity(raw)
                except Exception:
                    logger.exception(
                        "Failed to process activity exchange=%s dedup_key=%s",
                        raw.exchange,
                        raw.dedup_key,
                    )

    async def _process_activity(self, raw: RawActivity) -> None:
        if self.db.activity_exists(raw.exchange, raw.dedup_key):
            return
        classified = classify_activity(raw)
        reject = should_reject_activity(raw, classified, settings=settings)
        if reject is not None:
            logger.info(
                "Skipping stale activity exchange=%s reason=%s dedup_key=%s title=%s",
                raw.exchange,
                reject.code,
                raw.dedup_key,
                raw.title,
            )
            return
        activity_id = self.db.insert_activity_event(
            exchange=raw.exchange,
            activity_type=classified.activity_type,
            rules_type=classified.rules_type,
            title=raw.title,
            url=raw.url,
            published_at=raw.published_at_ms,
            start_time=raw.start_time_ms,
            end_time=raw.end_time_ms,
            detected_symbols=classified.detected_symbols,
            needs_review=classified.needs_review,
            dedup_key=raw.dedup_key,
            raw_type_key=raw.raw_type_key,
            raw_tags_json=raw.raw_tags_json,
        )
        if classified.activity_type == "unclassified":
            await self.notifier.notify(
                notification_type="unclassified_activity",
                message=f"Unclassified activity needs review\n{raw.title}\n{raw.url}",
                activity_id=activity_id,
                exchange=raw.exchange,
            )
        elif not classified.detected_symbols:
            await self.notifier.notify(
                notification_type="symbol_not_detected",
                message=(
                    f"Symbol not detected\n"
                    f"exchange={raw.exchange}\n"
                    f"activity_type={classified.activity_type}\n"
                    f"{raw.title}\n"
                    f"{raw.url}"
                ),
                activity_id=activity_id,
                exchange=raw.exchange,
            )
        if classified.activity_type != "listing" and raw.end_time_ms is None:
            await self.notifier.notify(
                notification_type="missing_end_time",
                message=(
                    f"#missing_end_time #{raw.exchange} "
                    f"#activity_type_{classified.activity_type}\n"
                    f"#activity_id_{activity_id}\n"
                    f"{raw.title}\n{raw.url}"
                ),
                activity_id=activity_id,
                exchange=raw.exchange,
            )
        if not classified.detected_symbols:
            return
        for token in classified.detected_symbols:
            resolved = await self.resolver.resolve(raw.exchange, token)
            await self._register_symbol(
                activity_id=activity_id,
                activity_type=classified.activity_type,
                needs_review=classified.needs_review,
                resolved=resolved,
                start_time_ms=raw.start_time_ms,
            )

    async def _retry_pending_instruments(self) -> None:
        instrument_rows = self.db.get_symbols_waiting_for_instrument()
        listing_rows = self.db.get_symbols_waiting_for_listing_start()
        rows = list(instrument_rows) + list(listing_rows)
        if not rows:
            return
        logger.info("Retrying {} pending listing symbol(s)", len(rows))
        for row in rows:
            exchange = str(row["exchange"])
            base_symbol = str(row["base_symbol"])
            resolved = await self.resolver.resolve(exchange, base_symbol)
            start_time = row["start_time"] if "start_time" in row.keys() else None
            await self._register_symbol(
                activity_id=int(row["activity_id"]),
                activity_type=str(row["activity_type"]),
                needs_review=bool(row["needs_review"]),
                resolved=resolved,
                start_time_ms=int(start_time) if start_time is not None else None,
            )

    async def _register_symbol(
        self,
        *,
        activity_id: int,
        activity_type: str,
        needs_review: bool,
        resolved: ResolvedInstrument,
        start_time_ms: int | None = None,
    ) -> None:
        resolved = _resolved_for_listing_activity(resolved, activity_type)
        symbol_id = self.db.upsert_activity_symbol(activity_id=activity_id, resolved=resolved)
        if resolved.status == "waiting_for_instrument":
            logger.info(
                "Listing {} {} waiting for spot+perp",
                resolved.exchange,
                resolved.base_symbol,
            )
            return
        if not resolved.recording_enabled or not resolved.spot_symbol or not resolved.perp_symbol:
            return
        if not is_listing_recording_ready(activity_type=activity_type, start_time_ms=start_time_ms):
            logger.info(
                "Listing {} {} waiting for start_time={}",
                resolved.exchange,
                resolved.base_symbol,
                start_time_ms,
            )
            return
        recording_mode = "listing_launch" if activity_type == "listing" else "normal"
        if needs_review:
            recording_mode = "unclassified_low_priority"
        self.db.ensure_watchlist_entry(
            activity_symbol_id=symbol_id,
            exchange=resolved.exchange,
            base_symbol=resolved.base_symbol,
            spot_symbol=resolved.spot_symbol,
            perp_symbol=resolved.perp_symbol,
            activity_type=activity_type,
            recording_mode=recording_mode,
        )

    async def _sync_recorders(self) -> None:
        rows = self.db.get_active_watchlist()
        targets = [
            WatchlistTarget(
                watchlist_id=int(row["id"]),
                activity_id=int(row["activity_id"]),
                activity_symbol_id=int(row["activity_symbol_id"]),
                exchange=str(row["exchange"]),
                base_symbol=str(row["base_symbol"]),
                spot_symbol=str(row["spot_symbol"]),
                perp_symbol=str(row["perp_symbol"]),
                activity_type=str(row["activity_type"]),
                recording_mode=str(row["recording_mode"]),
            )
            for row in rows
        ]
        await self.recorder.sync_watchlist(targets)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Activity Layer daemon.")
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    configure_logging(args.log_level)
    db = ActivityDatabase(settings.db_path)
    try:
        asyncio.run(ActivityDaemon(db).run())
    except KeyboardInterrupt:
        logger.info("Activity Layer daemon stopped by user")


if __name__ == "__main__":
    main()
