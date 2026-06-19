from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.utils import setup_logging  # noqa: E402


logger = logging.getLogger(__name__)

BPS_WINDOWS = (10, 25, 50, 100)


@dataclass(slots=True)
class OrderbookMetrics:
    bid_depth_10bps: float | None
    ask_depth_10bps: float | None
    bid_depth_25bps: float | None
    ask_depth_25bps: float | None
    bid_depth_50bps: float | None
    ask_depth_50bps: float | None
    bid_depth_100bps: float | None
    ask_depth_100bps: float | None
    imbalance_10bps: float | None
    imbalance_25bps: float | None


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def parse_levels(raw_json: str) -> list[tuple[float, float]]:
    levels = orjson.loads(raw_json)
    if not isinstance(levels, list):
        return []

    parsed: list[tuple[float, float]] = []
    for level in levels:
        if not isinstance(level, list) or len(level) < 2:
            continue
        try:
            price = float(level[0])
            size = float(level[1])
        except (TypeError, ValueError):
            continue
        if price <= 0 or size <= 0:
            continue
        parsed.append((price, size))
    return parsed


def calculate_metrics(raw_bids_json: str, raw_asks_json: str) -> OrderbookMetrics:
    bids = parse_levels(raw_bids_json)
    asks = parse_levels(raw_asks_json)
    if not bids or not asks:
        return _empty_metrics()

    best_bid = max(price for price, _ in bids)
    best_ask = min(price for price, _ in asks)

    bid_depths: dict[int, float] = {}
    ask_depths: dict[int, float] = {}

    for bps in BPS_WINDOWS:
        bid_min_price = best_bid * (1 - bps / 10_000)
        ask_max_price = best_ask * (1 + bps / 10_000)
        bid_depths[bps] = _sum_notional(
            (price, size) for price, size in bids if bid_min_price <= price <= best_bid
        )
        ask_depths[bps] = _sum_notional(
            (price, size) for price, size in asks if best_ask <= price <= ask_max_price
        )

    return OrderbookMetrics(
        bid_depth_10bps=bid_depths[10],
        ask_depth_10bps=ask_depths[10],
        bid_depth_25bps=bid_depths[25],
        ask_depth_25bps=ask_depths[25],
        bid_depth_50bps=bid_depths[50],
        ask_depth_50bps=ask_depths[50],
        bid_depth_100bps=bid_depths[100],
        ask_depth_100bps=ask_depths[100],
        imbalance_10bps=_imbalance(bid_depths[10], ask_depths[10]),
        imbalance_25bps=_imbalance(bid_depths[25], ask_depths[25]),
    )


def backfill(
    db_path: Path,
    batch_size: int,
    limit: int | None,
    event_id: int | None,
    dry_run: bool,
) -> None:
    conn = connect(db_path)
    try:
        total_selected = 0
        total_updated = 0
        while True:
            rows = _fetch_rows(conn, batch_size=batch_size, limit=limit, event_id=event_id)
            if not rows:
                break

            updates: list[tuple[Any, ...]] = []
            for row in rows:
                metrics = calculate_metrics(row["raw_bids_json"], row["raw_asks_json"])
                updates.append(
                    (
                        metrics.bid_depth_10bps,
                        metrics.ask_depth_10bps,
                        metrics.bid_depth_25bps,
                        metrics.ask_depth_25bps,
                        metrics.bid_depth_50bps,
                        metrics.ask_depth_50bps,
                        metrics.bid_depth_100bps,
                        metrics.ask_depth_100bps,
                        metrics.imbalance_10bps,
                        metrics.imbalance_25bps,
                        row["id"],
                    )
                )

            total_selected += len(rows)
            if dry_run:
                logger.info("Dry run: calculated metrics for %s rows", len(rows))
                break

            conn.executemany(
                """
                UPDATE orderbook_snapshots
                SET bid_depth_10bps = ?,
                    ask_depth_10bps = ?,
                    bid_depth_25bps = ?,
                    ask_depth_25bps = ?,
                    bid_depth_50bps = ?,
                    ask_depth_50bps = ?,
                    bid_depth_100bps = ?,
                    ask_depth_100bps = ?,
                    imbalance_10bps = ?,
                    imbalance_25bps = ?
                WHERE id = ?
                """,
                updates,
            )
            conn.commit()
            total_updated += len(updates)
            logger.info("Updated %s rows, total_updated=%s", len(updates), total_updated)

            if limit is not None and total_selected >= limit:
                break

        logger.info(
            "Backfill complete: selected=%s updated=%s dry_run=%s",
            total_selected,
            total_updated,
            dry_run,
        )
    finally:
        conn.close()


def _fetch_rows(
    conn: sqlite3.Connection,
    batch_size: int,
    limit: int | None,
    event_id: int | None,
) -> list[sqlite3.Row]:
    effective_limit = batch_size if limit is None else min(batch_size, limit)
    params: list[Any] = []
    where = "bid_depth_10bps IS NULL"
    if event_id is not None:
        where += " AND event_id = ?"
        params.append(event_id)
    params.append(effective_limit)
    return conn.execute(
        f"""
        SELECT id, raw_bids_json, raw_asks_json
        FROM orderbook_snapshots
        WHERE {where}
        ORDER BY id
        LIMIT ?
        """,
        params,
    ).fetchall()


def _sum_notional(levels: Any) -> float:
    return sum(price * size for price, size in levels)


def _imbalance(bid_depth: float, ask_depth: float) -> float | None:
    total = bid_depth + ask_depth
    if total <= 0:
        return None
    return (bid_depth - ask_depth) / total


def _empty_metrics() -> OrderbookMetrics:
    return OrderbookMetrics(
        bid_depth_10bps=None,
        ask_depth_10bps=None,
        bid_depth_25bps=None,
        ask_depth_25bps=None,
        bid_depth_50bps=None,
        ask_depth_50bps=None,
        bid_depth_100bps=None,
        ask_depth_100bps=None,
        imbalance_10bps=None,
        imbalance_25bps=None,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backfill orderbook depth and imbalance metrics.")
    parser.add_argument("--db-path", type=Path, default=settings.db_path)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--event-id", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.log_level)
    backfill(
        db_path=args.db_path,
        batch_size=args.batch_size,
        limit=args.limit,
        event_id=args.event_id,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
