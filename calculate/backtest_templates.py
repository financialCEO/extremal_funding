from __future__ import annotations

import argparse
import bisect
import hashlib
import logging
import math
import sqlite3
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Any

import orjson

from app.config import settings
from app.db import Database
from app.utils import now_ms, setup_logging
from visual.common import parse_levels


logger = logging.getLogger(__name__)

ENGINE_VERSION = "3"
TAKER_FEE = 0.00055
MAX_OFFSET_DISTANCE_S = 1.1
POSITION_SIZES_USD = (200, 500, 700, 1000, 1500, 2000, 3000)
STOP_BPS_VALUES: tuple[int | None, ...] = (None, 50, 80)
PRE_ENTRY_OFFSETS_S = (-60, -30, -20, -10)
PRE_EXIT_OFFSETS_S = (-3, -2, -1)
HOLD_EXIT_OFFSETS_S = (5, 10, 30, 60, 120)
POST_ENTRY_OFFSETS_S = (1, 5, 10, 15)
POST_EXIT_OFFSETS_S = (30, 60, 120, 300)
REVERSE_OFFSETS_S = (1, 5, 10)
FINAL_EXIT_OFFSETS_S = (10, 30, 50, 60, 100, 120, 200, 300)
CONFIRM_OFFSETS_S = (1, 5, 10)
CONFIRM_THRESHOLDS_BPS = (5, 10, 20)
REVERSE_EXIT_PAIRS = tuple(
    (reverse_offset, final_exit_offset)
    for reverse_offset in REVERSE_OFFSETS_S
    for final_exit_offset in FINAL_EXIT_OFFSETS_S
    if final_exit_offset > reverse_offset
)
CONFIRM_EXIT_PAIRS = tuple(
    (confirm_offset, final_exit_offset)
    for confirm_offset in CONFIRM_OFFSETS_S
    for final_exit_offset in FINAL_EXIT_OFFSETS_S
    if final_exit_offset > confirm_offset
)

EXPECTED_COMBINATIONS_PER_EVENT = len(POSITION_SIZES_USD) * len(STOP_BPS_VALUES) * (
    len(PRE_ENTRY_OFFSETS_S) * len(PRE_EXIT_OFFSETS_S)
    + len(PRE_ENTRY_OFFSETS_S) * len(HOLD_EXIT_OFFSETS_S)
    + len(POST_ENTRY_OFFSETS_S) * len(POST_EXIT_OFFSETS_S)
    + len(PRE_ENTRY_OFFSETS_S) * len(REVERSE_EXIT_PAIRS)
    + len(PRE_ENTRY_OFFSETS_S)
    * len(CONFIRM_EXIT_PAIRS)
    * len(CONFIRM_THRESHOLDS_BPS)
)


@dataclass(slots=True)
class BookPoint:
    index: int
    offset_s: float
    bids: list[tuple[float, float]]
    asks: list[tuple[float, float]]
    mid: float


@dataclass(slots=True)
class BacktestStats:
    events_selected: int = 0
    combinations_total: int = 0
    inserted: int = 0
    skipped_existing: int = 0
    valid: int = 0
    invalid: int = 0


class EventMarket:
    def __init__(self, points: list[BookPoint]) -> None:
        self.points = points
        self.offsets = [point.offset_s for point in points]
        self._execution_cache: dict[tuple[int, str, float], float | None] = {}

    def nearest(self, offset_s: float) -> BookPoint | None:
        if not self.points:
            return None
        position = bisect.bisect_left(self.offsets, offset_s)
        candidates: list[BookPoint] = []
        if position < len(self.points):
            candidates.append(self.points[position])
        if position > 0:
            candidates.append(self.points[position - 1])
        point = min(candidates, key=lambda item: abs(item.offset_s - offset_s))
        if abs(point.offset_s - offset_s) > MAX_OFFSET_DISTANCE_S:
            return None
        return point

    def between(self, start_s: float, end_s: float) -> list[BookPoint]:
        left = bisect.bisect_right(self.offsets, start_s)
        right = bisect.bisect_right(self.offsets, end_s)
        return self.points[left:right]

    def execute(self, point: BookPoint, side: str, notional_usd: float) -> float | None:
        key = (point.index, side, float(notional_usd))
        if key in self._execution_cache:
            return self._execution_cache[key]
        result = _execution_vwap(point, side, notional_usd)
        self._execution_cache[key] = result
        return result


