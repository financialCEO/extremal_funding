from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass(slots=True)
class TokenBucket:
    rate_per_second: float
    burst: float
    _tokens: float = field(init=False)
    _updated_at: float = field(init=False, default=0.0)
    _lock: asyncio.Lock = field(init=False)

    def __post_init__(self) -> None:
        self._tokens = self.burst
        self._updated_at = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            loop = asyncio.get_running_loop()
            if self._updated_at == 0:
                self._updated_at = loop.time()

            while True:
                now = loop.time()
                elapsed = now - self._updated_at
                self._updated_at = now
                self._tokens = min(self.burst, self._tokens + elapsed * self.rate_per_second)
                if self._tokens >= 1:
                    self._tokens -= 1
                    return

                missing = 1 - self._tokens
                await asyncio.sleep(missing / self.rate_per_second)


class RateLimiterRegistry:
    def __init__(self) -> None:
        self._buckets: dict[tuple[str, str], TokenBucket] = {}

    def add(self, exchange: str, name: str, rate_per_second: float, burst: float | None = None) -> None:
        self._buckets[(exchange.lower(), name)] = TokenBucket(
            rate_per_second=rate_per_second,
            burst=burst if burst is not None else rate_per_second,
        )

    async def acquire(self, exchange: str, name: str) -> None:
        bucket = self._buckets.get((exchange.lower(), name))
        if bucket is None:
            return
        await bucket.acquire()
