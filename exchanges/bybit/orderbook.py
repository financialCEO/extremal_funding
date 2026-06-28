from __future__ import annotations

from typing import Any

from exchanges.common.parsing import parse_int
from exchanges.common.orderbook_state import LiveOrderbookState, _apply_delta, _levels_to_dict
from app.utils import now_ms


def orderbook_topic(symbol: str, depth: int) -> str:
    return f"orderbook.{depth}.{symbol}"


def topic_symbol(topic: str) -> str | None:
    if not topic.startswith("orderbook."):
        return None
    parts = topic.split(".")
    if len(parts) < 3:
        return None
    return parts[-1]


def apply_bybit_orderbook_message(state: LiveOrderbookState, message: dict[str, Any]) -> bool:
    """Apply Bybit v5 orderbook WS message to state. Returns True if applied."""
    topic = str(message.get("topic") or "")
    if not topic.startswith("orderbook."):
        return False
    data = message.get("data")
    if not isinstance(data, dict):
        return False
    symbol = str(data.get("s") or topic_symbol(topic) or "")
    if symbol and state.symbol != symbol:
        return False
    message_ts = parse_int(message.get("ts"))
    if message_ts is not None and state.ts_exchange is not None and message_ts < state.ts_exchange:
        return False
    state.ts_exchange = message_ts or state.ts_exchange
    msg_type = str(message.get("type") or "")
    if msg_type == "snapshot" or data.get("u") == 1:
        state.bids = _levels_to_dict(data.get("b", []))
        state.asks = _levels_to_dict(data.get("a", []))
        state.is_ready = True
        state.mark_updated(now_ms())
        return True
    if msg_type == "delta":
        _apply_delta(state.bids, data.get("b", []))
        _apply_delta(state.asks, data.get("a", []))
        state.is_ready = True
        state.mark_updated(now_ms())
        return True
    return False
