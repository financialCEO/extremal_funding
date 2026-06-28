from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from loguru import logger

from activity_layer.batch_writer import ActivityBatchWriter
from activity_layer.classifier import classify_activity
from activity_layer.config import settings
from activity_layer.db import ActivityDatabase
from activity_layer.exchange_announcements.bybit_announcements import BybitAnnouncementClient
from activity_layer.exchange_announcements.mexc_announcements import MexcAnnouncementClient
from activity_layer.exchange_announcements.okx_announcements import OkxAnnouncementClient
from activity_layer.instrument_resolver import InstrumentResolver
from activity_layer.models import RawActivity, ResolvedInstrument
from activity_layer.recorder import ActivityRecorder, WatchlistTarget
from activity_layer.telegram_notifier import TelegramNotifier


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
        self.recorder = ActivityRecorder(settings, db, self.writer, self.notifier)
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
        writer_task = asyncio.create_task(self.writer.start(self._stop_event), name="batch_writer")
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
        while not self._stop_event.is_set():
            await self.resolver.refresh(set(settings.enabled_exchanges))
            await self._retry_pending_instruments()
            await self._interruptible_sleep(settings.instrument_refresh_interval_s)

    async def _announcement_poll_loop(self) -> None:
        while not self._stop_event.is_set():
            await self._poll_announcements()
            await self._interruptible_sleep(settings.announcement_poll_interval_s)

    async def _watchlist_sync_loop(self) -> None:
        while not self._stop_event.is_set():
            await self._sync_recorders()
            await self._interruptible_sleep(settings.daemon_loop_interval_s)

    async def _recording_mode_sync_loop(self) -> None:
        while not self._stop_event.is_set():
            self.recorder.sync_recording_modes()
            await self._interruptible_sleep(settings.recording_mode_sync_interval_s)

    async def _poll_announcements(self) -> None:
        logger.info(
            "Polling announcements for exchanges: {}",
            ", ".join(sorted(settings.enabled_exchanges)),
        )
        for exchange in sorted(settings.enabled_exchanges):
            client = self._clients.get(exchange)
            if client is None:
                continue
            try:
                activities = await client.fetch_latest()
            except Exception:
                logger.exception("{} announcement poll failed", exchange)
                continue
            for raw in activities:
                await self._process_activity(raw)

    async def _process_activity(self, raw: RawActivity) -> None:
        if self.db.activity_exists(raw.exchange, raw.dedup_key):
            return
        classified = classify_activity(raw)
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
            )

    async def _retry_pending_instruments(self) -> None:
        rows = self.db.get_symbols_waiting_for_instrument()
        if not rows:
            return
        logger.info("Retrying {} listing symbol(s) waiting for instrument", len(rows))
        for row in rows:
            exchange = str(row["exchange"])
            base_symbol = str(row["base_symbol"])
            resolved = await self.resolver.resolve(exchange, base_symbol)
            await self._register_symbol(
                activity_id=int(row["activity_id"]),
                activity_type=str(row["activity_type"]),
                needs_review=bool(row["needs_review"]),
                resolved=resolved,
            )

    async def _register_symbol(
        self,
        *,
        activity_id: int,
        activity_type: str,
        needs_review: bool,
        resolved: ResolvedInstrument,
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
