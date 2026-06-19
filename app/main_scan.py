from __future__ import annotations

import argparse
import asyncio
import logging

from app.config import settings
from app.db import Database
from app.exchanges.bybit_rest_client import BybitRestClient
from app.exchanges.bybit_scanner import FundingScanner
from app.utils import ms_to_iso, setup_logging


logger = logging.getLogger(__name__)


async def run_scan(top: int) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.db_path)
    db.init_schema()
    async with BybitRestClient(settings) as rest:
        scanner = FundingScanner(settings, db, rest)
        result = await scanner.scan_once(top_limit=top)

    logger.info(
        "added_or_updated=%s dropped=%s observed=%s",
        result.added_or_updated,
        result.dropped,
        result.observed,
    )
    for ticker in result.top_candidates:
        logger.info(
            "top symbol=%s funding=%.6f next=%s bid=%s ask=%s",
            ticker.symbol,
            ticker.funding_rate,
            ms_to_iso(ticker.next_funding_ts),
            ticker.bid,
            ticker.ask,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan Bybit linear tickers for extreme funding.")
    parser.add_argument("--top", type=int, default=30, help="How many top candidates to print.")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    setup_logging(args.log_level)
    asyncio.run(run_scan(args.top))


if __name__ == "__main__":
    main()
