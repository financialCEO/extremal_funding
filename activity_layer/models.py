from __future__ import annotations

from dataclasses import dataclass
from typing import Any


ACTIVITY_TYPES = frozenset(
    {
        "listing",
        "trade_to_earn",
        "volume_competition",
        "holding_campaign",
        "earn_staking",
        "launchpool",
        "airdrop",
        "unclassified",
    }
)

RULES_TYPES = frozenset(
    {
        "trade_volume",
        "hold_balance",
        "snapshot",
        "stake_lock",
        "deposit",
        "unknown",
    }
)

SYMBOL_STATUSES = frozenset(
    {
        "spot_and_perp",
        "spot_only",
        "perp_only",
        "waiting_for_instrument",
        "instrument_not_found",
    }
)

RECORDING_STATUSES = frozenset(
    {
        "waiting_for_listing",
        "active",
        "paused",
        "completed",
        "failed",
    }
)

RECORDING_MODES = frozenset(
    {
        "normal",
        "funding_window",
        "listing_launch",
        "unclassified_low_priority",
    }
)


@dataclass(slots=True)
class RawActivity:
    exchange: str
    title: str
    url: str
    published_at_ms: int | None
    start_time_ms: int | None
    end_time_ms: int | None
    description: str = ""
    raw_type_key: str = ""
    raw_tags_json: str = "[]"
    dedup_key: str = ""


@dataclass(slots=True)
class ClassifiedActivity:
    activity_type: str
    rules_type: str
    needs_review: bool
    detected_symbols: list[str]


@dataclass(slots=True)
class ResolvedInstrument:
    exchange: str
    base_symbol: str
    spot_symbol: str | None
    perp_symbol: str | None
    has_spot: bool
    has_perp: bool
    status: str
    recording_enabled: bool


@dataclass(slots=True)
class OrderbookSnapshotRawRow:
    activity_symbol_id: int
    ts: int
    exchange: str
    raw_bids_json: str
    raw_asks_json: str
    source: str


@dataclass(slots=True)
class OrderbookFeatureRow:
    activity_symbol_id: int
    ts: int
    exchange: str
    best_bid: float | None
    best_ask: float | None
    mid: float | None
    spread_bps: float | None
    depth_bid_25bps: float | None
    depth_ask_25bps: float | None
    impact_buy_500: float | None
    impact_sell_500: float | None
    impact_buy_1000: float | None
    impact_sell_1000: float | None


@dataclass(slots=True)
class FundingSnapshotRow:
    activity_symbol_id: int
    ts: int
    exchange: str
    funding_rate: float | None
    next_funding_time: int | None


@dataclass(slots=True)
class BasisSnapshotRow:
    activity_symbol_id: int
    ts: int
    exchange: str
    spot_mid: float | None
    perp_mid: float | None
    basis: float | None
    basis_bps: float | None


@dataclass(slots=True)
class MarketSample:
    kind: str
    row: OrderbookFeatureRow | OrderbookSnapshotRawRow | FundingSnapshotRow | BasisSnapshotRow
    extra: dict[str, Any] | None = None
