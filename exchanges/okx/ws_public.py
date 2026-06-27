from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

import orjson
from websockets.asyncio.client import ClientConnection, connect


logger = logging.getLogger(__name__)


class OkxPublicWsConnection:
    """OKX v5 public WebSocket connection."""

    def __init__(self, ws_url: str, name: str) -> None:
        self.ws_url = ws_url
        self.name = name
        self.websocket: ClientConnection | None = None

    async def __aenter__(self) -> "OkxPublicWsConnection":
        self.websocket = await connect(
            self.ws_url,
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
            self.websocket = None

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
