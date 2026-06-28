from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import orjson

from activity_layer.models import (
    BasisSnapshotRow,
    FundingSnapshotRow,
    OrderbookFeatureRow,
    OrderbookSnapshotRawRow,
    ResolvedInstrument,
)
from app.utils import now_ms


def _insert_rowid(cursor: sqlite3.Cursor) -> int:
    row_id = cursor.lastrowid
    if row_id is None:
        raise RuntimeError("INSERT did not return a row id")
    return row_id


class ActivityDatabase:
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
                CREATE TABLE IF NOT EXISTS activity_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exchange TEXT NOT NULL,
                    activity_type TEXT NOT NULL,
                    rules_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    published_at INTEGER,
                    start_time INTEGER,
                    end_time INTEGER,
                    detected_symbols_json TEXT NOT NULL DEFAULT '[]',
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    dedup_key TEXT NOT NULL,
                    raw_type_key TEXT,
                    raw_tags_json TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    UNIQUE(exchange, dedup_key)
                );

                CREATE TABLE IF NOT EXISTS activity_symbols (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_id INTEGER NOT NULL,
                    exchange TEXT NOT NULL,
                    base_symbol TEXT NOT NULL,
                    spot_symbol TEXT,
                    perp_symbol TEXT,
                    has_spot INTEGER NOT NULL DEFAULT 0,
                    has_perp INTEGER NOT NULL DEFAULT 0,
                    recording_enabled INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_id) REFERENCES activity_events(id),
                    UNIQUE(activity_id, exchange, base_symbol)
                );

                CREATE TABLE IF NOT EXISTS activity_watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_symbol_id INTEGER NOT NULL UNIQUE,
                    exchange TEXT NOT NULL,
                    base_symbol TEXT NOT NULL,
                    spot_symbol TEXT NOT NULL,
                    perp_symbol TEXT NOT NULL,
                    activity_type TEXT NOT NULL,
                    recording_status TEXT NOT NULL,
                    recording_mode TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE TABLE IF NOT EXISTS orderbook_features (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_symbol_id INTEGER NOT NULL,
                    ts INTEGER NOT NULL,
                    exchange TEXT NOT NULL,
                    best_bid REAL,
                    best_ask REAL,
                    mid REAL,
                    spread_bps REAL,
                    depth_bid_25bps REAL,
                    depth_ask_25bps REAL,
                    impact_buy_500 REAL,
                    impact_sell_500 REAL,
                    impact_buy_1000 REAL,
                    impact_sell_1000 REAL,
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE TABLE IF NOT EXISTS orderbook_snapshots_raw (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_symbol_id INTEGER NOT NULL,
                    ts INTEGER NOT NULL,
                    exchange TEXT NOT NULL,
                    raw_bids_json TEXT NOT NULL,
                    raw_asks_json TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE TABLE IF NOT EXISTS funding_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_symbol_id INTEGER NOT NULL,
                    ts INTEGER NOT NULL,
                    exchange TEXT NOT NULL,
                    funding_rate REAL,
                    next_funding_time INTEGER,
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE TABLE IF NOT EXISTS basis_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_symbol_id INTEGER NOT NULL,
                    ts INTEGER NOT NULL,
                    exchange TEXT NOT NULL,
                    spot_mid REAL,
                    perp_mid REAL,
                    basis REAL,
                    basis_bps REAL,
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE TABLE IF NOT EXISTS recording_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_symbol_id INTEGER NOT NULL,
                    exchange TEXT NOT NULL,
                    recording_status TEXT NOT NULL,
                    recording_mode TEXT NOT NULL,
                    started_at INTEGER NOT NULL,
                    ended_at INTEGER,
                    last_snapshot_at INTEGER,
                    gap_count INTEGER NOT NULL DEFAULT 0,
                    gaps_json TEXT NOT NULL DEFAULT '[]',
                    note TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE TABLE IF NOT EXISTS telegram_notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    activity_id INTEGER,
                    activity_symbol_id INTEGER,
                    exchange TEXT,
                    notification_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    sent_at INTEGER NOT NULL,
                    FOREIGN KEY(activity_id) REFERENCES activity_events(id),
                    FOREIGN KEY(activity_symbol_id) REFERENCES activity_symbols(id)
                );

                CREATE INDEX IF NOT EXISTS idx_activity_events_exchange ON activity_events(exchange);
                CREATE INDEX IF NOT EXISTS idx_activity_symbols_activity_id ON activity_symbols(activity_id);
                CREATE INDEX IF NOT EXISTS idx_activity_symbols_status ON activity_symbols(status);
                CREATE INDEX IF NOT EXISTS idx_activity_watchlist_status ON activity_watchlist(recording_status);
                CREATE INDEX IF NOT EXISTS idx_orderbook_features_symbol_ts ON orderbook_features(activity_symbol_id, ts);
                CREATE INDEX IF NOT EXISTS idx_orderbook_raw_symbol_ts ON orderbook_snapshots_raw(activity_symbol_id, ts);
                CREATE INDEX IF NOT EXISTS idx_funding_snapshots_symbol_ts ON funding_snapshots(activity_symbol_id, ts);
                CREATE INDEX IF NOT EXISTS idx_basis_snapshots_symbol_ts ON basis_snapshots(activity_symbol_id, ts);
                """
            )

    def activity_exists(self, exchange: str, dedup_key: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM activity_events WHERE exchange = ? AND dedup_key = ?",
                (exchange, dedup_key),
            ).fetchone()
            return row is not None

    def insert_activity_event(
        self,
        *,
        exchange: str,
        activity_type: str,
        rules_type: str,
        title: str,
        url: str,
        published_at: int | None,
        start_time: int | None,
        end_time: int | None,
        detected_symbols: list[str],
        needs_review: bool,
        dedup_key: str,
        raw_type_key: str = "",
        raw_tags_json: str = "[]",
    ) -> int:
        ts = now_ms()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO activity_events (
                    exchange, activity_type, rules_type, title, url,
                    published_at, start_time, end_time, detected_symbols_json,
                    needs_review, dedup_key, raw_type_key, raw_tags_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exchange,
                    activity_type,
                    rules_type,
                    title,
                    url,
                    published_at,
                    start_time,
                    end_time,
                    orjson.dumps(detected_symbols).decode("utf-8"),
                    int(needs_review),
                    dedup_key,
                    raw_type_key,
                    raw_tags_json,
                    ts,
                    ts,
                ),
            )
            return _insert_rowid(cursor)

    def upsert_activity_symbol(
        self,
        *,
        activity_id: int,
        resolved: ResolvedInstrument,
    ) -> int:
        ts = now_ms()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO activity_symbols (
                    activity_id, exchange, base_symbol, spot_symbol, perp_symbol,
                    has_spot, has_perp, recording_enabled, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(activity_id, exchange, base_symbol) DO UPDATE SET
                    spot_symbol = excluded.spot_symbol,
                    perp_symbol = excluded.perp_symbol,
                    has_spot = excluded.has_spot,
                    has_perp = excluded.has_perp,
                    recording_enabled = excluded.recording_enabled,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    activity_id,
                    resolved.exchange,
                    resolved.base_symbol,
                    resolved.spot_symbol,
                    resolved.perp_symbol,
                    int(resolved.has_spot),
                    int(resolved.has_perp),
                    int(resolved.recording_enabled),
                    resolved.status,
                    ts,
                    ts,
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM activity_symbols
                WHERE activity_id = ? AND exchange = ? AND base_symbol = ?
                """,
                (activity_id, resolved.exchange, resolved.base_symbol),
            ).fetchone()
            if row is None:
                raise RuntimeError("activity symbol row missing after upsert")
            return int(row["id"])

    def get_symbols_waiting_for_instrument(self) -> list[sqlite3.Row]:
        current_ms = now_ms()
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT
                        s.id AS activity_symbol_id,
                        s.activity_id,
                        s.exchange,
                        s.base_symbol,
                        e.activity_type,
                        e.needs_review,
                        e.end_time,
                        e.start_time
                    FROM activity_symbols s
                    INNER JOIN activity_events e ON e.id = s.activity_id
                    LEFT JOIN activity_watchlist w ON w.activity_symbol_id = s.id
                    WHERE s.status = 'waiting_for_instrument'
                      AND e.activity_type = 'listing'
                      AND w.id IS NULL
                      AND (e.end_time IS NULL OR e.end_time > ?)
                    ORDER BY s.id
                    """,
                    (current_ms,),
                ).fetchall()
            )

    def get_symbols_waiting_for_listing_start(self) -> list[sqlite3.Row]:
        current_ms = now_ms()
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT
                        s.id AS activity_symbol_id,
                        s.activity_id,
                        s.exchange,
                        s.base_symbol,
                        e.activity_type,
                        e.needs_review,
                        e.start_time
                    FROM activity_symbols s
                    INNER JOIN activity_events e ON e.id = s.activity_id
                    LEFT JOIN activity_watchlist w ON w.activity_symbol_id = s.id
                    WHERE w.id IS NULL
                      AND e.activity_type = 'listing'
                      AND s.recording_enabled = 1
                      AND e.start_time IS NOT NULL
                      AND e.start_time <= ?
                    ORDER BY s.id
                    """,
                    (current_ms,),
                ).fetchall()
            )

    def ensure_watchlist_entry(
        self,
        *,
        activity_symbol_id: int,
        exchange: str,
        base_symbol: str,
        spot_symbol: str,
        perp_symbol: str,
        activity_type: str,
        recording_mode: str,
    ) -> None:
        ts = now_ms()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO activity_watchlist (
                    activity_symbol_id, exchange, base_symbol, spot_symbol, perp_symbol,
                    activity_type, recording_status, recording_mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'waiting_for_listing', ?, ?, ?)
                ON CONFLICT(activity_symbol_id) DO UPDATE SET
                    spot_symbol = excluded.spot_symbol,
                    perp_symbol = excluded.perp_symbol,
                    activity_type = excluded.activity_type,
                    updated_at = excluded.updated_at
                """,
                (
                    activity_symbol_id,
                    exchange,
                    base_symbol,
                    spot_symbol,
                    perp_symbol,
                    activity_type,
                    recording_mode,
                    ts,
                    ts,
                ),
            )

    def get_active_watchlist(self) -> list[sqlite3.Row]:
        current_ms = now_ms()
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT w.*, s.activity_id
                    FROM activity_watchlist w
                    JOIN activity_symbols s ON s.id = w.activity_symbol_id
                    JOIN activity_events e ON e.id = s.activity_id
                    WHERE w.recording_status IN ('waiting_for_listing', 'active')
                      AND (
                        e.activity_type != 'listing'
                        OR e.start_time IS NULL
                        OR e.start_time <= ?
                      )
                    ORDER BY w.id
                    """,
                    (current_ms,),
                ).fetchall()
            )

    def update_watchlist_status(
        self,
        watchlist_id: int,
        *,
        recording_status: str,
        recording_mode: str | None = None,
    ) -> None:
        ts = now_ms()
        with self.connect() as conn:
            if recording_mode is None:
                conn.execute(
                    "UPDATE activity_watchlist SET recording_status = ?, updated_at = ? WHERE id = ?",
                    (recording_status, ts, watchlist_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE activity_watchlist
                    SET recording_status = ?, recording_mode = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (recording_status, recording_mode, ts, watchlist_id),
                )

    def start_recording_log(
        self,
        *,
        activity_symbol_id: int,
        exchange: str,
        recording_status: str,
        recording_mode: str,
    ) -> int:
        ts = now_ms()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO recording_log (
                    activity_symbol_id, exchange, recording_status, recording_mode,
                    started_at, last_snapshot_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activity_symbol_id,
                    exchange,
                    recording_status,
                    recording_mode,
                    ts,
                    ts,
                    ts,
                    ts,
                ),
            )
            return _insert_rowid(cursor)

    def touch_recording_log(self, log_id: int) -> None:
        ts = now_ms()
        with self.connect() as conn:
            conn.execute(
                "UPDATE recording_log SET last_snapshot_at = ?, updated_at = ? WHERE id = ?",
                (ts, ts, log_id),
            )

    def get_activity_end_time_for_symbol(self, activity_symbol_id: int) -> int | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT e.end_time
                FROM activity_symbols s
                JOIN activity_events e ON e.id = s.activity_id
                WHERE s.id = ?
                """,
                (activity_symbol_id,),
            ).fetchone()
            if row is None:
                return None
            end_time = row["end_time"]
            if end_time is None:
                return None
            return int(end_time)

    def complete_recording_log(self, log_id: int, *, recording_status: str = "completed") -> None:
        ts = now_ms()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE recording_log
                SET recording_status = ?, ended_at = ?, updated_at = ?
                WHERE id = ? AND ended_at IS NULL
                """,
                (recording_status, ts, ts, log_id),
            )

    def insert_telegram_notification(
        self,
        *,
        activity_id: int | None,
        activity_symbol_id: int | None,
        exchange: str | None,
        notification_type: str,
        message: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO telegram_notifications (
                    activity_id, activity_symbol_id, exchange,
                    notification_type, message, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (activity_id, activity_symbol_id, exchange, notification_type, message, now_ms()),
            )

    def insert_market_batch(
        self,
        orderbook_rows: list[OrderbookFeatureRow],
        orderbook_raw_rows: list[OrderbookSnapshotRawRow],
        funding_rows: list[FundingSnapshotRow],
        basis_rows: list[BasisSnapshotRow],
    ) -> None:
        if not orderbook_rows and not orderbook_raw_rows and not funding_rows and not basis_rows:
            return
        created_at = now_ms()
        with self.connect() as conn:
            if orderbook_rows:
                conn.executemany(
                    """
                    INSERT INTO orderbook_features (
                        activity_symbol_id, ts, exchange, best_bid, best_ask, mid, spread_bps,
                        depth_bid_25bps, depth_ask_25bps, impact_buy_500, impact_sell_500,
                        impact_buy_1000, impact_sell_1000, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row.activity_symbol_id,
                            row.ts,
                            row.exchange,
                            row.best_bid,
                            row.best_ask,
                            row.mid,
                            row.spread_bps,
                            row.depth_bid_25bps,
                            row.depth_ask_25bps,
                            row.impact_buy_500,
                            row.impact_sell_500,
                            row.impact_buy_1000,
                            row.impact_sell_1000,
                            created_at,
                        )
                        for row in orderbook_rows
                    ],
                )
            if orderbook_raw_rows:
                conn.executemany(
                    """
                    INSERT INTO orderbook_snapshots_raw (
                        activity_symbol_id, ts, exchange, raw_bids_json, raw_asks_json,
                        source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row.activity_symbol_id,
                            row.ts,
                            row.exchange,
                            row.raw_bids_json,
                            row.raw_asks_json,
                            row.source,
                            created_at,
                        )
                        for row in orderbook_raw_rows
                    ],
                )
            if funding_rows:
                conn.executemany(
                    """
                    INSERT INTO funding_snapshots (
                        activity_symbol_id, ts, exchange, funding_rate, next_funding_time, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row.activity_symbol_id,
                            row.ts,
                            row.exchange,
                            row.funding_rate,
                            row.next_funding_time,
                            created_at,
                        )
                        for row in funding_rows
                    ],
                )
            if basis_rows:
                conn.executemany(
                    """
                    INSERT INTO basis_snapshots (
                        activity_symbol_id, ts, exchange, spot_mid, perp_mid, basis, basis_bps, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row.activity_symbol_id,
                            row.ts,
                            row.exchange,
                            row.spot_mid,
                            row.perp_mid,
                            row.basis,
                            row.basis_bps,
                            created_at,
                        )
                        for row in basis_rows
                    ],
                )

    def insert_orderbook_features_batch(self, rows: list[OrderbookFeatureRow]) -> None:
        if not rows:
            return
        created_at = now_ms()
        payload = [
            (
                row.activity_symbol_id,
                row.ts,
                row.exchange,
                row.best_bid,
                row.best_ask,
                row.mid,
                row.spread_bps,
                row.depth_bid_25bps,
                row.depth_ask_25bps,
                row.impact_buy_500,
                row.impact_sell_500,
                row.impact_buy_1000,
                row.impact_sell_1000,
                created_at,
            )
            for row in rows
        ]
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO orderbook_features (
                    activity_symbol_id, ts, exchange, best_bid, best_ask, mid, spread_bps,
                    depth_bid_25bps, depth_ask_25bps, impact_buy_500, impact_sell_500,
                    impact_buy_1000, impact_sell_1000, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )

    def insert_orderbook_snapshots_raw_batch(self, rows: list[OrderbookSnapshotRawRow]) -> None:
        if not rows:
            return
        created_at = now_ms()
        payload = [
            (
                row.activity_symbol_id,
                row.ts,
                row.exchange,
                row.raw_bids_json,
                row.raw_asks_json,
                row.source,
                created_at,
            )
            for row in rows
        ]
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO orderbook_snapshots_raw (
                    activity_symbol_id, ts, exchange, raw_bids_json, raw_asks_json,
                    source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )

    def insert_funding_snapshots_batch(self, rows: list[FundingSnapshotRow]) -> None:
        if not rows:
            return
        created_at = now_ms()
        payload = [
            (
                row.activity_symbol_id,
                row.ts,
                row.exchange,
                row.funding_rate,
                row.next_funding_time,
                created_at,
            )
            for row in rows
        ]
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO funding_snapshots (
                    activity_symbol_id, ts, exchange, funding_rate, next_funding_time, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                payload,
            )

    def insert_basis_snapshots_batch(self, rows: list[BasisSnapshotRow]) -> None:
        if not rows:
            return
        created_at = now_ms()
        payload = [
            (
                row.activity_symbol_id,
                row.ts,
                row.exchange,
                row.spot_mid,
                row.perp_mid,
                row.basis,
                row.basis_bps,
                created_at,
            )
            for row in rows
        ]
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO basis_snapshots (
                    activity_symbol_id, ts, exchange, spot_mid, perp_mid, basis, basis_bps, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )

    def get_open_recording_log(self, activity_symbol_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM recording_log
                WHERE activity_symbol_id = ? AND ended_at IS NULL
                ORDER BY id DESC LIMIT 1
                """,
                (activity_symbol_id,),
            ).fetchone()

    def append_recording_gap(self, log_id: int, gap: dict[str, Any]) -> None:
        with self.connect() as conn:
            row = conn.execute("SELECT gaps_json, gap_count FROM recording_log WHERE id = ?", (log_id,)).fetchone()
            if row is None:
                return
            gaps = orjson.loads(row["gaps_json"])
            if not isinstance(gaps, list):
                gaps = []
            gaps.append(gap)
            conn.execute(
                """
                UPDATE recording_log
                SET gaps_json = ?, gap_count = ?, updated_at = ?
                WHERE id = ?
                """,
                (orjson.dumps(gaps).decode("utf-8"), int(row["gap_count"]) + 1, now_ms(), log_id),
            )
