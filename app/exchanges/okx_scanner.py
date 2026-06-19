from __future__ import annotations

import logging
from dataclasses import dataclass

from app.config import Settings
from app.db import Database
from app.exchanges.okx_rest_client import OkxRestClient, build_okx_ticker
from app.models import FundingTicker, InstrumentInfo


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class OkxScanResult:
    added_or_updated: int
    dropped: int
    observed: int
    top_candidates: list[FundingTicker]


class OkxFundingScanner:
    def __init__(self, settings: Settings, db: Database, rest: OkxRestClient) -> None:
        self.settings = settings
        self.db = db
        self.rest = rest

    async def scan_once(self, top_limit: int = 30) -> OkxScanResult:
        instruments = await self.rest.get_swap_instruments()
        funding_rows = await self.rest.get_all_funding_rates()
        tickers = await self.rest.get_swap_tickers()
        funding_tickers: list[tuple[FundingTicker, InstrumentInfo]] = []
        for symbol, funding in funding_rows.items():
            instrument = instruments.get(symbol)
            if instrument is None:
                continue
            ticker = build_okx_ticker(funding, tickers.get(symbol))
            if ticker is not None:
                funding_tickers.append((ticker, instrument))

        funding_tickers.sort(key=lambda item: abs(item[0].funding_rate), reverse=True)
        active_symbols = self.db.get_active_symbols(exchange="okx")
        added_or_updated = 0
        dropped = 0
        observed = 0

        for ticker, instrument in funding_tickers:
            abs_rate = abs(ticker.funding_rate)
            if abs_rate >= self.settings.funding_enter_threshold:
                self._add_or_update_event(ticker, instrument)
                added_or_updated += 1
                observed += 1
            elif ticker.symbol in active_symbols and abs_rate < self.settings.funding_exit_threshold:
                reason = (
                    f"OKX abs funding {abs_rate:.6f} dropped below "
                    f"{self.settings.funding_exit_threshold:.6f}"
                )
                self.db.insert_funding_observation(ticker, "DROPPED_FUNDING_NORMALIZED", reason, exchange="okx")
                dropped += self.db.mark_symbol_dropped(ticker.symbol, reason, exchange="okx")
                observed += 1
            elif ticker.symbol in active_symbols:
                self.db.insert_funding_observation(
                    ticker,
                    "WATCHING",
                    "OKX active symbol still above exit threshold",
                    exchange="okx",
                )
                observed += 1

        logger.info(
            "OKX scan complete: added_or_updated=%s dropped=%s observed=%s",
            added_or_updated,
            dropped,
            observed,
        )
        return OkxScanResult(
            added_or_updated=added_or_updated,
            dropped=dropped,
            observed=observed,
            top_candidates=[ticker for ticker, _ in funding_tickers[:top_limit]],
        )

    def _add_or_update_event(self, ticker: FundingTicker, instrument: InstrumentInfo) -> None:
        reason = (
            f"OKX abs funding {abs(ticker.funding_rate):.6f} >= "
            f"{self.settings.funding_enter_threshold:.6f}"
        )
        self.db.upsert_event_from_ticker(
            ticker=ticker,
            instrument=instrument,
            status="ELIGIBLE",
            source="okx_rest_funding_rate",
            reason=reason,
            exchange="okx",
        )
        self.db.insert_funding_observation(ticker, "ELIGIBLE", reason, exchange="okx")
