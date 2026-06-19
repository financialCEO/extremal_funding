from __future__ import annotations

import argparse
import asyncio
import logging

from app.config import settings
from app.db import Database
from app.recorder import FundingRecorder
from app.utils import now_ms, setup_logging


logger = logging.getLogger(__name__)


async def run_record(event_id: int | None, lookahead_s: float) -> None:
    db = Database(settings.db_path)
    db.init_schema()
    if event_id is not None:
        event = db.get_event(event_id)
        events = [event] if event is not None else []
    else:
        events = db.get_ready_events(now_ms(), lookahead_s=lookahead_s)

    if not events:
        logger.warning("No eligible events found. Run `python -m app.main_scan` first.")
        return

    logger.info("Recording events: %s", ", ".join(f"{event.id}:{event.symbol}" for event in events))
    recorder = FundingRecorder(settings, db)
    await recorder.record_events(events)


def main() -> None:
    parser = argparse.ArgumentParser(description="Record Bybit WS ticker/orderbook around funding events.")
    parser.add_argument("--event-id", type=int, help="Record one funding_events.id.")
    parser.add_argument(
        "--lookahead-s",
        type=float,
        default=settings.capture_pre_window_s,
        help="Record eligible events whose funding time is within this lookahead.",
    )
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    setup_logging(args.log_level)
    asyncio.run(run_record(args.event_id, args.lookahead_s))


if __name__ == "__main__":
    main()
