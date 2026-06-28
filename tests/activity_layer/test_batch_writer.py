from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from activity_layer.batch_writer import ActivityBatchWriter, BatchWriterFatalError
from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase
from activity_layer.models import BasisSnapshotRow, FundingSnapshotRow, MarketSample, OrderbookFeatureRow


def _seed_activity_symbol(db: ActivityDatabase) -> int:
    db.init_schema()
    now = 1_700_000_000_000
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO activity_events (
                exchange, activity_type, rules_type, title, url,
                published_at, start_time, end_time, detected_symbols_json,
                needs_review, dedup_key, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "bybit",
                "listing",
                "unknown",
                "Test",
                "https://example.com",
                now,
                None,
                None,
                "[]",
                0,
                "test-dedup",
                now,
                now,
            ),
        )
        activity_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO activity_symbols (
                activity_id, exchange, base_symbol, spot_symbol, perp_symbol,
                has_spot, has_perp, recording_enabled, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                activity_id,
                "bybit",
                "BTC",
                "BTCUSDT",
                "BTCUSDT",
                1,
                1,
                1,
                "spot_and_perp",
                now,
                now,
            ),
        )
        return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _funding_sample(symbol_id: int, ts: int) -> MarketSample:
    return MarketSample(
        kind="funding",
        row=FundingSnapshotRow(
            activity_symbol_id=symbol_id,
            ts=ts,
            exchange="bybit",
            funding_rate=0.0001,
            next_funding_time=ts + 60_000,
        ),
    )


def _count_rows(db: ActivityDatabase, table: str) -> int:
    with db.connect() as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0])


def _close_db(db: ActivityDatabase) -> None:
    with db.connect() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


class BatchWriterShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = ActivityDatabase(Path(self._tmpdir.name) / "test.db")
        self.symbol_id = _seed_activity_symbol(self.db)
        self.writer = ActivityBatchWriter(ActivitySettings(), self.db)
        self._stop_event = asyncio.Event()
        self._writer_task = asyncio.create_task(self.writer.start(self._stop_event))

    async def asyncTearDown(self) -> None:
        self._stop_event.set()
        if not self.writer._shutdown_done:
            await self.writer.shutdown()
        self._writer_task.cancel()
        await asyncio.gather(self._writer_task, return_exceptions=True)
        _close_db(self.db)
        self._tmpdir.cleanup()

    async def test_shutdown_drains_queue_into_db(self) -> None:
        for ts in (1000, 1001, 1002):
            await self.writer.enqueue(_funding_sample(self.symbol_id, ts))
        await self.writer.shutdown()
        self.assertEqual(_count_rows(self.db, "funding_snapshots"), 3)

    async def test_flush_failure_keeps_rows_for_retry(self) -> None:
        await self.writer.enqueue(_funding_sample(self.symbol_id, 2000))
        await self.writer._queue.join()
        calls = {"count": 0}
        original = self.db.insert_market_batch

        def flaky_insert(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise sqlite3.OperationalError("disk I/O error")
            return original(*args, **kwargs)

        with patch.object(self.db, "insert_market_batch", side_effect=flaky_insert):
            with patch("activity_layer.batch_writer._FLUSH_RETRY_INITIAL_S", 0.01):
                await self.writer._flush_once()

        self.assertEqual(calls["count"], 2)
        self.assertEqual(_count_rows(self.db, "funding_snapshots"), 1)

    async def test_failed_batch_does_not_pop_buffers(self) -> None:
        self.writer._funding_buffer.append(
            FundingSnapshotRow(
                activity_symbol_id=self.symbol_id,
                ts=3000,
                exchange="bybit",
                funding_rate=0.0002,
                next_funding_time=4000,
            )
        )
        with patch.object(
            self.db,
            "insert_market_batch",
            side_effect=RuntimeError("db down"),
        ):
            with patch("activity_layer.batch_writer._FLUSH_RETRY_INITIAL_S", 0.01):
                with self.assertLogs("activity_layer.batch_writer", level="ERROR"):
                    await self.writer._flush_once()
        self.assertEqual(len(self.writer._funding_buffer), 1)
        self.assertEqual(_count_rows(self.db, "funding_snapshots"), 0)


class BatchWriterFatalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = ActivityDatabase(Path(self._tmpdir.name) / "test.db")
        self.symbol_id = _seed_activity_symbol(self.db)
        settings = replace(ActivitySettings(), writer_max_consecutive_flush_failures=2)
        self.writer = ActivityBatchWriter(settings, self.db)

    async def asyncTearDown(self) -> None:
        _close_db(self.db)
        self._tmpdir.cleanup()

    def _append_funding_row(self) -> None:
        self.writer._funding_buffer.append(
            FundingSnapshotRow(
                activity_symbol_id=self.symbol_id,
                ts=3000,
                exchange="bybit",
                funding_rate=0.0002,
                next_funding_time=4000,
            )
        )

    async def test_fatal_after_consecutive_flush_failures(self) -> None:
        self._append_funding_row()
        with patch.object(
            self.db,
            "insert_market_batch",
            side_effect=RuntimeError("db down"),
        ):
            with patch("activity_layer.batch_writer._FLUSH_RETRY_INITIAL_S", 0.01):
                with self.assertLogs("activity_layer.batch_writer", level="ERROR"):
                    await self.writer._flush_once()
                self._append_funding_row()
                with self.assertRaises(BatchWriterFatalError) as ctx:
                    await self.writer._flush_once()
        exc = ctx.exception
        self.assertEqual(exc.consecutive_flush_failures, 2)
        self.assertGreaterEqual(exc.buffered_rows, 1)

    async def test_successful_flush_resets_failure_counter(self) -> None:
        self._append_funding_row()
        with patch.object(
            self.db,
            "insert_market_batch",
            side_effect=RuntimeError("db down"),
        ):
            with patch("activity_layer.batch_writer._FLUSH_RETRY_INITIAL_S", 0.01):
                await self.writer._flush_once()
        self.assertEqual(self.writer._consecutive_flush_failures, 1)
        self.assertEqual(len(self.writer._funding_buffer), 1)

        with patch("activity_layer.batch_writer._FLUSH_RETRY_INITIAL_S", 0.01):
            await self.writer._flush_once()
        self.assertEqual(self.writer._consecutive_flush_failures, 0)
        self.assertEqual(_count_rows(self.db, "funding_snapshots"), 1)


class MarketBatchTransactionTests(unittest.TestCase):
    def test_insert_market_batch_rolls_back_on_foreign_key_error(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            db = ActivityDatabase(Path(tmpdir) / "test.db")
            symbol_id = _seed_activity_symbol(db)
            funding = FundingSnapshotRow(
                activity_symbol_id=symbol_id,
                ts=5000,
                exchange="bybit",
                funding_rate=0.0001,
                next_funding_time=6000,
            )
            bad_basis = BasisSnapshotRow(
                activity_symbol_id=99999,
                ts=5000,
                exchange="bybit",
                spot_mid=1.0,
                perp_mid=1.01,
                basis=0.01,
                basis_bps=100.0,
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.insert_market_batch([], [], [funding], [bad_basis])

            self.assertEqual(_count_rows(db, "funding_snapshots"), 0)
            self.assertEqual(_count_rows(db, "basis_snapshots"), 0)
            _close_db(db)


if __name__ == "__main__":
    unittest.main()
