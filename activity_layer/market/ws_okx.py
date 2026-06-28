from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import orjson

from activity_layer.market.ws_loop import LoopControl, make_backoff, multiplex_wait
from app.utils import now_ms
from exchanges.okx.orderbook import (
    apply_okx_orderbook_message,
    orderbook_subscribe_arg,
    parse_okx_ticker_message,
    ticker_subscribe_arg,
)
from exchanges.okx.ws_public import OkxPublicWsConnection


if TYPE_CHECKING:
    from activity_layer.market.ws_pool import WsPool


logger = logging.getLogger(__name__)


def current_subscribe_args(pool: WsPool) -> list[dict[str, str]]:
    args: list[dict[str, str]] = []
    channel = pool.settings.okx_orderbook_channel
    perp_seen: set[str] = set()
    spot_seen: set[str] = set()
    for subscription in pool._subscriptions.values():
        if subscription.exchange != "okx":
            continue
        if subscription.perp_symbol not in perp_seen:
            perp_seen.add(subscription.perp_symbol)
            args.append(orderbook_subscribe_arg(subscription.perp_symbol, channel))
        if subscription.spot_symbol and subscription.spot_symbol not in spot_seen:
            spot_seen.add(subscription.spot_symbol)
            args.append(ticker_subscribe_arg(subscription.spot_symbol))
    return args


def process_message(pool: WsPool, raw_message: str) -> None:
    try:
        message = orjson.loads(raw_message)
    except orjson.JSONDecodeError:
        logger.debug("Skipping non-JSON OKX WS message")
        return
    if not isinstance(message, dict):
        return
    arg = message.get("arg")
    if not isinstance(arg, dict):
        return
    channel = str(arg.get("channel") or "")
    inst_id = str(arg.get("instId") or "")
    if channel == "tickers":
        parsed = parse_okx_ticker_message(message)
        if parsed is None:
            return
        symbol, bid, ask = parsed
        if bid is None and ask is None:
            return
        pool.set_spot_quote("okx", symbol, bid, ask, updated_at_ms=now_ms())
        return
    if not channel.startswith("books") or not inst_id:
        return
    state = pool._books.get(("okx", inst_id))
    if state is None:
        return
    apply_okx_orderbook_message(state, message)


async def run_loop(pool: WsPool, control: LoopControl) -> None:
    backoff = make_backoff(pool.settings)
    loop = asyncio.get_running_loop()
    ping_interval = pool.settings.ws_okx_ping_interval_s
    stale_timeout = pool.settings.ws_okx_stale_timeout_s
    while not control.stop.is_set():
        args = current_subscribe_args(pool)
        if not args:
            await asyncio.sleep(0.5)
            continue
        controlled_reconnect = False
        pool.invalidate_books("okx")
        pool.invalidate_spot_quotes("okx")
        try:
            async with OkxPublicWsConnection(
                pool.settings.okx_ws_public_url,
                "al_okx_orderbook",
            ) as connection:
                await connection.subscribe(args)
                backoff.reset()
                if control.disconnect_ts is not None:
                    pool._record_gaps("okx", control.disconnect_ts, now_ms())
                    control.disconnect_ts = None
                last_message_at = loop.time()
                while not control.stop.is_set():
                    if loop.time() - last_message_at >= stale_timeout:
                        raise TimeoutError("OKX websocket stale")
                    try:
                        outcome = await multiplex_wait(
                            control.stop,
                            control.resubscribe,
                            asyncio.wait_for(connection.recv(), timeout=ping_interval),
                        )
                    except TimeoutError:
                        await connection.ping()
                        continue
                    if outcome == "stopped":
                        return
                    if outcome == "resubscribe":
                        controlled_reconnect = True
                        break
                    if outcome == "pong":
                        last_message_at = loop.time()
                        continue
                    last_message_at = loop.time()
                    process_message(pool, outcome)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("OKX WS pool disconnected")
            if control.disconnect_ts is None:
                control.disconnect_ts = now_ms()
            await backoff.wait(control.stop)
            continue
        if controlled_reconnect:
            continue
