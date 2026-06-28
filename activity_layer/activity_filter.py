from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from activity_layer.config import ActivitySettings
from activity_layer.models import ClassifiedActivity, RawActivity
from app.utils import now_ms


MS_PER_DAY = 86_400_000


@dataclass(frozen=True, slots=True)
class ActivityRejectReason:
    code: str
    detail: str


def should_reject_activity(
    raw: RawActivity,
    classified: ClassifiedActivity,
    *,
    settings: ActivitySettings,
    now_ms_value: int | None = None,
) -> ActivityRejectReason | None:
    current_ms = now_ms_value if now_ms_value is not None else now_ms()
    max_age_ms = int(settings.announcement_max_age_days * MS_PER_DAY)
    listing_past_ms = int(settings.listing_max_past_days * MS_PER_DAY)

    if raw.published_at_ms is not None and raw.published_at_ms < current_ms - max_age_ms:
        return ActivityRejectReason(
            code="too_old_published",
            detail=f"published_at older than {settings.announcement_max_age_days} days",
        )

    if classified.activity_type == "listing" and raw.start_time_ms is not None:
        if raw.start_time_ms < current_ms - listing_past_ms:
            return ActivityRejectReason(
                code="listing_too_old",
                detail=f"listing start_time older than {settings.listing_max_past_days} days",
            )

    if raw.published_at_ms is None and raw.start_time_ms is None:
        return ActivityRejectReason(
            code="missing_event_time",
            detail="no published_at or start_time to evaluate freshness",
        )

    return None


def is_listing_recording_ready(
    *,
    activity_type: str,
    start_time_ms: int | None,
    now_ms_value: int | None = None,
) -> bool:
    if activity_type != "listing":
        return True
    if start_time_ms is None:
        return True
    current_ms = now_ms_value if now_ms_value is not None else now_ms()
    return start_time_ms <= current_ms


def parse_iso_date_to_ms(value: str) -> int | None:
    text = value.strip()
    if len(text) >= 10:
        try:
            parsed = datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=UTC)
            return int(parsed.timestamp() * 1000)
        except ValueError:
            pass
    if len(text) >= 19:
        try:
            parsed = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
            return int(parsed.timestamp() * 1000)
        except ValueError:
            pass
    return None
