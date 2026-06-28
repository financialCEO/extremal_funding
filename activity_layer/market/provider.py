from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import orjson

from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase
from activity_layer.models import OrderbookSnapshotRawRow
from activity_layer.orderbook_features import build_orderbook_features, compute_basis, mid_from_best
from app.utils import now_ms
from exchanges.common.orderbook_state import OrderbookState, is_book_fresh

from .rest_provider import RestProvider
from .ws_pool import SUPPORTED_WS_EXCHANGES, WsBookTarget, WsPool


TransportKind = Literal["rest", "ws", "ws_warmup"]
SourceKind = Literal["rest", "ws"]


@dataclass(slots=True)
class OrderbookTickResult:
    raw_row: OrderbookSnapshotRawRow
    features: dict[str, float | None]
    bids: list[tuple[float, float]]
    asks: list[tuple[float, float]]


class MarketDataLayer:
    """Facade for Activity Layer market data (REST + WebSocket hybrid)."""

    def __init__(self, settings: ActivitySettings, db: ActivityDatabase) -> None:
        self.settings = settings
        self.rest = RestProvider(settings)
        self.ws_pool = WsPool(settings, db)

    async def ensure_ws(self, target: Any, log_id: int) -> None:
        await self.ws_pool.ensure(
            WsBookTarget(
                watchlist_id=target.watchlist_id,
                log_id=log_id,
                exchange=target.exchange,
                perp_symbol=target.perp_symbol,
                spot_symbol=target.spot_symbol,
            )
        )

    async def release_ws(self, watchlist_id: int) -> None:
        await self.ws_pool.release(watchlist_id)

    async def shutdown(self) -> None:
        await self.ws_pool.shutdown()

    async def get_perp_book(
        self,
        exchange: str,
        perp_symbol: str,
        transport: TransportKind = "rest",
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        if transport in ("ws", "ws_warmup"):
            if exchange not in SUPPORTED_WS_EXCHANGES:
                return [], []
            state = self.ws_pool.get_book(exchange, perp_symbol)
            if state is None or not state.is_ready:
                return [], []
            max_age_ms = int(self.settings.ws_book_stale_threshold_s * 1000)
            if not is_book_fresh(state, max_age_ms=max_age_ms, now_ms=now_ms()):
                return [], []
            return state.levels()
        return await self.rest.fetch_perp_book(exchange, perp_symbol)

    async def fetch_funding(
        self,
        exchange: str,
        perp_symbol: str,
    ) -> tuple[float | None, int | None, float | None]:
        return await self.rest.fetch_funding(exchange, perp_symbol)

    async def fetch_basis_inputs(
        self,
        exchange: str,
        spot_symbol: str,
        perp_symbol: str,
        transport: TransportKind = "rest",
    ) -> tuple[float | None, float | None, float | None]:
        perp_bids, perp_asks = await self.get_perp_book(exchange, perp_symbol, transport=transport)
        perp_mid = mid_from_best(
            perp_bids[0][0] if perp_bids else None,
            perp_asks[0][0] if perp_asks else None,
        )
        read_transport: TransportKind = "rest" if transport == "ws_warmup" else transport
        if read_transport == "ws" and exchange in ("mexc", "okx"):
            max_age_ms = int(self.settings.ws_book_stale_threshold_s * 1000)
            current_ms = now_ms()
            if self.ws_pool.is_spot_quote_fresh(
                exchange,
                spot_symbol,
                now_ms=current_ms,
                max_age_ms=max_age_ms,
            ):
                bid, ask = self.ws_pool.get_spot_quote(exchange, spot_symbol)
                spot_mid = mid_from_best(bid, ask)
            else:
                spot_mid = None
            if spot_mid is None:
                spot_mid = await self.rest.fetch_spot_mid(exchange, spot_symbol)
        else:
            spot_mid = await self.rest.fetch_spot_mid(exchange, spot_symbol)
        if exchange == "bybit":
            _, _, direct_basis = await self.rest.fetch_funding(exchange, perp_symbol)
        else:
            direct_basis = None
        return spot_mid, perp_mid, direct_basis

    async def build_orderbook_tick(
        self,
        *,
        activity_symbol_id: int,
        ts: int,
        exchange: str,
        perp_symbol: str,
        transport: TransportKind = "rest",
        source: SourceKind | None = None,
    ) -> OrderbookTickResult:
        resolved_source: SourceKind = source or ("ws" if transport == "ws" else "rest")
        bids, asks = await self.get_perp_book(exchange, perp_symbol, transport=transport)
        depth = self.settings.orderbook_raw_depth
        raw_bids, raw_asks = OrderbookState(bids, asks).top_n(depth)
        features = build_orderbook_features(
            activity_symbol_id=activity_symbol_id,
            ts=ts,
            exchange=exchange,
            bids=bids,
            asks=asks,
        )
        raw_row = OrderbookSnapshotRawRow(
            activity_symbol_id=activity_symbol_id,
            ts=ts,
            exchange=exchange,
            raw_bids_json=orjson.dumps(raw_bids).decode(),
            raw_asks_json=orjson.dumps(raw_asks).decode(),
            source=resolved_source,
        )
        return OrderbookTickResult(
            raw_row=raw_row,
            features=features,
            bids=bids,
            asks=asks,
        )


async def gather_basis(
    market: MarketDataLayer,
    exchange: str,
    spot_symbol: str,
    perp_symbol: str,
    transport: TransportKind = "rest",
) -> tuple[float | None, float | None, float | None, float | None]:
    read_transport: TransportKind = "rest" if transport == "ws_warmup" else transport
    spot_mid, perp_mid, direct_basis = await market.fetch_basis_inputs(
        exchange,
        spot_symbol,
        perp_symbol,
        transport=read_transport,
    )
    basis, basis_bps = compute_basis(spot_mid=spot_mid, perp_mid=perp_mid, direct_basis=direct_basis)
    return spot_mid, perp_mid, basis, basis_bps
