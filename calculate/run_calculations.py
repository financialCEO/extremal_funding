from __future__ import annotations

import argparse
import logging
from pathlib import Path

from app.config import settings
from app.db import Database
from app.utils import setup_logging
from calculate.backfill_orderbook_metrics import backfill
from calculate.backtest_templates import backtest_templates
from visual.visual_report import build_report, load_event_context, write_report


logger = logging.getLogger(__name__)


def run_calculations(
    db_path: Path,
    event_id: int | None,
    batch_size: int,
    force_backtest: bool,
    render_report: bool,
) -> Path | None:
    Database(db_path).init_schema()
    logger.info("Step 1/3: checking orderbook metrics")
    backfill(
        db_path=db_path,
        batch_size=batch_size,
        limit=None,
        event_id=event_id,
        dry_run=False,
    )

    logger.info("Step 2/3: calculating strategy templates")
    backtest_templates(db_path, event_id=event_id, force=force_backtest)

    if not render_report:
        logger.info("Step 3/3: report rendering skipped")
        return None
    if event_id is None:
        logger.info("Step 3/3: no report rendered without --event-id")
        return None

    logger.info("Step 3/3: rebuilding event HTML")
    context = load_event_context(db_path, event_id)
    output_path = write_report(context, build_report(context, None, None))
    logger.info("Calculation pipeline complete: %s", output_path.resolve())
    return output_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backfill missing metrics, backtest templates, and optionally rebuild one event report."
    )
    parser.add_argument("--db-path", type=Path, default=settings.db_path)
    parser.add_argument("--event-id", type=int)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--force-backtest", action="store_true")
    parser.add_argument("--no-report", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.log_level)
    run_calculations(
        db_path=args.db_path,
        event_id=args.event_id,
        batch_size=args.batch_size,
        force_backtest=args.force_backtest,
        render_report=not args.no_report,
    )


if __name__ == "__main__":
    main()
