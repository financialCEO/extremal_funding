from __future__ import annotations

import asyncio
import logging


logger = logging.getLogger(__name__)


class ReconnectBackoff:
    """Exponential backoff for WebSocket reconnect loops."""

    def __init__(
        self,
        *,
        initial_s: float = 3.0,
        max_s: float = 30.0,
        multiplier: float = 2.0,
    ) -> None:
        self.initial_s = initial_s
        self.max_s = max_s
        self.multiplier = multiplier
        self._current_s = initial_s

    def reset(self) -> None:
        self._current_s = self.initial_s

    async def wait(self, stop_event: asyncio.Event | None = None) -> None:
        delay = self._current_s
        self._current_s = min(self.max_s, self._current_s * self.multiplier)
        logger.info("WS reconnect backoff: sleeping %.1fs", delay)
        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except TimeoutError:
                return
        else:
            await asyncio.sleep(delay)
