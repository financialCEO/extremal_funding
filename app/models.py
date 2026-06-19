from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


ACTIVE_EVENT_STATUSES = {
    "WATCHING",
    "ELIGIBLE",
    "WAITING_FOR_CAPTURE",
    "CAPTURING_PRE",
    "FUNDING_MOMENT",
    "CAPTURING_POST",
}


@dataclass(slots=True)
class InstrumentInfo:
    symbol: str
    base_asset: str
    quote_asset: str
    settle_coin: str
    contract_type: str
    status: str
    raw: dict[str, Any]


@dataclass(slots=True)
class FundingTicker:
    symbol: str
    funding_rate: float
    next_funding_ts: int
    bid: float | None
    ask: float | None
    last_price: float | None
    mark_price: float | None
    index_price: float | None
    raw: dict[str, Any]


@dataclass(slots=True)
class FundingEvent:
    id: int
    exchange: str
    symbol: str
    base_asset: str
    quote_asset: str
    funding_rate_detected: float | None
    funding_rate_final: float | None
    next_funding_ts: int
    status: str


@dataclass(slots=True)
class TickerState:
    symbol: str
    ts_exchange: int | None = None
    funding_rate: float | None = None
    next_funding_ts: int | None = None
    bid: float | None = None
    ask: float | None = None
    bid_size: float | None = None
    ask_size: float | None = None
    last_price: float | None = None
    mark_price: float | None = None
    index_price: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class OrderbookState:
    symbol: str
    bids: dict[str, str] = field(default_factory=dict)
    asks: dict[str, str] = field(default_factory=dict)
    ts_exchange: int | None = None
    cts: int | None = None
    update_id: int | None = None
    seq: int | None = None
    is_ready: bool = False


@dataclass(slots=True)
class SnapshotBundle:
    event_id: int
    symbol: str
    ts_local: int
    ts_exchange_ticker: int | None
    ts_exchange_orderbook: int | None
    seconds_to_funding: float
    ticker: TickerState | None
    bids: list[list[str]]
    asks: list[list[str]]
    orderbook_update_id: int | None
    orderbook_seq: int | None
    orderbook_cts: int | None