def _execution_vwap(point: BookPoint, side: str, notional_usd: float) -> float | None:
    if side == "buy":
        remaining = notional_usd
        total_qty = 0.0
        total_cost = 0.0
        for price, size in point.asks:
            level_notional = price * size
            take_notional = min(remaining, level_notional)
            total_qty += take_notional / price
            total_cost += take_notional
            remaining -= take_notional
            if remaining <= 1e-9:
                break
        if remaining > 1e-9 or total_qty <= 0:
            return None
        return total_cost / total_qty

    if not point.bids:
        return None
    best_bid = point.bids[0][0]
    target_qty = notional_usd / best_bid
    remaining_qty = target_qty
    total_qty = 0.0
    total_proceeds = 0.0
    for price, size in point.bids:
        take_qty = min(remaining_qty, size)
        total_qty += take_qty
        total_proceeds += take_qty * price
        remaining_qty -= take_qty
        if remaining_qty <= 1e-12:
            break
    if remaining_qty > 1e-12 or total_qty <= 0:
        return None
    return total_proceeds / total_qty


def _entry_side(direction: int) -> str:
    return "buy" if direction > 0 else "sell"


def _exit_side(direction: int) -> str:
    return "sell" if direction > 0 else "buy"


def _price_return(direction: int, entry_price: float, exit_price: float) -> float:
    return direction * (exit_price / entry_price - 1)


def _find_stop(
    market: EventMarket,
    start_s: float,
    end_s: float,
    direction: int,
    entry_price: float,
    stop_bps: int | None,
) -> BookPoint | None:
    if stop_bps is None:
        return None
    threshold = -stop_bps / 10_000
    for point in market.between(start_s, end_s):
        unrealized = direction * (point.mid / entry_price - 1)
        if unrealized <= threshold:
            return point
    return None


def _load_event_market(conn: sqlite3.Connection, event_id: int) -> EventMarket:
    rows = conn.execute(
        """
        SELECT seconds_to_funding, raw_bids_json, raw_asks_json
        FROM orderbook_snapshots
        WHERE event_id = ?
        ORDER BY seconds_to_funding, ts_local
        """,
        (event_id,),
    ).fetchall()
    points: list[BookPoint] = []
    for row in rows:
        bids = parse_levels(row["raw_bids_json"], reverse=True)
        asks = parse_levels(row["raw_asks_json"], reverse=False)
        if not bids or not asks:
            continue
        best_bid = bids[0][0]
        best_ask = asks[0][0]
        if best_bid <= 0 or best_ask < best_bid:
            continue
        points.append(
            BookPoint(
                index=len(points),
                offset_s=float(row["seconds_to_funding"]),
                bids=bids,
                asks=asks,
                mid=(best_bid + best_ask) / 2,
            )
        )
    return EventMarket(points)


def _params_hash(params: dict[str, Any]) -> tuple[str, str]:
    raw = orjson.dumps(params, option=orjson.OPT_SORT_KEYS).decode("utf-8")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20], raw


def _result_base(
    event_id: int,
    template_name: str,
    size: float,
    params: dict[str, Any],
) -> dict[str, Any]:
    params_hash, params_json = _params_hash(params)
    return {
        "event_id": event_id,
        "engine_version": ENGINE_VERSION,
        "template_name": template_name,
        "position_size_usd": float(size),
        "params_hash": params_hash,
        "params_json": params_json,
        "entry_offset_s": params.get("entry_offset_s"),
        "exit_offset_s": params.get("exit_offset_s"),
        "reverse_offset_s": params.get("reverse_offset_s"),
        "reverse_hold_s": params.get("reverse_hold_s"),
        "final_exit_offset_s": params.get("final_exit_offset_s"),
        "confirm_offset_s": params.get("confirm_offset_s"),
        "confirm_threshold_bps": params.get("confirm_threshold_bps"),
        "stop_bps": params.get("stop_bps"),
        "price_entry": None,
        "price_reverse": None,
        "price_exit": None,
        "gross_return": None,
        "funding_income": None,
        "fees": None,
        "net_return": None,
        "stopped": 0,
        "stop_phase": None,
        "exit_reason": None,
        "is_valid": 0,
        "invalid_reason": None,
        "calculated_at_ms": now_ms(),
    }


def _invalid(result: dict[str, Any], reason: str) -> dict[str, Any]:
    result["invalid_reason"] = reason
    result["exit_reason"] = "invalid"
    return result


def _finish(
    result: dict[str, Any],
    gross_return: float,
    funding_income: float,
    fee_operations: int,
    exit_reason: str,
) -> dict[str, Any]:
    fees = fee_operations * TAKER_FEE
    result.update(
        {
            "gross_return": gross_return + funding_income,
            "funding_income": funding_income,
            "fees": fees,
            "net_return": gross_return + funding_income - fees,
            "exit_reason": exit_reason,
            "is_valid": 1,
            "invalid_reason": None,
        }
    )
    return result


