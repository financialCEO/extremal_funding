from __future__ import annotations

from typing import Any

from exchanges.common.orderbook_state import LiveOrderbookState, _apply_delta, _levels_to_dict
from exchanges.common.parsing import parse_float, parse_int
from app.utils import now_ms


def orderbook_subscribe_arg(inst_id: str, channel: str) -> dict[str, str]:
    return {"channel": channel, "instId": inst_id}


def ticker_subscribe_arg(inst_id: str) -> dict[str, str]:
    return {"channel": "tickers", "instId": inst_id}


def parse_okx_ticker_message(message: dict[str, Any]) -> tuple[str, float | None, float | None] | None:
    arg = message.get("arg")
    if not isinstance(arg, dict) or str(arg.get("channel") or "") != "tickers":
        return None
    data_items = message.get("data")
    if not isinstance(data_items, list) or not data_items:
        return None
    row = data_items[0]
    if not isinstance(row, dict):
        return None
    symbol = str(row.get("instId") or arg.get("instId") or "")
    if not symbol:
        return None
    return symbol, parse_float(row.get("bidPx")), parse_float(row.get("askPx"))


def apply_okx_orderbook_message(state: LiveOrderbookState, message: dict[str, Any]) -> bool:
    """Apply OKX v5 books WS message to state. Returns True if applied."""
    arg = message.get("arg")
    if not isinstance(arg, dict):
        return False
    channel = str(arg.get("channel") or "")
    if not channel.startswith("books"):
        return False
    symbol = str(arg.get("instId") or "")
    if symbol and state.symbol != symbol:
        return False
    data_items = message.get("data")
    if not isinstance(data_items, list):
        return False
    action = str(message.get("action") or "")
    applied = False
    for data in data_items:
        if not isinstance(data, dict):
            continue
        message_ts = parse_int(data.get("ts"))
        if message_ts is not None and state.ts_exchange is not None and message_ts < state.ts_exchange:
            continue
        state.ts_exchange = message_ts or state.ts_exchange
        if action == "snapshot" or not state.is_ready:
            state.bids = _levels_to_dict(data.get("bids", []))
            state.asks = _levels_to_dict(data.get("asks", []))
            state.is_ready = True
            state.mark_updated(now_ms())
            applied = True
        else:
            _apply_delta(state.bids, data.get("bids", []))
            _apply_delta(state.asks, data.get("asks", []))
            state.is_ready = True
            state.mark_updated(now_ms())
            applied = True
    return applied
