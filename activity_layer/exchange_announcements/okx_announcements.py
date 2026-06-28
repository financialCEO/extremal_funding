from __future__ import annotations

import logging
import re
from html import unescape
from urllib.parse import urljoin, urlparse

import httpx

from activity_layer.activity_filter import parse_iso_date_to_ms
from activity_layer.config import ActivitySettings
from activity_layer.models import RawActivity


logger = logging.getLogger(__name__)

OKX_BASE_URL = "https://www.okx.com"
OKX_HELP_PAGES = (
    f"{OKX_BASE_URL}/help/section/announcements-latest-announcements",
    f"{OKX_BASE_URL}/help/section/announcements-new-listings",
    f"{OKX_BASE_URL}/help/category/announcements",
)

_DATE_PATTERN = re.compile(r'datetime="(?P<iso>\d{4}-\d{2}-\d{2}[^"]*)"', re.IGNORECASE)
_ISO_IN_TEXT = re.compile(r"(?P<iso>\d{4}-\d{2}-\d{2})")

_MIN_HTML_LEN_FOR_PARSE_WARNING = 500
_MAX_ARTICLES_PER_PAGE = 30

# Article slugs only — not /help/section/... or /help/category/...
_HELP_LINK_PATTERN = re.compile(
    r'href="(?P<href>(?:https://(?:www\.)?okx\.com)?'
    r"(?:/[a-z]{2}(?:-[a-z]{2})?)?/help/(?!section/|category/)[a-z0-9\-]+)"
    r'"[^>]*>(?P<title>.*?)</a>',
    flags=re.IGNORECASE | re.DOTALL,
)

_ARTICLE_PATH_PATTERN = re.compile(
    r"^(?:/[a-z]{2}(?:-[a-z]{2})?)?/help/(?!section/|category/)[a-z0-9\-]+$",
    flags=re.IGNORECASE,
)


class OkxAnnouncementClient:
    def __init__(self, settings: ActivitySettings) -> None:
        self.settings = settings

    async def fetch_latest(self) -> list[RawActivity]:
        activities: list[RawActivity] = []
        seen_urls: set[str] = set()
        headers = {"User-Agent": "extremal-funding-activity-layer/1.0"}
        async with httpx.AsyncClient(
            timeout=self.settings.http_timeout_s,
            headers=headers,
            follow_redirects=True,
        ) as client:
            for page_url in OKX_HELP_PAGES:
                try:
                    response = await client.get(page_url)
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 404:
                        logger.warning("OKX help page not found (404): %s", page_url)
                        continue
                    logger.exception("OKX help page fetch failed: %s", page_url)
                    continue
                except Exception:
                    logger.exception("OKX help page fetch failed: %s", page_url)
                    continue
                html = response.text
                page_items = _parse_help_html(html, page_url)
                if not page_items and len(html.strip()) >= _MIN_HTML_LEN_FOR_PARSE_WARNING:
                    logger.warning(
                        "OKX help page returned HTML but 0 articles parsed: %s html_len=%s final_url=%s",
                        page_url,
                        len(html),
                        response.url,
                    )
                for item in page_items:
                    if item.url in seen_urls:
                        continue
                    seen_urls.add(item.url)
                    activities.append(item)
        logger.info("OKX help announcements fetched: %s", len(activities))
        return activities


def _parse_help_html(html: str, source_page: str) -> list[RawActivity]:
    activities: list[RawActivity] = []
    seen_urls: set[str] = set()
    for match in _HELP_LINK_PATTERN.finditer(html):
        href = match.group("href")
        title = _clean_html(match.group("title"))
        if not title or len(title) < 8:
            continue
        url = normalize_okx_help_url(href)
        if url is None or url in seen_urls:
            continue
        seen_urls.add(url)
        published_at_ms = _published_at_from_context(html, match.start())
        activities.append(
            RawActivity(
                exchange="okx",
                title=title,
                url=url,
                published_at_ms=published_at_ms,
                start_time_ms=None,
                end_time_ms=None,
                description=f"source_page={source_page}",
                dedup_key=url,
            )
        )
        if len(activities) >= _MAX_ARTICLES_PER_PAGE:
            break
    return activities


def _published_at_from_context(html: str, anchor_start: int) -> int | None:
    window = html[max(0, anchor_start - 500):anchor_start]
    for pattern in (_DATE_PATTERN, _ISO_IN_TEXT):
        matches = list(pattern.finditer(window))
        if not matches:
            continue
        published_at_ms = parse_iso_date_to_ms(matches[-1].group("iso"))
        if published_at_ms is not None:
            return published_at_ms
    return None


def normalize_okx_help_url(href: str) -> str | None:
    raw = href.strip()
    if not raw:
        return None
    if raw.startswith("http"):
        parsed = urlparse(raw)
        if parsed.netloc and "okx.com" not in parsed.netloc.lower():
            return None
        path = parsed.path
    else:
        path = raw.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith("/"):
        path = f"/{path}"
    if not _ARTICLE_PATH_PATTERN.match(path):
        return None
    return urljoin(OKX_BASE_URL, path)


def _clean_html(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    return unescape(re.sub(r"\s+", " ", text)).strip()