def _simple_trade(
    event_id: int,
    market: EventMarket,
    template_name: str,
    size: float,
    direction: int,
    funding_rate: float,
    entry_offset: float,
    exit_offset: float,
    stop_bps: int | None,
    include_funding: bool,
) -> dict[str, Any]:
    params = {
        "entry_offset_s": entry_offset,
        "exit_offset_s": exit_offset,
        "stop_bps": stop_bps,
    }
    result = _result_base(event_id, template_name, size, params)
    entry_point = market.nearest(entry_offset)
    exit_point = market.nearest(exit_offset)
    if entry_point is None or exit_point is None:
        return _invalid(result, "missing snapshot near entry or exit offset")
    entry_price = market.execute(entry_point, _entry_side(direction), size)
    if entry_price is None:
        return _invalid(result, "insufficient orderbook depth at entry")

    stop_point = _find_stop(
        market,
        entry_point.offset_s,
        exit_point.offset_s,
        direction,
        entry_price,
        stop_bps,
    )
    actual_exit = stop_point or exit_point
    exit_price = market.execute(actual_exit, _exit_side(direction), size)
    if exit_price is None:
        return _invalid(result, "insufficient orderbook depth at exit")

    result["price_entry"] = entry_price
    result["price_exit"] = exit_price
    if stop_point is not None:
        result["stopped"] = 1
        result["stop_phase"] = "pre" if entry_offset < 0 else "reverse"
    funding_income = (
        abs(funding_rate)
        if include_funding and entry_point.offset_s < 0 <= actual_exit.offset_s
        else 0.0
    )
    gross = _price_return(direction, entry_price, exit_price)
    return _finish(
        result,
        gross_return=gross,
        funding_income=funding_income,
        fee_operations=2,
        exit_reason="stop" if stop_point is not None else "scheduled_exit",
    )


def _pre_then_reverse(
    event_id: int,
    market: EventMarket,
    template_name: str,
    size: float,
    direction: int,
    funding_rate: float,
    entry_offset: float,
    reverse_offset: float,
    final_exit: float,
    stop_bps: int | None,
    confirm_threshold_bps: int | None = None,
) -> dict[str, Any]:
    reverse_hold = final_exit - reverse_offset
    params = {
        "entry_offset_s": entry_offset,
        "exit_offset_s": final_exit,
        "reverse_offset_s": reverse_offset,
        "reverse_hold_s": reverse_hold,
        "final_exit_offset_s": final_exit,
        "confirm_offset_s": reverse_offset if confirm_threshold_bps is not None else None,
        "confirm_threshold_bps": confirm_threshold_bps,
        "stop_bps": stop_bps,
    }
    result = _result_base(event_id, template_name, size, params)
    entry_point = market.nearest(entry_offset)
    reverse_point = market.nearest(reverse_offset)
    final_point = market.nearest(final_exit)
    if entry_point is None or reverse_point is None or final_point is None:
        return _invalid(result, "missing snapshot near entry, reverse, or final exit")
    entry_price = market.execute(entry_point, _entry_side(direction), size)
    if entry_price is None:
        return _invalid(result, "insufficient orderbook depth at pre entry")
    result["price_entry"] = entry_price

    pre_stop = _find_stop(
        market,
        entry_point.offset_s,
        reverse_point.offset_s,
        direction,
        entry_price,
        stop_bps,
    )
    if pre_stop is not None:
        exit_price = market.execute(pre_stop, _exit_side(direction), size)
        if exit_price is None:
            return _invalid(result, "insufficient orderbook depth at pre stop")
        result.update(
            {
                "price_exit": exit_price,
                "stopped": 1,
                "stop_phase": "pre",
            }
        )
        funding_income = abs(funding_rate) if pre_stop.offset_s >= 0 else 0.0
        return _finish(
            result,
            gross_return=_price_return(direction, entry_price, exit_price),
            funding_income=funding_income,
            fee_operations=2,
            exit_reason="pre_stop",
        )

    if confirm_threshold_bps is not None:
        funding_point = market.nearest(0)
        if funding_point is None:
            return _invalid(result, "missing snapshot near funding timestamp")
        confirmation_move = -direction * (reverse_point.mid / funding_point.mid - 1)
        if confirmation_move < confirm_threshold_bps / 10_000:
            exit_price = market.execute(reverse_point, _exit_side(direction), size)
            if exit_price is None:
                return _invalid(result, "insufficient orderbook depth at confirmation exit")
            result["price_exit"] = exit_price
            return _finish(
                result,
                gross_return=_price_return(direction, entry_price, exit_price),
                funding_income=abs(funding_rate),
                fee_operations=2,
                exit_reason="confirmation_failed_close_pre",
            )

    reverse_price = market.execute(reverse_point, _exit_side(direction), size * 2)
    if reverse_price is None:
        return _invalid(result, "insufficient orderbook depth for 2x reverse")
    result["price_reverse"] = reverse_price
    pre_pnl = _price_return(direction, entry_price, reverse_price)

    reverse_direction = -direction
    reverse_stop = _find_stop(
        market,
        reverse_point.offset_s,
        final_point.offset_s,
        reverse_direction,
        reverse_price,
        stop_bps,
    )
    actual_exit = reverse_stop or final_point
    exit_price = market.execute(actual_exit, _exit_side(reverse_direction), size)
    if exit_price is None:
        return _invalid(result, "insufficient orderbook depth at reverse exit")
    result["price_exit"] = exit_price
    if reverse_stop is not None:
        result["stopped"] = 1
        result["stop_phase"] = "reverse"
    reverse_pnl = _price_return(reverse_direction, reverse_price, exit_price)
    return _finish(
        result,
        gross_return=pre_pnl + reverse_pnl,
        funding_income=abs(funding_rate),
        fee_operations=4,
        exit_reason="reverse_stop" if reverse_stop is not None else "scheduled_exit",
    )


