from __future__ import annotations

import logging
import sys
from pathlib import Path

from exchanges.common.parsing import parse_float


logger = logging.getLogger(__name__)

_GENERATED = Path(__file__).resolve().parent / "generated"
if str(_GENERATED) not in sys.path:
    sys.path.insert(0, str(_GENERATED))

from PushDataV3ApiWrapper_pb2 import PushDataV3ApiWrapper  # noqa: E402  # pyright: ignore[reportMissingImports]


def parse_mexc_spot_book_ticker(payload: bytes) -> tuple[str, float | None, float | None] | None:
    """Decode MEXC spot bookTicker protobuf push into (symbol, bid, ask)."""
    try:
        wrapper = PushDataV3ApiWrapper()
        wrapper.ParseFromString(payload)
    except Exception:
        logger.debug("Failed to parse MEXC spot protobuf payload", exc_info=True)
        return None

    symbol = wrapper.symbol or _symbol_from_channel(wrapper.channel)
    if not symbol:
        return None

    if wrapper.HasField("publicBookTickerBatch"):
        batch = wrapper.publicBookTickerBatch
        if batch.items:
            item = batch.items[0]
            return symbol, parse_float(item.bidPrice), parse_float(item.askPrice)

    if wrapper.HasField("publicBookTicker"):
        ticker = wrapper.publicBookTicker
        return symbol, parse_float(ticker.bidPrice), parse_float(ticker.askPrice)

    if wrapper.HasField("publicAggreBookTicker"):
        ticker = wrapper.publicAggreBookTicker
        return symbol, parse_float(ticker.bidPrice), parse_float(ticker.askPrice)

    return None


def _symbol_from_channel(channel: str) -> str:
    if not channel:
        return ""
    parts = channel.rsplit("@", 1)
    if len(parts) != 2:
        return ""
    return parts[1]
