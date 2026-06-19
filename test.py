from decimal import Decimal, InvalidOperation

import httpx

BYBIT_BASE_URL = "https://api.bybit.com"
CATEGORY = "linear"  # USDT/USDC perpetual/futures


def to_decimal(value: str | None) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(value)
    except InvalidOperation:
        return Decimal("0")


def fetch_bybit_linear_tickers() -> list[dict]:
    url = f"{BYBIT_BASE_URL}/v5/market/tickers"
    params = {"category": CATEGORY}

    with httpx.Client(timeout=10.0) as client:
        response = client.get(url, params=params)
        response.raise_for_status()
        data = response.json()

    if data.get("retCode") != 0:
        raise RuntimeError(f"Bybit error: {data.get('retCode')} | {data.get('retMsg')}")

    return data["result"]["list"]


def main() -> None:
    tickers = fetch_bybit_linear_tickers()

    rows = []
    for item in tickers:
        symbol = item.get("symbol")
        funding_rate = to_decimal(item.get("fundingRate"))

        # fundingRate может быть пустым у некоторых futures, поэтому можно фильтровать нули/пустые
        if funding_rate == 0:
            continue

        rows.append(
            {
                "symbol": symbol,
                "funding_rate": funding_rate,
                "abs_funding_rate": abs(funding_rate),
                "next_funding_time": item.get("nextFundingTime"),
                "last_price": item.get("lastPrice"),
                "mark_price": item.get("markPrice"),
            }
        )

    top_5 = sorted(
        rows,
        key=lambda x: x["abs_funding_rate"],
        reverse=True,
    )[:5]

    print("TOP-5 Bybit by absolute funding rate")
    print("-" * 80)

    for i, row in enumerate(top_5, start=1):
        funding_pct = row["funding_rate"] * Decimal("100")
        abs_pct = row["abs_funding_rate"] * Decimal("100")

        print(
            f"{i}. {row['symbol']:12} "
            f"funding={funding_pct:.4f}% "
            f"abs={abs_pct:.4f}% "
            f"mark={row['mark_price']} "
            f"last={row['last_price']} "
            f"nextFundingTime={row['next_funding_time']}"
        )


if __name__ == "__main__":
    main()
