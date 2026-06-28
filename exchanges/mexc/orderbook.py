from __future__ import annotations

from typing import Any

from exchanges.common.orderbook_state import LiveOrderbookState
from exchanges.common.parsing import parse_float, parse_int
from app.utils import now_ms


def futures_depth_subscribe(symbol: str) -> dict[str, Any]:
    return {"method": "sub.depth", "param": {"symbol": symbol}}


def spot_book_ticker_channel(symbol: str) -> str:
    return f"spot@public.bookTicker.batch.v3.api.pb@{symbol}"


def spot_book_ticker_subscribe(symbol: str) -> dict[str, Any]:
    return {
        "method": "SUBSCRIPTION",
        "params": [spot_book_ticker_channel(symbol)],
    }


def _mexc_futures_levels(raw_levels: Any) -> dict[str, str]:
    """MEXC futures depth level: [price, order_count, quantity]."""
    result: dict[str, str] = {}
    if not isinstance(raw_levels, list):
        return result
    for level in raw_levels:
        if not isinstance(level, (list, tuple)) or len(level) < 3:
            continue
        price = parse_float(level[0])
        size = parse_float(level[2])
        if price is None or size is None or price <= 0 or size <= 0:
            continue
        result[str(level[0])] = str(level[2])
    return result


def apply_mexc_futures_depth_message(state: LiveOrderbookState, message: dict[str, Any]) -> bool:
    if str(message.get("channel") or "") != "push.depth":
        return False
    symbol = str(message.get("symbol") or "")
    if symbol and state.symbol != symbol:
        return False
    data = message.get("data")
    if not isinstance(data, dict):
        return False
    message_ts = parse_int(data.get("cts")) or parse_int(message.get("ts"))
    if message_ts is not None and state.ts_exchange is not None and message_ts < state.ts_exchange:
        return False
    state.bids = _mexc_futures_levels(data.get("bids", []))
    state.asks = _mexc_futures_levels(data.get("asks", []))
    state.ts_exchange = message_ts or state.ts_exchange
    state.is_ready = bool(state.bids or state.asks)
    if state.is_ready:
        state.mark_updated(now_ms())
    return state.is_ready


def apply_mexc_spot_book_ticker_message(message: dict[str, Any]) -> tuple[str, float | None, float | None] | None:
    channel = str(message.get("channel") or "")
    if "bookTicker" not in channel:
        return None
    symbol = str(message.get("symbol") or "")
    if not symbol:
        return None
    batch = message.get("publicBookTickerBatch")
    if isinstance(batch, dict):
        items = batch.get("items")
        if isinstance(items, list) and items:
            row = items[0]
            if isinstance(row, dict):
                return symbol, parse_float(row.get("bidPrice")), parse_float(row.get("askPrice"))
    ticker = message.get("publicAggreBookTicker")
    if isinstance(ticker, dict):
        return symbol, parse_float(ticker.get("bidPrice")), parse_float(ticker.get("askPrice"))
    return None
