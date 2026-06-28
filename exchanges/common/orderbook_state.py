from __future__ import annotations

from typing import Any

from exchanges.common.parsing import parse_float


class OrderbookState:
    """Static in-memory orderbook snapshot (bids/asks as price/size tuples)."""

    __slots__ = ("bids", "asks")

    def __init__(
        self,
        bids: list[tuple[float, float]] | None = None,
        asks: list[tuple[float, float]] | None = None,
    ) -> None:
        self.bids = list(bids or [])
        self.asks = list(asks or [])

    def top_n(self, depth: int) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        bids = sorted(self.bids, key=lambda item: item[0], reverse=True)[:depth]
        asks = sorted(self.asks, key=lambda item: item[0])[:depth]
        return bids, asks


class LiveOrderbookState:
    """Mutable orderbook fed by exchange WS snapshot/delta messages."""

    __slots__ = ("symbol", "bids", "asks", "is_ready", "ts_exchange", "updated_at_ms")

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.bids: dict[str, str] = {}
        self.asks: dict[str, str] = {}
        self.is_ready = False
        self.ts_exchange: int | None = None
        self.updated_at_ms: int | None = None

    def mark_updated(self, updated_at_ms: int) -> None:
        self.updated_at_ms = updated_at_ms

    def invalidate(self) -> None:
        self.is_ready = False
        self.bids.clear()
        self.asks.clear()
        self.ts_exchange = None
        self.updated_at_ms = None

    def levels(self) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        bid_levels = _dict_to_levels(self.bids, side="bid")
        ask_levels = _dict_to_levels(self.asks, side="ask")
        return bid_levels, ask_levels

    def top_n(self, depth: int) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        return OrderbookState(*self.levels()).top_n(depth)


def is_book_fresh(state: LiveOrderbookState, *, max_age_ms: int, now_ms: int) -> bool:
    if not state.is_ready:
        return False
    updated_at = state.updated_at_ms
    if updated_at is None:
        return False
    return now_ms - updated_at <= max_age_ms


def _dict_to_levels(book: dict[str, str], *, side: str) -> list[tuple[float, float]]:
    items: list[tuple[float, float]] = []
    for price_raw, size_raw in book.items():
        price = parse_float(price_raw)
        size = parse_float(size_raw)
        if price is None or size is None or price <= 0 or size <= 0:
            continue
        items.append((price, size))
    reverse = side == "bid"
    items.sort(key=lambda item: item[0], reverse=reverse)
    return items


def _levels_to_dict(levels: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(levels, list):
        return result
    for level in levels:
        price, size = _level_price_size(level)
        if price is None or size is None:
            continue
        if size != "0":
            result[price] = size
    return result


def _apply_delta(book_side: dict[str, str], levels: Any) -> None:
    if not isinstance(levels, list):
        return
    for level in levels:
        price, size = _level_price_size(level)
        if price is None or size is None:
            continue
        if size == "0":
            book_side.pop(price, None)
        else:
            book_side[price] = size


def _level_price_size(level: Any) -> tuple[str | None, str | None]:
    if isinstance(level, list) and len(level) >= 2:
        return str(level[0]), str(level[1])
    if isinstance(level, dict):
        price = level.get("p") or level.get("price")
        size = level.get("s") or level.get("size")
        if price is not None and size is not None:
            return str(price), str(size)
    return None, None
