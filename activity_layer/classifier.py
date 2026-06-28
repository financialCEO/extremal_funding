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

_SYMBOL_STOP_WORDS = frozenset(
    {
        "USDT",
        "USD",
        "USDC",
        "THE",
        "AND",
        "FOR",
        "ON",
        "SPOT",
        "PERP",
        "SWAP",
        "LIST",
        "LISTS",
        "LISTING",
        "BYBIT",
        "OKX",
        "MEXC",
        "GATE",
        "WILL",
        "NEW",
        "TRADING",
        "FUTURES",
        "CONTRACT",
        "CONTRACTS",
        "SHARE",
        "WIN",
        "EARN",
    }
)

_USDT_PATTERNS = (
    r"\b([A-Z0-9]{2,15})USDT\b",
    r"\b([A-Z0-9]{2,15})-USDT-SWAP\b",
    r"\b([A-Z0-9]{2,15})_USDT\b",
)
_LISTING_PAREN_PATTERN = re.compile(
    r"\b(?:WILL\s+LIST|TO\s+LIST|LIST(?:ING|S)?)\b.{0,120}?\(([A-Z0-9]{2,15})\)"
)
_NEW_LISTING_PATTERN = re.compile(
    r"\bNEW\s+LISTING\s*:?\s*(?:([A-Z0-9]{2,15})|\(([A-Z0-9]{2,15})\))"
)


def classify_activity(raw: RawActivity) -> ClassifiedActivity:
    text = f"{raw.title}\n{raw.description}".lower()
    detected_symbols = extract_symbols(f"{raw.title}\n{raw.description}".upper())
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

    needs_review = activity_type == "unclassified" or not detected_symbols
    return ClassifiedActivity(
        activity_type=activity_type,
        rules_type=rules_type,
        needs_review=needs_review,
        detected_symbols=detected_symbols,
    )


def extract_symbols(text: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    upper = text.upper()

    for pattern in _USDT_PATTERNS:
        for match in re.finditer(pattern, upper):
            _append_base(symbols, seen, match.group(1))

    for match in _LISTING_PAREN_PATTERN.finditer(upper):
        _append_base(symbols, seen, match.group(1))

    for match in _NEW_LISTING_PATTERN.finditer(upper):
        direct = match.group(1)
        paren = match.group(2)
        if direct:
            _append_base(symbols, seen, direct)
        if paren:
            _append_base(symbols, seen, paren)

    return symbols[:20]


def _append_base(symbols: list[str], seen: set[str], raw_base: str) -> None:
    base = raw_base.upper().strip()
    if len(base) < 2 or len(base) > 15:
        return
    if base in _SYMBOL_STOP_WORDS:
        return
    if base in seen:
        return
    seen.add(base)
    symbols.append(base)
