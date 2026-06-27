from __future__ import annotations

import re

from activity_layer.models import ClassifiedActivity, RawActivity


_LISTING_PATTERNS = (
    r"\blist(?:ing|s)?\b",
    r"\bwill list\b",
    r"\bto list\b",
    r"\blisting\b",
    r"\bperpetual futures\b",
    r"\bspot trading\b",
)
_TRADE_TO_EARN_PATTERNS = (
    r"\btrade[\s-]?to[\s-]?earn\b",
    r"\btrade and share\b",
    r"\btrading competition\b",
    r"\bvolume competition\b",
)
_HOLDING_PATTERNS = (
    r"\bhold(?:ing)?\b",
    r"\bsnapshot\b",
    r"\bbalance\b",
)
_EARN_PATTERNS = (
    r"\blaunchpool\b",
    r"\bjumpstart\b",
    r"\bearn\b",
    r"\bstaking\b",
    r"\bairdrop\b",
)


def classify_activity(raw: RawActivity) -> ClassifiedActivity:
    text = f"{raw.title}\n{raw.description}".lower()
    detected_symbols = extract_symbols(text.upper())
    activity_type = "unclassified"
    rules_type = "unknown"

    if any(re.search(pattern, text) for pattern in _EARN_PATTERNS):
        if "launchpool" in text or "jumpstart" in text:
            activity_type = "launchpool"
        elif "airdrop" in text:
            activity_type = "airdrop"
        else:
            activity_type = "earn_staking"
        rules_type = "stake_lock"
    elif any(re.search(pattern, text) for pattern in _TRADE_TO_EARN_PATTERNS):
        activity_type = "trade_to_earn"
        rules_type = "trade_volume"
    elif any(re.search(pattern, text) for pattern in _HOLDING_PATTERNS):
        activity_type = "holding_campaign"
        rules_type = "hold_balance" if "snapshot" in text or "balance" in text else "snapshot"
    elif any(re.search(pattern, text) for pattern in _LISTING_PATTERNS):
        activity_type = "listing"
        rules_type = "unknown"

    needs_review = activity_type == "unclassified" or rules_type == "unknown"
    return ClassifiedActivity(
        activity_type=activity_type,
        rules_type=rules_type,
        needs_review=needs_review,
        detected_symbols=detected_symbols,
    )


def extract_symbols(text: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()

    patterns = (
        r"\b([A-Z0-9]{2,15})USDT\b",
        r"\b([A-Z0-9]{2,15})-USDT-SWAP\b",
        r"\b([A-Z0-9]{2,15})_USDT\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            token = match.group(0)
            base = match.group(1)
            if base in {"USDT", "USD", "THE", "AND", "FOR"}:
                continue
            for candidate in (token, base):
                if candidate not in seen:
                    seen.add(candidate)
                    symbols.append(candidate)

    return symbols[:20]
