from __future__ import annotations

import math
from typing import Iterable

from visual.common import estimate_market_impact_bps


def mid_from_best(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return None
    return (bid + ask) / 2.0


def spread_bps(bid: float | None, ask: float | None) -> float | None:
    mid = mid_from_best(bid, ask)
    if mid is None or bid is None or ask is None:
        return None
    return (ask - bid) / mid * 10_000


def depth_within_bps(
    levels: Iterable[tuple[float, float]],
    *,
    side: str,
    mid: float,
    bps: float,
) -> float:
    threshold = mid * (bps / 10_000.0)
    total = 0.0
    for price, size in levels:
        if size <= 0 or price <= 0:
            continue
        if side == "bid":
            if mid - price <= threshold:
                total += price * size
        else:
            if price - mid <= threshold:
                total += price * size
    return total


def build_orderbook_features(
    *,
    activity_symbol_id: int,
    ts: int,
    exchange: str,
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
) -> dict[str, float | None]:
    best_bid = bids[0][0] if bids else None
    best_ask = asks[0][0] if asks else None
    mid = mid_from_best(best_bid, best_ask)
    if mid is None:
        return {
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid": None,
            "spread_bps": None,
            "depth_bid_25bps": None,
            "depth_ask_25bps": None,
            "impact_buy_500": None,
            "impact_sell_500": None,
            "impact_buy_1000": None,
            "impact_sell_1000": None,
        }
    return {
        "best_bid": best_bid,
        "best_ask": best_ask,
        "mid": mid,
        "spread_bps": spread_bps(best_bid, best_ask),
        "depth_bid_25bps": depth_within_bps(bids, side="bid", mid=mid, bps=25.0),
        "depth_ask_25bps": depth_within_bps(asks, side="ask", mid=mid, bps=25.0),
        "impact_buy_500": _finite(estimate_market_impact_bps("buy", 500.0, bids, asks)),
        "impact_sell_500": _finite(estimate_market_impact_bps("sell", 500.0, bids, asks)),
        "impact_buy_1000": _finite(estimate_market_impact_bps("buy", 1000.0, bids, asks)),
        "impact_sell_1000": _finite(estimate_market_impact_bps("sell", 1000.0, bids, asks)),
    }


def compute_basis(
    *,
    spot_mid: float | None,
    perp_mid: float | None,
    direct_basis: float | None = None,
) -> tuple[float | None, float | None]:
    if direct_basis is not None and not math.isnan(direct_basis):
        return direct_basis, direct_basis * 10_000
    if spot_mid is None or perp_mid is None or spot_mid <= 0:
        return None, None
    basis = perp_mid / spot_mid - 1.0
    return basis, basis * 10_000


def _finite(value: float) -> float | None:
    if value is None or math.isnan(value) or math.isinf(value):
        return None
    return float(value)
