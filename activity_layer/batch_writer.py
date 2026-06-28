from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase
from activity_layer.models import (
    BasisSnapshotRow,
    FundingSnapshotRow,
    MarketSample,
    OrderbookFeatureRow,
    OrderbookSnapshotRawRow,
)


logger = logging.getLogger(__name__)

_FLUSH_MAX_RETRIES = 5
_FLUSH_RETRY_INITIAL_S = 0.5
_FLUSH_RETRY_MAX_S = 8.0


@dataclass(slots=True)
class BatchWriterFatalError(Exception):
    """Raised when market data can no longer be persisted and the daemon must stop."""

    consecutive_flush_failures: int
    queue_size: int
    buffered_rows: int
    cause: Exception | None = None

    def __str__(self) -> str:
        return (
            f"batch writer fatal after {self.consecutive_flush_failures} consecutive flush failures; "
            f"queue={self.queue_size} buffered={self.buffered_rows}"
        )


class ActivityBatchWriter:
    def __init__(self, settings: ActivitySettings, db: ActivityDatabase) -> None:
        self.settings = settings
        self.db = db
        self._queue: asyncio.Queue[MarketSample | None] = asyncio.Queue(maxsize=settings.queue_maxsize)
        self._orderbook_buffer: list[OrderbookFeatureRow] = []
        self._orderbook_raw_buffer: list[OrderbookSnapshotRawRow] = []
        self._funding_buffer: list[FundingSnapshotRow] = []
        self._basis_buffer: list[BasisSnapshotRow] = []
        self._flush_lock = asyncio.Lock()
        self._shutdown_lock = asyncio.Lock()
        self._shutdown_done = False
        self._consumer_task: asyncio.Task[None] | None = None
        self._consecutive_flush_failures = 0

    async def start(self, stop_event: asyncio.Event) -> None:
        self._consumer_task = asyncio.create_task(self._consumer())
        try:
            while not stop_event.is_set():
                await asyncio.sleep(self.settings.flush_every_sec)
                await self._flush_once()
            await self._flush_once()
        finally:
            if not self._shutdown_done:
                await self.shutdown()

    async def enqueue(self, sample: MarketSample) -> None:
        await self._queue.put(sample)

    async def shutdown(self) -> None:
        async with self._shutdown_lock:
            if self._shutdown_done:
                return
            await self._queue.join()
            if self._consumer_task is not None and not self._consumer_task.done():
                await self._queue.put(None)
                await self._consumer_task
            await self._flush_all()
            self._shutdown_done = True
            logger.info("Activity batch writer shutdown complete")

    async def _consumer(self) -> None:
        while True:
            sample = await self._queue.get()
            try:
                if sample is None:
                    return
                if sample.kind == "orderbook":
                    self._orderbook_buffer.append(sample.row)  # type: ignore[arg-type]
                elif sample.kind == "orderbook_raw":
                    self._orderbook_raw_buffer.append(sample.row)  # type: ignore[arg-type]
                elif sample.kind == "funding":
                    self._funding_buffer.append(sample.row)  # type: ignore[arg-type]
                elif sample.kind == "basis":
                    self._basis_buffer.append(sample.row)  # type: ignore[arg-type]
            finally:
                self._queue.task_done()

    async def _flush_once(self) -> None:
        async with self._flush_lock:
            max_rows = self.settings.flush_max_rows
            orderbook_rows = self._orderbook_buffer[:max_rows]
            orderbook_raw_rows = self._orderbook_raw_buffer[:max_rows]
            funding_rows = self._funding_buffer[:max_rows]
            basis_rows = self._basis_buffer[:max_rows]
            if not orderbook_rows and not orderbook_raw_rows and not funding_rows and not basis_rows:
                return
            try:
                await self._write_batch_with_retry(
                    orderbook_rows,
                    orderbook_raw_rows,
                    funding_rows,
                    basis_rows,
                )
            except Exception as exc:
                self._consecutive_flush_failures += 1
                logger.exception(
                    "Activity batch flush failed after %s retries (consecutive=%s/%s)",
                    _FLUSH_MAX_RETRIES,
                    self._consecutive_flush_failures,
                    self.settings.writer_max_consecutive_flush_failures,
                )
                if (
                    self._consecutive_flush_failures
                    >= self.settings.writer_max_consecutive_flush_failures
                ):
                    raise BatchWriterFatalError(
                        consecutive_flush_failures=self._consecutive_flush_failures,
                        queue_size=self._queue.qsize(),
                        buffered_rows=self._buffered_row_count(),
                        cause=exc,
                    ) from exc
                return
            self._consecutive_flush_failures = 0
            self._orderbook_buffer = self._orderbook_buffer[len(orderbook_rows) :]
            self._orderbook_raw_buffer = self._orderbook_raw_buffer[len(orderbook_raw_rows) :]
            self._funding_buffer = self._funding_buffer[len(funding_rows) :]
            self._basis_buffer = self._basis_buffer[len(basis_rows) :]
            logger.info(
                "Activity batch flush: orderbook=%s orderbook_raw=%s funding=%s basis=%s",
                len(orderbook_rows),
                len(orderbook_raw_rows),
                len(funding_rows),
                len(basis_rows),
            )

    async def _flush_all(self) -> None:
        while self._has_buffer_data():
            await self._flush_once()
            if self._has_buffer_data():
                pending = (
                    len(self._orderbook_buffer)
                    + len(self._orderbook_raw_buffer)
                    + len(self._funding_buffer)
                    + len(self._basis_buffer)
                )
                logger.warning(
                    "Activity batch flush stopped with %s rows still buffered after failed write",
                    pending,
                )
                break

    def _has_buffer_data(self) -> bool:
        return bool(
            self._orderbook_buffer
            or self._orderbook_raw_buffer
            or self._funding_buffer
            or self._basis_buffer
        )

    def _buffered_row_count(self) -> int:
        return (
            len(self._orderbook_buffer)
            + len(self._orderbook_raw_buffer)
            + len(self._funding_buffer)
            + len(self._basis_buffer)
        )

    async def _write_batch_with_retry(
        self,
        orderbook_rows: list[OrderbookFeatureRow],
        orderbook_raw_rows: list[OrderbookSnapshotRawRow],
        funding_rows: list[FundingSnapshotRow],
        basis_rows: list[BasisSnapshotRow],
    ) -> None:
        delay = _FLUSH_RETRY_INITIAL_S
        last_error: Exception | None = None
        for attempt in range(1, _FLUSH_MAX_RETRIES + 1):
            try:
                await asyncio.to_thread(
                    self.db.insert_market_batch,
                    orderbook_rows,
                    orderbook_raw_rows,
                    funding_rows,
                    basis_rows,
                )
                return
            except Exception as exc:
                last_error = exc
                if attempt >= _FLUSH_MAX_RETRIES:
                    break
                logger.warning(
                    "Activity batch flush attempt %s/%s failed: %s",
                    attempt,
                    _FLUSH_MAX_RETRIES,
                    exc,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, _FLUSH_RETRY_MAX_S)
        if last_error is not None:
            raise last_error