def calculate_event_results(
    event: sqlite3.Row,
    market: EventMarket,
) -> list[dict[str, Any]]:
    event_id = int(event["id"])
    funding_rate_raw = event["funding_rate_final"]
    if funding_rate_raw is None or float(funding_rate_raw) == 0:
        funding_rate_raw = event["funding_rate_detected"]
    if funding_rate_raw is None or float(funding_rate_raw) == 0:
        return []
    funding_rate = float(funding_rate_raw)
    direction = 1 if funding_rate < 0 else -1
    results: list[dict[str, Any]] = []

    for size, entry, exit_offset, stop in product(
        POSITION_SIZES_USD,
        PRE_ENTRY_OFFSETS_S,
        PRE_EXIT_OFFSETS_S,
        STOP_BPS_VALUES,
    ):
        results.append(
            _simple_trade(
                event_id, market, "PRE_ONLY", size, direction, funding_rate,
                entry, exit_offset, stop, include_funding=False,
            )
        )

    for size, entry, exit_offset, stop in product(
        POSITION_SIZES_USD,
        PRE_ENTRY_OFFSETS_S,
        HOLD_EXIT_OFFSETS_S,
        STOP_BPS_VALUES,
    ):
        results.append(
            _simple_trade(
                event_id, market, "HOLD_THROUGH_FUNDING", size, direction, funding_rate,
                entry, exit_offset, stop, include_funding=True,
            )
        )

    for size, entry, exit_offset, stop in product(
        POSITION_SIZES_USD,
        POST_ENTRY_OFFSETS_S,
        POST_EXIT_OFFSETS_S,
        STOP_BPS_VALUES,
    ):
        results.append(
            _simple_trade(
                event_id, market, "POST_REVERSAL_ONLY", size, -direction, funding_rate,
                entry, exit_offset, stop, include_funding=False,
            )
        )

    for size, entry, reverse_exit, stop in product(
        POSITION_SIZES_USD,
        PRE_ENTRY_OFFSETS_S,
        REVERSE_EXIT_PAIRS,
        STOP_BPS_VALUES,
    ):
        reverse, final_exit = reverse_exit
        results.append(
            _pre_then_reverse(
                event_id, market, "PRE_THEN_REVERSE", size, direction, funding_rate,
                entry, reverse, final_exit, stop,
            )
        )

    for size, entry, confirm_exit, threshold, stop in product(
        POSITION_SIZES_USD,
        PRE_ENTRY_OFFSETS_S,
        CONFIRM_EXIT_PAIRS,
        CONFIRM_THRESHOLDS_BPS,
        STOP_BPS_VALUES,
    ):
        confirm, final_exit = confirm_exit
        results.append(
            _pre_then_reverse(
                event_id, market, "PRE_THEN_CONDITIONAL_REVERSE", size, direction,
                funding_rate, entry, confirm, final_exit, stop,
                confirm_threshold_bps=threshold,
            )
        )
    return results


