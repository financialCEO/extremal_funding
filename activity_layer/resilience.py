from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from activity_layer.config import ActivitySettings
from app.utils import now_ms
from exchanges.common.reconnect import ReconnectBackoff


logger = logging.getLogger(__name__)


def is_terminal_recorder_error(exc: BaseException) -> bool:
    """Programming or data-contract errors should not be retried indefinitely."""
    return isinstance(exc, (TypeError, ValueError, KeyError, AttributeError))


@dataclass
class _ExchangeHealthState:
    consecutive_failures: int = 0
    down: bool = False
    next_retry_at_ms: int = 0
    backoff_s: float = 0.0


@dataclass
class ExchangeHealthTracker:
    """Per-exchange availability for refresh/poll/recording."""

    settings: ActivitySettings
    _states: dict[str, _ExchangeHealthState] = field(default_factory=dict)

    def is_available(self, exchange: str) -> bool:
        state = self._states.setdefault(exchange, _ExchangeHealthState())
        if not state.down:
            return True
        return now_ms() >= state.next_retry_at_ms

    def record_success(self, exchange: str) -> bool:
        """Return True when exchange recovered from down state."""
        state = self._states.setdefault(exchange, _ExchangeHealthState())
        was_down = state.down
        state.consecutive_failures = 0
        state.down = False
        state.next_retry_at_ms = 0
        state.backoff_s = 0.0
        return was_down

    def record_failure(self, exchange: str) -> bool:
        """Return True only on first transition to down (for notifications)."""
        state = self._states.setdefault(exchange, _ExchangeHealthState())
        state.consecutive_failures += 1
        max_failures = self.settings.exchange_max_consecutive_failures

        if state.consecutive_failures < max_failures and not state.down:
            return False

        newly_down = not state.down
        state.down = True
        if state.backoff_s <= 0:
            state.backoff_s = self.settings.exchange_backoff_initial_s
        else:
            state.backoff_s = min(
                state.backoff_s * 2,
                self.settings.exchange_backoff_max_s,
            )
        state.next_retry_at_ms = now_ms() + int(state.backoff_s * 1000)
        logger.warning(
            "Exchange %s marked down failures=%s retry_after_ms=%s",
            exchange,
            state.consecutive_failures,
            state.backoff_s,
        )
        return newly_down


async def run_guarded_loop(
    name: str,
    stop_event: asyncio.Event,
    interval_s: float,
    body: Callable[[], Awaitable[None]],
    *,
    interruptible_sleep: Callable[[float], Awaitable[None]],
    error_backoff: ReconnectBackoff,
) -> None:
    """Run a daemon loop; transient iteration errors backoff instead of killing the task."""
    while not stop_event.is_set():
        try:
            await body()
            error_backoff.reset()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s loop iteration failed", name)
            await error_backoff.wait(stop_event)
        if stop_event.is_set():
            return
        await interruptible_sleep(interval_s)
