from __future__ import annotations

import logging
from typing import Any

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.models import RawActivity
from app.rate_limiter import TokenBucket
from app.utils import parse_int


logger = logging.getLogger(__name__)


class BybitAnnouncementClient:
    def __init__(self, settings: ActivitySettings) -> None:
        self.settings = settings
        self._limiter = TokenBucket(settings.bybit_safe_rps, settings.bybit_safe_rps)

    async def fetch_latest(self, *, limit: int = 20) -> list[RawActivity]:
        await self._limiter.acquire()
        async with httpx.AsyncClient(
            base_url=self.settings.bybit_rest_base_url,
            timeout=self.settings.http_timeout_s,
        ) as client:
            response = await client.get(
                "/v5/announcements/index",
                params={
                    "locale": self.settings.bybit_announcements_locale,
                    "limit": limit,
                },
            )
            response.raise_for_status()
            payload = response.json()
        if payload.get("retCode") != 0:
            logger.warning("Bybit announcements error: %s", payload.get("retMsg"))
            return []

        activities: list[RawActivity] = []
        for item in payload.get("result", {}).get("list", []):
            parsed = _parse_item(item)
            if parsed is not None:
                activities.append(parsed)
        logger.info("Bybit announcements fetched: %s", len(activities))
        return activities


def _parse_item(item: dict[str, Any]) -> RawActivity | None:
    title = str(item.get("title") or "").strip()
    url = str(item.get("url") or "").strip()
    if not title or not url:
        return None
    published_at = parse_int(item.get("publishTime")) or parse_int(item.get("dateTimestamp"))
    start_time = parse_int(item.get("startDateTimestamp"))
    end_time = parse_int(item.get("endDateTimestamp"))
    type_value = item.get("type")
    type_info = type_value if isinstance(type_value, dict) else {}
    raw_type_key = str(type_info.get("key") or "")
    tags = item.get("tags") or []
    dedup_key = f"{url}|{published_at or title}"
    return RawActivity(
        exchange="bybit",
        title=title,
        url=url,
        published_at_ms=published_at,
        start_time_ms=start_time,
        end_time_ms=end_time,
        description=str(item.get("description") or ""),
        raw_type_key=raw_type_key,
        raw_tags_json=str(tags),
        dedup_key=dedup_key,
    )
