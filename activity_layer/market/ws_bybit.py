from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import orjson

from activity_layer.market.ws_loop import LoopControl, make_backoff, multiplex_wait
from app.utils import now_ms
from exchanges.bybit.orderbook import apply_bybit_orderbook_message, topic_symbol
from exchanges.bybit.ws_public import BybitPublicWsConnection


if TYPE_CHECKING:
    from activity_layer.market.ws_pool import WsPool


logger = logging.getLogger(__name__)


def current_topics(pool: WsPool) -> list[str]:
    topics: set[str] = set()
    for subscription in pool._subscriptions.values():
        if subscription.exchange == "bybit":
            topics.add(subscription.topic)
    return sorted(topics)


def process_message(pool: WsPool, raw_message: str) -> None:
    try:
        message = orjson.loads(raw_message)
    except orjson.JSONDecodeError:
        logger.debug("Skipping non-JSON Bybit WS message")
        return
    if not isinstance(message, dict):
        return
    topic = str(message.get("topic") or "")
    symbol = topic_symbol(topic)
    if symbol is None:
        return
    state = pool._books.get(("bybit", symbol))
    if state is None:
        return
    apply_bybit_orderbook_message(state, message)


async def run_loop(pool: WsPool, control: LoopControl) -> None:
    backoff = make_backoff(pool.settings)
    while not control.stop.is_set():
        topics = current_topics(pool)
        if not topics:
            await asyncio.sleep(0.5)
            continue
        controlled_reconnect = False
        pool.invalidate_books("bybit")
        try:
            async with BybitPublicWsConnection(
                pool.settings.bybit_ws_public_linear_url,
                "al_bybit_orderbook",
            ) as connection:
                await connection.subscribe(topics)
                backoff.reset()
                if control.disconnect_ts is not None:
                    pool._record_gaps("bybit", control.disconnect_ts, now_ms())
                    control.disconnect_ts = None
                while not control.stop.is_set():
                    outcome = await multiplex_wait(
                        control.stop,
                        control.resubscribe,
                        connection.recv(),
                    )
                    if outcome == "stopped":
                        return
                    if outcome == "resubscribe":
                        controlled_reconnect = True
                        break
                    process_message(pool, outcome)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Bybit WS pool disconnected")
            if control.disconnect_ts is None:
                control.disconnect_ts = now_ms()
            await backoff.wait(control.stop)
            continue
        if controlled_reconnect:
            continue
