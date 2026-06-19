from __future__ import annotations

import logging
from dataclasses import dataclass

from app.exchanges.bybit_rest_client import BybitRestClient
from app.config import Settings
from app.db import Database
from app.models import FundingTicker, InstrumentInfo


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ScanResult:
    added_or_updated: int
    dropped: int
    observed: int
    top_candidates: list[FundingTicker]


class FundingScanner:
    def __init__(self, settings: Settings, db: Database, rest: BybitRestClient) -> None:
        self.settings = settings
        self.db = db
        self.rest = rest

    async def scan_once(self, top_limit: int = 30) -> ScanResult:
        instruments = await self.rest.get_linear_instruments()
        tickers = await self.rest.get_linear_tickers()
        valid_tickers = [ticker for ticker in tickers if ticker.symbol in instruments]
        valid_tickers.sort(key=lambda item: abs(item.funding_rate), reverse=True)

        active_symbols = self.db.get_active_symbols(exchange="bybit")
        added_or_updated = 0
        dropped = 0
        observed = 0

        for ticker in valid_tickers:
            instrument = instruments[ticker.symbol]
            abs_rate = abs(ticker.funding_rate)
            if abs_rate >= self.settings.funding_enter_threshold:
                self._add_or_update_event(ticker, instrument)
                added_or_updated += 1
                observed += 1
            elif ticker.symbol in active_symbols and abs_rate < self.settings.funding_exit_threshold:
                reason = (
                    f"abs funding {abs_rate:.6f} dropped below "
                    f"{self.settings.funding_exit_threshold:.6f}"
                )
                self.db.insert_funding_observation(ticker, "DROPPED_FUNDING_NORMALIZED", reason)
                dropped += self.db.mark_symbol_dropped(ticker.symbol, reason)
                observed += 1
            elif ticker.symbol in active_symbols:
                self.db.insert_funding_observation(ticker, "WATCHING", "active symbol still above exit threshold")
                observed += 1

        logger.info(
            "Scan complete: added_or_updated=%s dropped=%s observed=%s",
            added_or_updated,
            dropped,
            observed,
        )
        return ScanResult(
            added_or_updated=added_or_updated,
            dropped=dropped,
            observed=observed,
            top_candidates=valid_tickers[:top_limit],
        )

    def _add_or_update_event(self, ticker: FundingTicker, instrument: InstrumentInfo) -> None:
        reason = (
            f"abs funding {abs(ticker.funding_rate):.6f} >= "
            f"{self.settings.funding_enter_threshold:.6f}"
        )
        self.db.upsert_event_from_ticker(
            ticker=ticker,
            instrument=instrument,
            status="ELIGIBLE",
            source="bybit_rest_tickers",
            reason=reason,
        )
        self.db.insert_funding_observation(ticker, "ELIGIBLE", reason)
