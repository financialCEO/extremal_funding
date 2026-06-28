from __future__ import annotations

import logging
from typing import Any

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.models import RawActivity
from app.rate_limiter import TokenBucket
from app.utils import parse_int


logger = logging.getLogger(__name__)

_LIST_KEYS = ("data", "result", "announcements")


class MexcAnnouncementClient:
    def __init__(self, settings: ActivitySettings) -> None:
        self.settings = settings
        self._limiter = TokenBucket(settings.mexc_safe_rps, settings.mexc_safe_rps)

    async def fetch_latest(self) -> list[RawActivity]:
        await self._limiter.acquire()
        async with httpx.AsyncClient(
            base_url=self.settings.mexc_rest_base_url,
            timeout=self.settings.http_timeout_s,
        ) as client:
            response = await client.get("/api/v3/announcements")
            response.raise_for_status()
            payload = response.json()

        if isinstance(payload, dict):
            code = payload.get("code")
            if code is not None and str(code) not in {"0", "200"}:
                logger.warning(
                    "MEXC announcements API error code=%s msg=%s",
                    code,
                    payload.get("msg"),
                )
                return []

        items = _iter_items(payload)
        activities: list[RawActivity] = []
        for item in items:
            parsed = _parse_item(item)
            if parsed is not None:
                activities.append(parsed)

        if not activities and _payload_has_content(payload):
            logger.warning(
                "MEXC announcements: parsed 0 items from non-empty payload keys=%s",
                sorted(payload.keys()) if isinstance(payload, dict) else type(payload).__name__,
            )

        logger.info("MEXC announcements fetched: %s", len(activities))
        return activities


def _iter_items(payload: Any) -> list[dict[str, Any]]:
    """Flatten MEXC announcements payload into individual announcement dicts."""
    groups = _extract_list_groups(payload)
    items: list[dict[str, Any]] = []
    for group in groups:
        items.extend(_flatten_group_item(group))
    return items


def _extract_list_groups(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in _LIST_KEYS:
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _flatten_group_item(item: dict[str, Any]) -> list[dict[str, Any]]:
    details = item.get("details")
    if isinstance(details, list):
        return [detail for detail in details if isinstance(detail, dict)]
    if _looks_like_announcement(item):
        return [item]
    return []


def _looks_like_announcement(item: dict[str, Any]) -> bool:
    return bool(str(item.get("title") or item.get("subject") or "").strip())


def _payload_has_content(payload: Any) -> bool:
    if isinstance(payload, list):
        return bool(payload)
    if isinstance(payload, dict):
        for key in _LIST_KEYS:
            value = payload.get(key)
            if isinstance(value, list) and value:
                return True
    return False


def _parse_item(item: dict[str, Any]) -> RawActivity | None:
    title = str(item.get("title") or item.get("subject") or "").strip()
    url = str(item.get("url") or item.get("link") or "").strip()
    if not title:
        return None
    if not url:
        url = f"mexc://announcement/{title}"
    published_at = parse_int(item.get("postTime")) or parse_int(item.get("publishTime"))
    language = str(item.get("language") or "")
    dedup_key = f"{url}|{published_at or title}|{language}"
    return RawActivity(
        exchange="mexc",
        title=title,
        url=url,
        published_at_ms=published_at,
        start_time_ms=None,
        end_time_ms=None,
        description=str(item.get("content") or item.get("summary") or ""),
        dedup_key=dedup_key,
    )
