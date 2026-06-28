from __future__ import annotations

import unittest

from activity_layer.classifier import classify_activity, extract_symbols
from activity_layer.models import RawActivity


def _raw(title: str, description: str = "") -> RawActivity:
    return RawActivity(
        exchange="bybit",
        title=title,
        url="https://example.com/a",
        published_at_ms=1_700_000_000_000,
        start_time_ms=None,
        end_time_ms=None,
        description=description,
        dedup_key=f"test|{title}",
    )


class ExtractSymbolsTests(unittest.TestCase):
    def test_listing_parens_bybit_title(self) -> None:
        self.assertEqual(
            extract_symbols("Bybit to List CAP (CAP) on Spot"),
            ["CAP"],
        )

    def test_usdt_pairs_normalized_to_base(self) -> None:
        self.assertEqual(
            extract_symbols("Lists ABCUSDT and DEFUSDT Perpetual Contracts"),
            ["ABC", "DEF"],
        )

    def test_new_listing_with_parens(self) -> None:
        self.assertEqual(
            extract_symbols("New Listing: XYZ (XYZ) Perpetual"),
            ["XYZ"],
        )

    def test_stop_words_filtered(self) -> None:
        self.assertEqual(extract_symbols("New Listing: SPOT (SPOT) on Spot"), [])

    def test_launchpool_without_ticker(self) -> None:
        self.assertEqual(extract_symbols("Bybit Launchpool: Share 1,000,000 USDT"), [])


class ClassifyActivityTests(unittest.TestCase):
    def test_listing_cap_not_needs_review(self) -> None:
        classified = classify_activity(_raw("Bybit to List CAP (CAP) on Spot"))
        self.assertEqual(classified.activity_type, "listing")
        self.assertEqual(classified.detected_symbols, ["CAP"])
        self.assertFalse(classified.needs_review)

    def test_launchpool_without_symbol_needs_review(self) -> None:
        classified = classify_activity(_raw("Bybit Launchpool: Share 1,000,000 USDT"))
        self.assertEqual(classified.activity_type, "launchpool")
        self.assertEqual(classified.detected_symbols, [])
        self.assertTrue(classified.needs_review)

    def test_unclassified_needs_review(self) -> None:
        classified = classify_activity(_raw("Important platform maintenance notice"))
        self.assertEqual(classified.activity_type, "unclassified")
        self.assertTrue(classified.needs_review)

    def test_trade_to_earn_with_symbol(self) -> None:
        classified = classify_activity(_raw("Trading Competition: PEPEUSDT Rewards"))
        self.assertEqual(classified.activity_type, "trade_to_earn")
        self.assertEqual(classified.detected_symbols, ["PEPE"])
        self.assertFalse(classified.needs_review)


if __name__ == "__main__":
    unittest.main()
