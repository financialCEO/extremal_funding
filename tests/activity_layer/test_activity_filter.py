from __future__ import annotations

import unittest

from activity_layer.activity_filter import (
    is_listing_recording_ready,
    parse_iso_date_to_ms,
    should_reject_activity,
)
from activity_layer.classifier import classify_activity
from activity_layer.config import ActivitySettings
from activity_layer.models import RawActivity


NOW_MS = 1_752_000_000_000  # fixed anchor
THREE_DAYS_MS = 3 * 86_400_000


class ActivityFilterTests(unittest.TestCase):
    def test_rejects_old_published_activity(self) -> None:
        raw = RawActivity(
            exchange="bybit",
            title="Old campaign",
            url="https://bybit.com/old",
            published_at_ms=NOW_MS - THREE_DAYS_MS - 1,
            start_time_ms=None,
            end_time_ms=None,
            dedup_key="old",
        )
        classified = classify_activity(raw)
        reject = should_reject_activity(
            raw,
            classified,
            settings=ActivitySettings(),
            now_ms_value=NOW_MS,
        )
        self.assertIsNotNone(reject)
        self.assertEqual(reject.code, "too_old_published")

    def test_accepts_recent_published_activity(self) -> None:
        raw = RawActivity(
            exchange="bybit",
            title="Recent campaign",
            url="https://bybit.com/recent",
            published_at_ms=NOW_MS - 86_400_000,
            start_time_ms=None,
            end_time_ms=None,
            dedup_key="recent",
        )
        classified = classify_activity(raw)
        reject = should_reject_activity(
            raw,
            classified,
            settings=ActivitySettings(),
            now_ms_value=NOW_MS,
        )
        self.assertIsNone(reject)

    def test_rejects_old_listing_start_time(self) -> None:
        raw = RawActivity(
            exchange="bybit",
            title="Listing OLDUSDT",
            url="https://bybit.com/listing",
            published_at_ms=NOW_MS - 86_400_000,
            start_time_ms=NOW_MS - THREE_DAYS_MS - 1,
            end_time_ms=None,
            description="Will list OLDUSDT spot trading",
            dedup_key="listing-old",
        )
        classified = classify_activity(raw)
        reject = should_reject_activity(
            raw,
            classified,
            settings=ActivitySettings(),
            now_ms_value=NOW_MS,
        )
        self.assertIsNotNone(reject)
        self.assertEqual(reject.code, "listing_too_old")

    def test_rejects_missing_event_time(self) -> None:
        raw = RawActivity(
            exchange="okx",
            title="OKX article",
            url="https://www.okx.com/help/article",
            published_at_ms=None,
            start_time_ms=None,
            end_time_ms=None,
            dedup_key="okx-no-date",
        )
        classified = classify_activity(raw)
        reject = should_reject_activity(
            raw,
            classified,
            settings=ActivitySettings(),
            now_ms_value=NOW_MS,
        )
        self.assertIsNotNone(reject)
        self.assertEqual(reject.code, "missing_event_time")

    def test_listing_recording_waits_for_future_start(self) -> None:
        self.assertFalse(
            is_listing_recording_ready(
                activity_type="listing",
                start_time_ms=NOW_MS + 86_400_000,
                now_ms_value=NOW_MS,
            )
        )
        self.assertTrue(
            is_listing_recording_ready(
                activity_type="listing",
                start_time_ms=NOW_MS - 1,
                now_ms_value=NOW_MS,
            )
        )

    def test_parse_iso_date_to_ms(self) -> None:
        parsed = parse_iso_date_to_ms("2026-06-28")
        self.assertIsNotNone(parsed)
        self.assertGreater(parsed, 0)


if __name__ == "__main__":
    unittest.main()
