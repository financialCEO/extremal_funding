from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from app.db import Database


@dataclass(slots=True)
class QualityReport:
    event_id: int
    symbol: str
    market_count: int
    orderbook_count: int
    pre_count: int
    core_count: int
    post_count: int
    max_gap_ms: int | None
    has_bid_ask: bool
    has_orderbook: bool
    is_usable: bool
    notes: list[str]


class DataQualityChecker:
    def __init__(self, db: Database) -> None:
        self.db = db

    def check_event(self, event_id: int) -> QualityReport | None:
        with self.db.connect() as conn:
            event = conn.execute("SELECT * FROM funding_events WHERE id = ?", (event_id,)).fetchone()
            if event is None:
                return None
            counts = _snapshot_counts(conn, event_id)
            max_gap_ms = _max_market_gap_ms(conn, event_id)
            has_bid_ask = _has_bid_ask(conn, event_id)
            has_orderbook = _has_orderbook(conn, event_id)

        notes: list[str] = []
        if counts["market_count"] == 0:
            notes.append("no market snapshots")
        if counts["orderbook_count"] == 0:
            notes.append("no orderbook snapshots")
        if counts["pre_count"] == 0:
            notes.append("no pre-funding snapshots")
        if counts["core_count"] == 0:
            notes.append("no core T-10s..T+15s snapshots")
        if counts["post_count"] == 0:
            notes.append("no post-funding snapshots")
        if max_gap_ms is not None and max_gap_ms > 2_000:
            notes.append(f"large market snapshot gap: {max_gap_ms} ms")
        if not has_bid_ask:
            notes.append("missing bid/ask data")
        if not has_orderbook:
            notes.append("missing raw orderbook data")

        return QualityReport(
            event_id=event_id,
            symbol=str(event["symbol"]),
            market_count=counts["market_count"],
            orderbook_count=counts["orderbook_count"],
            pre_count=counts["pre_count"],
            core_count=counts["core_count"],
            post_count=counts["post_count"],
            max_gap_ms=max_gap_ms,
            has_bid_ask=has_bid_ask,
            has_orderbook=has_orderbook,
            is_usable=not notes,
            notes=notes,
        )


def _snapshot_counts(conn: sqlite3.Connection, event_id: int) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS market_count,
            SUM(CASE WHEN seconds_to_funding < -10 THEN 1 ELSE 0 END) AS pre_count,
            SUM(CASE WHEN seconds_to_funding BETWEEN -10 AND 15 THEN 1 ELSE 0 END) AS core_count,
            SUM(CASE WHEN seconds_to_funding > 15 THEN 1 ELSE 0 END) AS post_count
        FROM market_snapshots
        WHERE event_id = ?
        """,
        (event_id,),
    ).fetchone()
    orderbook_row = conn.execute(
        "SELECT COUNT(*) AS orderbook_count FROM orderbook_snapshots WHERE event_id = ?",
        (event_id,),
    ).fetchone()
    return {
        "market_count": int(row["market_count"] or 0),
        "pre_count": int(row["pre_count"] or 0),
        "core_count": int(row["core_count"] or 0),
        "post_count": int(row["post_count"] or 0),
        "orderbook_count": int(orderbook_row["orderbook_count"] or 0),
    }


def _max_market_gap_ms(conn: sqlite3.Connection, event_id: int) -> int | None:
    rows = conn.execute(
        """
        SELECT ts_local FROM market_snapshots
        WHERE event_id = ?
        ORDER BY ts_local ASC
        """,
        (event_id,),
    ).fetchall()
    if len(rows) < 2:
        return None
    timestamps = [int(row["ts_local"]) for row in rows]
    return max(cur - prev for prev, cur in zip(timestamps, timestamps[1:]))


def _has_bid_ask(conn: sqlite3.Connection, event_id: int) -> bool:
    row = conn.execute(
        """
        SELECT COUNT(*) AS good_count FROM market_snapshots
        WHERE event_id = ? AND bid IS NOT NULL AND ask IS NOT NULL
        """,
        (event_id,),
    ).fetchone()
    return int(row["good_count"] or 0) > 0


def _has_orderbook(conn: sqlite3.Connection, event_id: int) -> bool:
    row = conn.execute(
        """
        SELECT COUNT(*) AS good_count FROM orderbook_snapshots
        WHERE event_id = ?
          AND raw_bids_json != '[]'
          AND raw_asks_json != '[]'
        """,
        (event_id,),
    ).fetchone()
    return int(row["good_count"] or 0) > 0
