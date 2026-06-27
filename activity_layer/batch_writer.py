from __future__ import annotations

import asyncio
import logging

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


class ActivityBatchWriter:
    def __init__(self, settings: ActivitySettings, db: ActivityDatabase) -> None:
        self.settings = settings
        self.db = db
        self._queue: asyncio.Queue[MarketSample | None] = asyncio.Queue(maxsize=settings.queue_maxsize)
        self._orderbook_buffer: list[OrderbookFeatureRow] = []
        self._orderbook_raw_buffer: list[OrderbookSnapshotRawRow] = []
        self._funding_buffer: list[FundingSnapshotRow] = []
        self._basis_buffer: list[BasisSnapshotRow] = []

    async def start(self, stop_event: asyncio.Event) -> None:
        consumer = asyncio.create_task(self._consumer(stop_event))
        flusher = asyncio.create_task(self._flusher(stop_event))
        await asyncio.gather(consumer, flusher)

    async def enqueue(self, sample: MarketSample) -> None:
        await self._queue.put(sample)

    async def _consumer(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                sample = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            if sample is None:
                self._queue.task_done()
                break
            if sample.kind == "orderbook":
                self._orderbook_buffer.append(sample.row)  # type: ignore[arg-type]
            elif sample.kind == "orderbook_raw":
                self._orderbook_raw_buffer.append(sample.row)  # type: ignore[arg-type]
            elif sample.kind == "funding":
                self._funding_buffer.append(sample.row)  # type: ignore[arg-type]
            elif sample.kind == "basis":
                self._basis_buffer.append(sample.row)  # type: ignore[arg-type]
            self._queue.task_done()

    async def _flusher(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            await asyncio.sleep(self.settings.flush_every_sec)
            await self._flush()
        await self._flush()

    async def _flush(self) -> None:
        orderbook_rows = self._orderbook_buffer[: self.settings.flush_max_rows]
        orderbook_raw_rows = self._orderbook_raw_buffer[: self.settings.flush_max_rows]
        funding_rows = self._funding_buffer[: self.settings.flush_max_rows]
        basis_rows = self._basis_buffer[: self.settings.flush_max_rows]
        if not orderbook_rows and not orderbook_raw_rows and not funding_rows and not basis_rows:
            return
        self._orderbook_buffer = self._orderbook_buffer[len(orderbook_rows) :]
        self._orderbook_raw_buffer = self._orderbook_raw_buffer[len(orderbook_raw_rows) :]
        self._funding_buffer = self._funding_buffer[len(funding_rows) :]
        self._basis_buffer = self._basis_buffer[len(basis_rows) :]
        await asyncio.to_thread(
            self._write_sync,
            orderbook_rows,
            orderbook_raw_rows,
            funding_rows,
            basis_rows,
        )
        logger.info(
            "Activity batch flush: orderbook=%s orderbook_raw=%s funding=%s basis=%s",
            len(orderbook_rows),
            len(orderbook_raw_rows),
            len(funding_rows),
            len(basis_rows),
        )

    def _write_sync(
        self,
        orderbook_rows: list[OrderbookFeatureRow],
        orderbook_raw_rows: list[OrderbookSnapshotRawRow],
        funding_rows: list[FundingSnapshotRow],
        basis_rows: list[BasisSnapshotRow],
    ) -> None:
        self.db.insert_orderbook_features_batch(orderbook_rows)
        self.db.insert_orderbook_snapshots_raw_batch(orderbook_raw_rows)
        self.db.insert_funding_snapshots_batch(funding_rows)
        self.db.insert_basis_snapshots_batch(basis_rows)
