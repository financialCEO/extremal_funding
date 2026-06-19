from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings
from app.rate_limiter import TokenBucket
from app.utils import parse_int


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class GateContractMetadata:
    symbol: str
    next_funding_ts: int | None
    funding_interval_s: int | None
    raw: dict[str, Any]


class GateContractClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        timeout = settings.gate_contract_metadata_timeout_s
        self._client = httpx.AsyncClient(
            base_url=settings.gate_rest_base_url,
            timeout=httpx.Timeout(timeout, connect=min(2.0, timeout), read=timeout, write=2.0, pool=2.0),
        )
        self._limiter = TokenBucket(
            settings.gate_contract_metadata_safe_rps,
            settings.gate_contract_metadata_safe_rps,
        )

    async def __aenter__(self) -> "GateContractClient":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def get_contract_metadata(self, symbol: str) -> GateContractMetadata | None:
        await self._limiter.acquire()
        response = await self._client.get(f"/futures/usdt/contracts/{symbol}")
        response.raise_for_status()
        payload = response.json()
        next_apply_s = parse_int(payload.get("funding_next_apply"))
        interval_s = parse_int(payload.get("funding_interval"))
        return GateContractMetadata(
            symbol=symbol,
            next_funding_ts=next_apply_s * 1000 if next_apply_s is not None else None,
            funding_interval_s=interval_s,
            raw=payload,
        )
