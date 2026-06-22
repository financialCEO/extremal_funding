from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import orjson

from app.models import ACTIVE_EVENT_STATUSES, FundingEvent, FundingTicker, InstrumentInfo, SnapshotBundle
from app.utils import now_ms


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS funding_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    base_asset TEXT NOT NULL,
                    quote_asset TEXT NOT NULL,
                    funding_rate_detected REAL,
                    funding_rate_final REAL,
                    next_funding_ts INTEGER NOT NULL,
                    detected_ts INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    skip_reason TEXT,
                    raw_source_json TEXT,
                    raw_exchange_json TEXT,
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL,
                    UNIQUE(exchange, symbol, next_funding_ts)
                );

                CREATE TABLE IF NOT EXISTS funding_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exchange TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    ts_local INTEGER NOT NULL,
                    ts_exchange INTEGER,
                    funding_rate REAL,
                    abs_funding_rate REAL,
                    next_funding_ts INTEGER,
                    bid REAL,
                    ask REAL,
                    last_price REAL,
                    mark_price REAL,
                    index_price REAL,
                    watchlist_state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    raw_ticker_json TEXT
                );

                CREATE TABLE IF NOT EXISTS market_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    ts_local INTEGER NOT NULL,
                    ts_exchange INTEGER,
                    seconds_to_funding REAL NOT NULL,
                    bid REAL,
                    ask REAL,
                    last_price REAL,
                    mark_price REAL,
                    index_price REAL,
                    funding_rate REAL,
                    next_funding_ts INTEGER,
                    raw_ticker_json TEXT,
                    FOREIGN KEY(event_id) REFERENCES funding_events(id)
                );

                CREATE TABLE IF NOT EXISTS orderbook_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    ts_local INTEGER NOT NULL,
                    ts_exchange INTEGER,
                    cts INTEGER,
                    update_id INTEGER,
                    seq INTEGER,
                    seconds_to_funding REAL NOT NULL,
                    raw_bids_json TEXT NOT NULL,
                    raw_asks_json TEXT NOT NULL,
                    top_n_levels INTEGER NOT NULL,
                    bid_depth_10bps REAL,
                    ask_depth_10bps REAL,
                    bid_depth_25bps REAL,
                    ask_depth_25bps REAL,
                    bid_depth_50bps REAL,
                    ask_depth_50bps REAL,
                    bid_depth_100bps REAL,
                    ask_depth_100bps REAL,
                    imbalance_10bps REAL,
                    imbalance_25bps REAL,
                    FOREIGN KEY(event_id) REFERENCES funding_events(id)
                );

                CREATE TABLE IF NOT EXISTS template_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id INTEGER NOT NULL,
                    engine_version TEXT NOT NULL,
                    template_name TEXT NOT NULL,
                    position_size_usd REAL NOT NULL,
                    params_hash TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    entry_offset_s REAL,
                    exit_offset_s REAL,
                    reverse_offset_s REAL,
                    reverse_hold_s REAL,
                    final_exit_offset_s REAL,
                    confirm_offset_s REAL,
                    confirm_threshold_bps REAL,
                    stop_bps REAL,
                    price_entry REAL,
                    price_reverse REAL,
                    price_exit REAL,
                    gross_return REAL,
                    funding_income REAL,
                    fees REAL,
                    net_return REAL,
                    stopped INTEGER NOT NULL DEFAULT 0,
                    stop_phase TEXT,
                    exit_reason TEXT,
                    is_valid INTEGER NOT NULL,
                    invalid_reason TEXT,
                    calculated_at_ms INTEGER NOT NULL,
                    FOREIGN KEY(event_id) REFERENCES funding_events(id),
                    UNIQUE(
                        event_id,
                        engine_version,
                        template_name,
                        position_size_usd,
                        params_hash
                    )
                );

                CREATE INDEX IF NOT EXISTS idx_funding_events_status
                    ON funding_events(status, next_funding_ts);
                CREATE INDEX IF NOT EXISTS idx_funding_events_symbol
                    ON funding_events(exchange, symbol, next_funding_ts);
                CREATE INDEX IF NOT EXISTS idx_funding_observations_symbol
                    ON funding_observations(symbol, ts_local);
                CREATE INDEX IF NOT EXISTS idx_market_snapshots_event
                    ON market_snapshots(event_id, ts_local);
                CREATE INDEX IF NOT EXISTS idx_orderbook_snapshots_event
                    ON orderbook_snapshots(event_id, ts_local);
                CREATE INDEX IF NOT EXISTS idx_template_results_event
                    ON template_results(event_id, engine_version, template_name, position_size_usd);
                """
            )

    def upsert_event_from_ticker(
        self,
        ticker: FundingTicker,
        instrument: InstrumentInfo,
        status: str,
        source: str,
        reason: str,
        exchange: str = "bybit",
    ) -> int:
        ts = now_ms()
        raw_json = orjson.dumps(ticker.raw).decode("utf-8")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO funding_events (
                    source, exchange, symbol, base_asset, quote_asset,
                    funding_rate_detected, funding_rate_final, next_funding_ts,
                    detected_ts, status, skip_reason, raw_source_json,
                    raw_exchange_json, created_at_ms, updated_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exchange, symbol, next_funding_ts) DO UPDATE SET
                    funding_rate_final = excluded.funding_rate_final,
                    status = excluded.status,
                    skip_reason = excluded.skip_reason,
                    raw_exchange_json = excluded.raw_exchange_json,
                    updated_at_ms = excluded.updated_at_ms
                """,
                (
                    source,
                    exchange,
                    ticker.symbol,
                    instrument.base_asset,
                    instrument.quote_asset,
                    ticker.funding_rate,
                    ticker.funding_rate,
                    ticker.next_funding_ts,
                    ts,
                    status,
                    reason,
                    None,
                    raw_json,
                    ts,
                    ts,
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM funding_events
                WHERE exchange = ? AND symbol = ? AND next_funding_ts = ?
                """,
                (exchange, ticker.symbol, ticker.next_funding_ts),
            ).fetchone()
            return int(row["id"])

    def insert_funding_observation(
        self,
        ticker: FundingTicker,
        state: str,
        reason: str,
        ts_exchange: int | None = None,
        exchange: str = "bybit",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO funding_observations (
                    exchange, symbol, ts_local, ts_exchange, funding_rate,
                    abs_funding_rate, next_funding_ts, bid, ask, last_price,
                    mark_price, index_price, watchlist_state, reason, raw_ticker_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exchange,
                    ticker.symbol,
                    now_ms(),
                    ts_exchange,
                    ticker.funding_rate,
                    abs(ticker.funding_rate),
                    ticker.next_funding_ts,
                    ticker.bid,
                    ticker.ask,
                    ticker.last_price,
                    ticker.mark_price,
                    ticker.index_price,
                    state,
                    reason,
                    orjson.dumps(ticker.raw).decode("utf-8"),
                ),
            )

    def mark_symbol_dropped(self, symbol: str, reason: str, exchange: str = "bybit") -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                f"""
                UPDATE funding_events
                SET status = 'DROPPED_FUNDING_NORMALIZED',
                    skip_reason = ?,
                    updated_at_ms = ?
                WHERE exchange = ?
                  AND symbol = ?
                  AND status IN ({",".join("?" for _ in ACTIVE_EVENT_STATUSES)})
                """,
                (reason, now_ms(), exchange, symbol, *sorted(ACTIVE_EVENT_STATUSES)),
            )
            return int(cursor.rowcount)

    def get_active_symbols(self, exchange: str | None = None) -> set[str]:
        with self.connect() as conn:
            exchange_filter = "" if exchange is None else "AND exchange = ?"
            params: tuple[Any, ...]
            if exchange is None:
                params = tuple(sorted(ACTIVE_EVENT_STATUSES))
            else:
                params = (*sorted(ACTIVE_EVENT_STATUSES), exchange)
            rows = conn.execute(
                f"""
                SELECT DISTINCT symbol FROM funding_events
                WHERE status IN ({",".join("?" for _ in ACTIVE_EVENT_STATUSES)})
                  {exchange_filter}
                """,
                params,
            ).fetchall()
        return {str(row["symbol"]) for row in rows}

    def get_event(self, event_id: int) -> FundingEvent | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM funding_events WHERE id = ?",
                (event_id,),
            ).fetchone()
        return _row_to_event(row) if row else None

    def get_ready_events(self, now_ts_ms: int, lookahead_s: float) -> list[FundingEvent]:
        max_ts = now_ts_ms + int(lookahead_s * 1000)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM funding_events
                WHERE status IN ({",".join("?" for _ in ACTIVE_EVENT_STATUSES)})
                  AND next_funding_ts <= ?
                ORDER BY next_funding_ts ASC
                """,
                (*sorted(ACTIVE_EVENT_STATUSES), max_ts),
            ).fetchall()
        return [_row_to_event(row) for row in rows]

    def update_event_status(self, event_id: int, status: str, skip_reason: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE funding_events
                SET status = ?, skip_reason = ?, updated_at_ms = ?
                WHERE id = ?
                """,
                (status, skip_reason, now_ms(), event_id),
            )

    def count_dropped_after(self, ts_ms: int) -> int:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS dropped_count FROM funding_events
                WHERE status = 'DROPPED_FUNDING_NORMALIZED'
                  AND updated_at_ms > ?
                """,
                (ts_ms,),
            ).fetchone()
        return int(row["dropped_count"] or 0)

    def get_dropped_exchanges_after(self, ts_ms: int) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT exchange FROM funding_events
                WHERE status = 'DROPPED_FUNDING_NORMALIZED'
                  AND updated_at_ms > ?
                """,
                (ts_ms,),
            ).fetchall()
        return {str(row["exchange"]) for row in rows}

    def insert_snapshot_batch(self, snapshots: list[SnapshotBundle]) -> None:
        if not snapshots:
            return
        market_rows: list[tuple[Any, ...]] = []
        orderbook_rows: list[tuple[Any, ...]] = []
        for snapshot in snapshots:
            ticker = snapshot.ticker
            raw_ticker_json = orjson.dumps(ticker.raw).decode("utf-8") if ticker else None
            market_rows.append(
                (
                    snapshot.event_id,
                    snapshot.symbol,
                    snapshot.ts_local,
                    snapshot.ts_exchange_ticker,
                    snapshot.seconds_to_funding,
                    ticker.bid if ticker else None,
                    ticker.ask if ticker else None,
                    ticker.last_price if ticker else None,
                    ticker.mark_price if ticker else None,
                    ticker.index_price if ticker else None,
                    ticker.funding_rate if ticker else None,
                    ticker.next_funding_ts if ticker else None,
                    raw_ticker_json,
                )
            )
            orderbook_rows.append(
                (
                    snapshot.event_id,
                    snapshot.symbol,
                    snapshot.ts_local,
                    snapshot.ts_exchange_orderbook,
                    snapshot.orderbook_cts,
                    snapshot.orderbook_update_id,
                    snapshot.orderbook_seq,
                    snapshot.seconds_to_funding,
                    orjson.dumps(snapshot.bids).decode("utf-8"),
                    orjson.dumps(snapshot.asks).decode("utf-8"),
                    max(len(snapshot.bids), len(snapshot.asks)),
                )
            )

        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO market_snapshots (
                    event_id, symbol, ts_local, ts_exchange, seconds_to_funding,
                    bid, ask, last_price, mark_price, index_price, funding_rate,
                    next_funding_ts, raw_ticker_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                market_rows,
            )
            conn.executemany(
                """
                INSERT INTO orderbook_snapshots (
                    event_id, symbol, ts_local, ts_exchange, cts, update_id, seq,
                    seconds_to_funding, raw_bids_json, raw_asks_json, top_n_levels
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                orderbook_rows,
            )


def _row_to_event(row: sqlite3.Row) -> FundingEvent:
    return FundingEvent(
        id=int(row["id"]),
        exchange=str(row["exchange"]),
        symbol=str(row["symbol"]),
        base_asset=str(row["base_asset"]),
        quote_asset=str(row["quote_asset"]),
        funding_rate_detected=row["funding_rate_detected"],
        funding_rate_final=row["funding_rate_final"],
        next_funding_ts=int(row["next_funding_ts"]),
        status=str(row["status"]),
    )
