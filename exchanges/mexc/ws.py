from __future__ import annotations

import logging
from collections.abc import Iterable

import orjson
from websockets.asyncio.client import ClientConnection, connect

from exchanges.mexc.orderbook import spot_book_ticker_channel


logger = logging.getLogger(__name__)


class MexcFuturesWsConnection:
    """MEXC contract/futures WebSocket (wss://contract.mexc.com/edge)."""

    def __init__(self, ws_url: str, name: str) -> None:
        self.ws_url = ws_url
        self.name = name
        self.websocket: ClientConnection | None = None

    async def __aenter__(self) -> "MexcFuturesWsConnection":
        self.websocket = await connect(
            self.ws_url,
            open_timeout=5,
            ping_interval=None,
            max_queue=None,
        )
        logger.info("%s MEXC futures websocket connected", self.name)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.websocket is not None:
            await self.websocket.close()
            logger.info("%s MEXC futures websocket closed", self.name)
            self.websocket = None

    async def subscribe_depth(self, symbols: Iterable[str]) -> None:
        for symbol in symbols:
            await self._send({"method": "sub.depth", "param": {"symbol": symbol}})
        symbol_list = list(symbols)
        if symbol_list:
            logger.info("%s subscribed to %s MEXC futures depth streams", self.name, len(symbol_list))

    async def ping(self) -> None:
        await self._send({"method": "ping"})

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


class MexcSpotWsConnection:
    """MEXC spot WebSocket (wss://wbs-api.mexc.com/ws), protobuf bookTicker channels."""

    def __init__(self, ws_url: str, name: str) -> None:
        self.ws_url = ws_url
        self.name = name
        self.websocket: ClientConnection | None = None

    async def __aenter__(self) -> "MexcSpotWsConnection":
        self.websocket = await connect(
            self.ws_url,
            open_timeout=5,
            ping_interval=None,
            max_queue=None,
        )
        logger.info("%s MEXC spot websocket connected", self.name)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.websocket is not None:
            await self.websocket.close()
            logger.info("%s MEXC spot websocket closed", self.name)
            self.websocket = None

    async def subscribe_book_tickers(self, symbols: Iterable[str]) -> None:
        params = [spot_book_ticker_channel(symbol) for symbol in symbols]
        if not params:
            return
        await self._send({"method": "SUBSCRIPTION", "params": params})
        logger.info("%s subscribed to %s MEXC spot bookTicker streams", self.name, len(params))

    async def send_ping(self) -> None:
        await self._send({"method": "PING"})

    async def send_pong(self) -> None:
        await self._send({"method": "PONG"})

    async def recv(self) -> bytes | str:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        return await self.websocket.recv()

    async def _send(self, payload: dict[str, object]) -> None:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        await self.websocket.send(orjson.dumps(payload).decode("utf-8"))
