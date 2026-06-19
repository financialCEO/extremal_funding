from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterable

from websockets.asyncio.client import ClientConnection, connect

from app.config import Settings
from app.rate_limiter import TokenBucket


logger = logging.getLogger(__name__)
_CONNECT_BUCKETS: dict[float, TokenBucket] = {}


class GateWsConnection:
    def __init__(self, settings: Settings, name: str) -> None:
        self.settings = settings
        self.name = name
        self.websocket: ClientConnection | None = None

    async def __aenter__(self) -> "GateWsConnection":
        self.websocket = await connect(
            self.settings.gate_ws_public_usdt_url,
            open_timeout=5,
            ping_interval=None,
            max_queue=None,
            additional_headers={"X-Gate-Size-Decimal": "1"},
        )
        logger.info("%s Gate websocket connected", self.name)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.websocket is not None:
            await self.websocket.close()
            logger.info("%s Gate websocket closed", self.name)

    async def subscribe(self, channel: str, payload: Iterable[str]) -> None:
        payload_list = list(payload)
        if not payload_list:
            return
        await self._send(channel=channel, event="subscribe", payload=payload_list)
        logger.info("%s subscribed to Gate %s payload=%s", self.name, channel, len(payload_list))

    async def ping(self) -> None:
        await self._send(channel="futures.ping", event="", payload=[])

    async def recv(self) -> str:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        message = await self.websocket.recv()
        if isinstance(message, bytes):
            return message.decode("utf-8")
        return message

    async def _send(self, channel: str, event: str, payload: list[str]) -> None:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        message = {
            "time": int(time.time()),
            "channel": channel,
            "event": event,
            "payload": payload,
        }
        await self.websocket.send(json.dumps(message, separators=(",", ":")))


async def gate_websocket_reader(
    settings: Settings,
    name: str,
    subscriptions: dict[str, list[str]],
    output_queue: asyncio.Queue[str],
    stop_event: asyncio.Event,
) -> None:
    reconnect_delay = 1.0
    while not stop_event.is_set():
        try:
            await _acquire_connect_slot(settings)
            async with GateWsConnection(settings, name) as connection:
                for channel, payload in subscriptions.items():
                    await connection.subscribe(channel, payload)
                reconnect_delay = 1.0
                connected_at = asyncio.get_running_loop().time()
                last_message_at = connected_at
                while not stop_event.is_set():
                    now = asyncio.get_running_loop().time()
                    if now - connected_at >= settings.gate_ws_refresh_interval_s:
                        logger.info("%s Gate websocket scheduled refresh", name)
                        break
                    if now - last_message_at >= settings.gate_ws_stale_timeout_s:
                        raise TimeoutError(f"{name} Gate websocket stale")
                    try:
                        message = await asyncio.wait_for(
                            connection.recv(),
                            timeout=settings.gate_ws_ping_interval_s,
                        )
                    except TimeoutError:
                        await connection.ping()
                        continue
                    last_message_at = asyncio.get_running_loop().time()
                    await output_queue.put(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s Gate websocket failed; reconnecting in %.1f seconds", name, reconnect_delay)
            await asyncio.sleep(reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, 30.0)


async def _acquire_connect_slot(settings: Settings) -> None:
    rate = settings.gate_ws_connect_rps
    if rate <= 0:
        return
    bucket = _CONNECT_BUCKETS.get(rate)
    if bucket is None:
        bucket = TokenBucket(rate, max(1.0, rate))
        _CONNECT_BUCKETS[rate] = bucket
    await bucket.acquire()
