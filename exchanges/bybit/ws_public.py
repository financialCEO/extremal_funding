from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

import orjson
from websockets.asyncio.client import ClientConnection, connect


logger = logging.getLogger(__name__)


class BybitPublicWsConnection:
    """Bybit v5 public linear WebSocket connection."""

    def __init__(self, ws_url: str, name: str) -> None:
        self.ws_url = ws_url
        self.name = name
        self.websocket: ClientConnection | None = None

    async def __aenter__(self) -> "BybitPublicWsConnection":
        self.websocket = await connect(
            self.ws_url,
            ping_interval=20,
            ping_timeout=10,
            max_queue=None,
        )
        logger.info("%s websocket connected", self.name)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.websocket is not None:
            await self.websocket.close()
            logger.info("%s websocket closed", self.name)
            self.websocket = None

    async def subscribe(self, topics: Iterable[str]) -> None:
        topic_list = list(topics)
        if not topic_list:
            return
        await self._send({"op": "subscribe", "args": topic_list})
        logger.info("%s subscribed to %s topics", self.name, len(topic_list))

    async def unsubscribe(self, topics: Iterable[str]) -> None:
        topic_list = list(topics)
        if not topic_list:
            return
        await self._send({"op": "unsubscribe", "args": topic_list})
        logger.info("%s unsubscribed from %s topics", self.name, len(topic_list))

    async def recv(self) -> str:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        message = await self.websocket.recv()
        if isinstance(message, bytes):
            return message.decode("utf-8")
        return message

    async def _send(self, payload: dict[str, object]) -> None:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        await self.websocket.send(orjson.dumps(payload).decode("utf-8"))


async def bybit_websocket_reader(
    ws_url: str,
    name: str,
    topics: list[str],
    output_queue: asyncio.Queue[str],
    stop_event: asyncio.Event,
) -> None:
    """Read Bybit WS messages into a queue with reconnect on failure."""
    while not stop_event.is_set():
        try:
            async with BybitPublicWsConnection(ws_url, name) as connection:
                await connection.subscribe(topics)
                while not stop_event.is_set():
                    message = await connection.recv()
                    await output_queue.put(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s websocket failed; reconnecting in 3 seconds", name)
            await asyncio.sleep(3)
