from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from activity_layer.config import ActivitySettings
from activity_layer.exchange_announcements.okx_announcements import (
    OkxAnnouncementClient,
    _parse_help_html,
    normalize_okx_help_url,
)


LOCALE_HTML = """
<html><body>
  <time datetime="2026-06-28">Jun 28</time>
  <a href="/en-eu/help/okx-will-launch-gram-usd-and-gram-eur-for-spot-trading">
    OKX will launch GRAM-USD and GRAM-EUR for spot trading
  </a>
  <span>2026-06-27</span>
  <a href="/en-eu/help/okx-to-list-virtuals-protocol-virtual-for-spot-trading">
    OKX to list Virtuals Protocol (VIRTUAL) for spot trading
  </a>
  <a href="/en-eu/help/section/announcements-latest-announcements">Announcements</a>
</body></html>
"""

LEGACY_HTML = """
<a href="/help/okx-will-list-btc-usdt-for-spot-trading">
  OKX will list BTC-USDT for spot trading
</a>
"""

ABSOLUTE_HTML = """
<a href="https://www.okx.com/en-eu/help/okx-will-launch-nes-usd-and-nes-eur-for-spot-trading">
  OKX will launch NES-USD and NES-EUR for spot trading
</a>
"""

WRAPPER_CHANGED_HTML = """
<div class="article-list">
  <a class="link" href="/en-eu/help/p2p-vouchers-campaign-exclusive-for-kes-and-ghs">
    <span>P2P vouchers campaign exclusive for KES and GHS</span>
  </a>
</div>
"""

EMPTY_HTML = "<html><body></body></html>"


class OkxHelpUrlTests(unittest.TestCase):
    def test_locale_path_normalizes_to_absolute_url(self) -> None:
        url = normalize_okx_help_url("/en-eu/help/okx-will-launch-gram-usd-for-spot-trading")
        self.assertEqual(url, "https://www.okx.com/en-eu/help/okx-will-launch-gram-usd-for-spot-trading")

    def test_legacy_help_path(self) -> None:
        url = normalize_okx_help_url("/help/okx-will-list-btc-usdt-for-spot-trading")
        self.assertEqual(url, "https://www.okx.com/help/okx-will-list-btc-usdt-for-spot-trading")

    def test_absolute_okx_url(self) -> None:
        href = "https://www.okx.com/en-eu/help/okx-will-launch-nes-usd-and-nes-eur-for-spot-trading"
        self.assertEqual(normalize_okx_help_url(href), href)

    def test_section_links_are_rejected(self) -> None:
        self.assertIsNone(normalize_okx_help_url("/en-eu/help/section/announcements-latest-announcements"))
        self.assertIsNone(normalize_okx_help_url("/help/category/listings"))


class OkxParseHelpHtmlTests(unittest.TestCase):
    def test_parses_locale_help_links(self) -> None:
        items = _parse_help_html(LOCALE_HTML, "https://www.okx.com/help/section/announcements")
        self.assertEqual(len(items), 2)
        self.assertIn("/en-eu/help/", items[0].url)
        self.assertEqual(items[0].exchange, "okx")
        self.assertEqual(items[0].dedup_key, items[0].url)
        self.assertIsNotNone(items[0].published_at_ms)
        self.assertIsNotNone(items[1].published_at_ms)

    def test_parses_legacy_help_links(self) -> None:
        items = _parse_help_html(LEGACY_HTML, "source")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "OKX will list BTC-USDT for spot trading")

    def test_parses_absolute_urls(self) -> None:
        items = _parse_help_html(ABSOLUTE_HTML, "source")
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].url.startswith("https://www.okx.com/"))

    def test_parses_changed_html_wrapper(self) -> None:
        items = _parse_help_html(WRAPPER_CHANGED_HTML, "source")
        self.assertEqual(len(items), 1)
        self.assertIn("p2p-vouchers-campaign", items[0].url)

    def test_empty_html_returns_empty_list(self) -> None:
        self.assertEqual(_parse_help_html(EMPTY_HTML, "source"), [])


class OkxFetchLatestTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_uses_follow_redirects(self) -> None:
        client = OkxAnnouncementClient(ActivitySettings())
        response = MagicMock()
        response.raise_for_status = MagicMock()
        response.text = LOCALE_HTML
        response.url = "https://www.okx.com/en-eu/help/section/announcements-latest-announcements"

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "activity_layer.exchange_announcements.okx_announcements.OKX_HELP_PAGES",
            ("https://www.okx.com/help/section/announcements-latest-announcements",),
        ):
            with patch(
                "activity_layer.exchange_announcements.okx_announcements.httpx.AsyncClient",
                return_value=mock_client,
            ) as client_cls:
                activities = await client.fetch_latest()

        client_cls.assert_called_once()
        self.assertTrue(client_cls.call_args.kwargs.get("follow_redirects"))
        self.assertEqual(len(activities), 2)

    async def test_fetch_warns_when_html_nonempty_but_unparsed(self) -> None:
        client = OkxAnnouncementClient(ActivitySettings())
        response = MagicMock()
        response.raise_for_status = MagicMock()
        response.text = "<html>" + ("x" * 600) + "</html>"
        response.url = "https://www.okx.com/en-eu/help/section/announcements"

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "activity_layer.exchange_announcements.okx_announcements.OKX_HELP_PAGES",
            ("https://www.okx.com/help/section/announcements-latest-announcements",),
        ):
            with patch(
                "activity_layer.exchange_announcements.okx_announcements.httpx.AsyncClient",
                return_value=mock_client,
            ):
                with self.assertLogs(
                    "activity_layer.exchange_announcements.okx_announcements",
                    level="WARNING",
                ) as logs:
                    activities = await client.fetch_latest()

        self.assertEqual(activities, [])
        self.assertTrue(any("0 articles parsed" in msg for msg in logs.output))


if __name__ == "__main__":
    unittest.main()