RESULT_COLUMNS = (
    "event_id", "engine_version", "template_name", "position_size_usd",
    "params_hash", "params_json", "entry_offset_s", "exit_offset_s",
    "reverse_offset_s", "reverse_hold_s", "final_exit_offset_s",
    "confirm_offset_s", "confirm_threshold_bps", "stop_bps", "price_entry",
    "price_reverse", "price_exit", "gross_return", "funding_income", "fees",
    "net_return", "stopped", "stop_phase", "exit_reason", "is_valid",
    "invalid_reason", "calculated_at_ms",
)


def _write_results(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    placeholders = ", ".join("?" for _ in RESULT_COLUMNS)
    updates = ", ".join(
        f"{column}=excluded.{column}"
        for column in RESULT_COLUMNS
        if column not in {"event_id", "engine_version", "template_name", "position_size_usd", "params_hash"}
    )
    conn.executemany(
        f"""
        INSERT INTO template_results ({', '.join(RESULT_COLUMNS)})
        VALUES ({placeholders})
        ON CONFLICT(event_id, engine_version, template_name, position_size_usd, params_hash)
        DO UPDATE SET {updates}
        """,
        [tuple(row[column] for column in RESULT_COLUMNS) for row in rows],
    )


def backtest_templates(
    db_path: Path,
    event_id: int | None = None,
    force: bool = False,
) -> BacktestStats:
    Database(db_path).init_schema()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if event_id is None:
            events = conn.execute(
                "SELECT * FROM funding_events WHERE status = 'RECORDED' ORDER BY id"
            ).fetchall()
        else:
            events = conn.execute(
                "SELECT * FROM funding_events WHERE id = ?",
                (event_id,),
            ).fetchall()
        stats = BacktestStats(events_selected=len(events))
        for index, event in enumerate(events, start=1):
            current_event_id = int(event["id"])
            if not force:
                existing_count = int(
                    conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM template_results
                        WHERE event_id = ? AND engine_version = ?
                        """,
                        (current_event_id, ENGINE_VERSION),
                    ).fetchone()[0]
                )
                if existing_count >= EXPECTED_COMBINATIONS_PER_EVENT:
                    stats.combinations_total += EXPECTED_COMBINATIONS_PER_EVENT
                    stats.skipped_existing += EXPECTED_COMBINATIONS_PER_EVENT
                    logger.info(
                        "Skipped complete event %s/%s: event_id=%s rows=%s",
                        index,
                        len(events),
                        current_event_id,
                        existing_count,
                    )
                    continue
            market = _load_event_market(conn, current_event_id)
            if not market.points:
                logger.warning("Skipping event_id=%s: no valid orderbook points", current_event_id)
                continue
            rows = calculate_event_results(event, market)
            stats.combinations_total += len(rows)
            if force:
                conn.execute(
                    "DELETE FROM template_results WHERE event_id = ? AND engine_version = ?",
                    (current_event_id, ENGINE_VERSION),
                )
                existing: set[tuple[str, float, str]] = set()
            else:
                existing = {
                    (str(row["template_name"]), float(row["position_size_usd"]), str(row["params_hash"]))
                    for row in conn.execute(
                        """
                        SELECT template_name, position_size_usd, params_hash
                        FROM template_results
                        WHERE event_id = ? AND engine_version = ?
                        """,
                        (current_event_id, ENGINE_VERSION),
                    )
                }
            pending = [
                row for row in rows
                if (row["template_name"], row["position_size_usd"], row["params_hash"]) not in existing
            ]
            stats.skipped_existing += len(rows) - len(pending)
            if pending:
                _write_results(conn, pending)
                conn.commit()
            stats.inserted += len(pending)
            stats.valid += sum(int(row["is_valid"]) for row in pending)
            stats.invalid += sum(not int(row["is_valid"]) for row in pending)
            logger.info(
                "Backtested event %s/%s: event_id=%s combinations=%s inserted=%s skipped=%s",
                index,
                len(events),
                current_event_id,
                len(rows),
                len(pending),
                len(rows) - len(pending),
            )
        logger.info(
            "Template backtest complete: events=%s combinations=%s inserted=%s skipped=%s valid=%s invalid=%s",
            stats.events_selected,
            stats.combinations_total,
            stats.inserted,
            stats.skipped_existing,
            stats.valid,
            stats.invalid,
        )
        return stats
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest funding strategy templates.")
    parser.add_argument("--db-path", type=Path, default=settings.db_path)
    parser.add_argument("--event-id", type=int)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.log_level)
    backtest_templates(args.db_path, event_id=args.event_id, force=args.force)


if __name__ == "__main__":
    main()
