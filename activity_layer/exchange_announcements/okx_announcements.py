from __future__ import annotations

import logging
import re
from html import unescape
from urllib.parse import urljoin

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.models import RawActivity
from app.utils import now_ms


logger = logging.getLogger(__name__)

OKX_HELP_PAGES = (
    "https://www.okx.com/help/section/announcements-latest-announcements",
    "https://www.okx.com/help/section/announcements-new-listings",
    "https://www.okx.com/help/category/announcements",
    "https://www.okx.com/help/category/listings",
)


class OkxAnnouncementClient:
    def __init__(self, settings: ActivitySettings) -> None:
        self.settings = settings

    async def fetch_latest(self) -> list[RawActivity]:
        activities: list[RawActivity] = []
        seen_urls: set[str] = set()
        headers = {"User-Agent": "extremal-funding-activity-layer/1.0"}
        async with httpx.AsyncClient(timeout=self.settings.http_timeout_s, headers=headers) as client:
            for page_url in OKX_HELP_PAGES:
                try:
                    response = await client.get(page_url)
                    response.raise_for_status()
                except Exception:
                    logger.exception("OKX help page fetch failed: %s", page_url)
                    continue
                for item in _parse_help_html(response.text, page_url):
                    if item.url in seen_urls:
                        continue
                    seen_urls.add(item.url)
                    activities.append(item)
        logger.info("OKX help announcements fetched: %s", len(activities))
        return activities


def _parse_help_html(html: str, source_page: str) -> list[RawActivity]:
    activities: list[RawActivity] = []
    pattern = re.compile(
        r'href="(?P<href>/help/[a-z0-9\-]+)"[^>]*>(?P<title>.*?)</a>',
        flags=re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(html):
        href = match.group("href")
        title = _clean_html(match.group("title"))
        if not title or len(title) < 8:
            continue
        if "announcement" not in href and "listing" not in title.lower():
            continue
        url = urljoin("https://www.okx.com", href)
        dedup_key = url
        activities.append(
            RawActivity(
                exchange="okx",
                title=title,
                url=url,
                published_at_ms=now_ms(),
                start_time_ms=None,
                end_time_ms=None,
                description=f"source_page={source_page}",
                dedup_key=dedup_key,
            )
        )
    return activities[:30]


def _clean_html(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    return unescape(re.sub(r"\s+", " ", text)).strip()
