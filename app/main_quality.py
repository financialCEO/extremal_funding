from __future__ import annotations

import argparse
import logging

from app.config import settings
from app.data_quality import DataQualityChecker
from app.db import Database
from app.utils import setup_logging


logger = logging.getLogger(__name__)


def run_quality(event_id: int) -> None:
    db = Database(settings.db_path)
    db.init_schema()
    checker = DataQualityChecker(db)
    report = checker.check_event(event_id)
    if report is None:
        logger.error("Event %s not found", event_id)
        return
    logger.info("event_id=%s symbol=%s usable=%s", report.event_id, report.symbol, report.is_usable)
    logger.info(
        "market=%s orderbook=%s pre=%s core=%s post=%s max_gap_ms=%s",
        report.market_count,
        report.orderbook_count,
        report.pre_count,
        report.core_count,
        report.post_count,
        report.max_gap_ms,
    )
    if report.notes:
        for note in report.notes:
            logger.warning("quality note: %s", note)


def main() -> None:
    parser = argparse.ArgumentParser(description="Check recorded event data quality.")
    parser.add_argument("--event-id", type=int, required=True)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    setup_logging(args.log_level)
    run_quality(args.event_id)


if __name__ == "__main__":
    main()
