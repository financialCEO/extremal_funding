from __future__ import annotations

import unittest

from activity_layer.exchange_announcements.mexc_announcements import (
    _iter_items,
    _parse_item,
)


NESTED_PAYLOAD = {
    "code": 0,
    "data": [
        {
            "details": [
                {
                    "title": "OKX to list Virtuals Protocol (VIRTUAL) for spot trading",
                    "url": "https://www.mexc.com/help/okx-to-list-virtuals-protocol-virtual-for-spot-trading",
                    "language": "CN",
                    "postTime": 1761620404821,
                },
                {
                    "title": "Completion of X Layer Mainnet Upgrade",
                    "url": "https://www.mexc.com/help/completion-of-x-layer-mainnet-upgrade",
                    "language": "CN",
                    "postTime": 1761582756071,
                },
            ],
            "totalPage": "123",
        },
    ],
    "msg": "",
}

LIVE_SHAPE_PAYLOAD = {
    "code": 0,
    "data": [
        {
            "details": [
                {
                    "title": "First in Market: MEXC to List ANSEMUSDT Futures",
                    "url": "https://www.mexc.com/announcements/article/first-in-market-17827791536538",
                    "postTime": 1782632186000,
                    "language": "en-US",
                },
            ],
            "totalPage": "456",
        },
    ],
    "msg": "",
    "timestamp": 1782633000000,
}

FLAT_PAYLOAD = {
    "data": [
        {
            "title": "Flat listing announcement",
            "url": "https://www.mexc.com/announcements/article/flat-1",
            "postTime": 1700000000000,
            "language": "en",
        },
    ],
}


class MexcAnnouncementsIterTests(unittest.TestCase):
    def test_nested_data_details_flattens_all_announcements(self) -> None:
        items = _iter_items(NESTED_PAYLOAD)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], NESTED_PAYLOAD["data"][0]["details"][0]["title"])
        self.assertEqual(items[1]["url"], NESTED_PAYLOAD["data"][0]["details"][1]["url"])

    def test_live_api_shape_with_total_page(self) -> None:
        items = _iter_items(LIVE_SHAPE_PAYLOAD)
        self.assertEqual(len(items), 1)
        self.assertIn("announcements/article", items[0]["url"])

    def test_flat_data_backward_compatible(self) -> None:
        items = _iter_items(FLAT_PAYLOAD)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Flat listing announcement")

    def test_empty_payload_returns_empty_list(self) -> None:
        self.assertEqual(_iter_items({}), [])
        self.assertEqual(_iter_items({"code": 0, "data": []}), [])

    def test_group_without_details_and_without_title_is_skipped(self) -> None:
        payload = {"data": [{"totalPage": "1", "category": "news"}]}
        self.assertEqual(_iter_items(payload), [])


class MexcAnnouncementsParseTests(unittest.TestCase):
    def test_parse_nested_detail_creates_raw_activity(self) -> None:
        detail = NESTED_PAYLOAD["data"][0]["details"][0]
        activity = _parse_item(detail)
        self.assertIsNotNone(activity)
        assert activity is not None
        self.assertEqual(activity.exchange, "mexc")
        self.assertEqual(activity.title, detail["title"])
        self.assertEqual(activity.url, detail["url"])
        self.assertEqual(activity.published_at_ms, 1761620404821)
        self.assertEqual(
            activity.dedup_key,
            f"{detail['url']}|{detail['postTime']}|{detail['language']}",
        )

    def test_missing_title_returns_none(self) -> None:
        self.assertIsNone(_parse_item({"url": "https://example.com", "postTime": 1}))


if __name__ == "__main__":
    unittest.main()
