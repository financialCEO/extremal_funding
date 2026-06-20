from __future__ import annotations

import math
from typing import Any

import orjson


def parse_levels(raw_json: str | bytes | None, reverse: bool) -> list[tuple[float, float]]:
    if not raw_json:
        return []
    try:
        levels = orjson.loads(raw_json)
    except orjson.JSONDecodeError:
        return []

    parsed: list[tuple[float, float]] = []
    if not isinstance(levels, list):
        return parsed
    for level in levels:
        if not isinstance(level, list) or len(level) < 2:
            continue
        try:
            price = float(level[0])
            size = float(level[1])
        except (TypeError, ValueError):
            continue
        if price > 0 and size > 0:
            parsed.append((price, size))
    parsed.sort(key=lambda item: item[0], reverse=reverse)
    return parsed


def estimate_market_impact_bps(
    side: str,
    position_size_usd: float,
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
) -> float:
    if side == "buy":
        if not asks:
            return math.nan
        best_ask = asks[0][0]
        remaining_usd = position_size_usd
        total_qty = 0.0
        total_cost = 0.0
        for price, size in asks:
            level_notional = price * size
            take_notional = min(remaining_usd, level_notional)
            take_qty = take_notional / price
            total_qty += take_qty
            total_cost += take_notional
            remaining_usd -= take_notional
            if remaining_usd <= 1e-9:
                break
        if remaining_usd > 1e-9 or total_qty <= 0:
            return math.nan
        avg_price = total_cost / total_qty
        return max(0.0, (avg_price - best_ask) / best_ask * 10_000)

    if not bids:
        return math.nan
    best_bid = bids[0][0]
    target_qty = position_size_usd / best_bid
    remaining_qty = target_qty
    total_proceeds = 0.0
    for price, size in bids:
        take_qty = min(remaining_qty, size)
        total_proceeds += take_qty * price
        remaining_qty -= take_qty
        if remaining_qty <= 1e-12:
            break
    if remaining_qty > 1e-12 or target_qty <= 0:
        return math.nan
    avg_price = total_proceeds / target_qty
    return max(0.0, (best_bid - avg_price) / best_bid * 10_000)


def finite_or_none(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None
