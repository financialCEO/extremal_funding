from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

import orjson
from websockets.asyncio.client import ClientConnection, connect

from app.config import Settings


logger = logging.getLogger(__name__)


class OkxWsConnection:
    def __init__(self, settings: Settings, name: str) -> None:
        self.settings = settings
        self.name = name
        self.websocket: ClientConnection | None = None

    async def __aenter__(self) -> "OkxWsConnection":
        self.websocket = await connect(
            self.settings.okx_ws_public_url,
            open_timeout=5,
            ping_interval=None,
            max_queue=None,
        )
        logger.info("%s OKX websocket connected", self.name)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.websocket is not None:
            await self.websocket.close()
            logger.info("%s OKX websocket closed", self.name)

    async def subscribe(self, args: Iterable[dict[str, str]]) -> None:
        args_list = list(args)
        if not args_list:
            return
        await self._send({"op": "subscribe", "args": args_list})
        logger.info("%s subscribed to %s OKX args", self.name, len(args_list))

    async def ping(self) -> None:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        await self.websocket.send("ping")

    async def recv(self) -> str:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        message = await self.websocket.recv()
        if isinstance(message, bytes):
            return message.decode("utf-8")
        return message

    async def _send(self, payload: dict[str, Any]) -> None:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        await self.websocket.send(orjson.dumps(payload).decode("utf-8"))


async def okx_websocket_reader(
    settings: Settings,
    name: str,
    args: list[dict[str, str]],
    output_queue: asyncio.Queue[str],
    stop_event: asyncio.Event,
) -> None:
    reconnect_delay = 1.0
    while not stop_event.is_set():
        try:
            async with OkxWsConnection(settings, name) as connection:
                await connection.subscribe(args)
                reconnect_delay = 1.0
                last_message_at = asyncio.get_running_loop().time()
                while not stop_event.is_set():
                    now = asyncio.get_running_loop().time()
                    if now - last_message_at >= settings.gate_ws_stale_timeout_s:
                        raise TimeoutError(f"{name} OKX websocket stale")
                    try:
                        message = await asyncio.wait_for(
                            connection.recv(),
                            timeout=settings.gate_ws_ping_interval_s,
                        )
                    except TimeoutError:
                        await connection.ping()
                        continue
                    if message == "pong":
                        last_message_at = asyncio.get_running_loop().time()
                        continue
                    last_message_at = asyncio.get_running_loop().time()
                    await output_queue.put(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s OKX websocket failed; reconnecting in %.1f seconds", name, reconnect_delay)
            await asyncio.sleep(reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, 30.0)
