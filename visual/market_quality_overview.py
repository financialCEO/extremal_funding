from __future__ import annotations

import argparse
import json
import logging
import math
import sqlite3
import statistics
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pandas as pd
from plotly.offline import get_plotlyjs

from app.config import settings
from app.utils import setup_logging
from visual.common import estimate_market_impact_bps, finite_or_none, parse_levels


logger = logging.getLogger(__name__)

POSITION_SIZES_USD = (200, 500, 700, 1000, 1500, 2000, 3000)
QUANTILES = (0.50, 0.75, 0.90)
EXCHANGE_ORDER = ("bybit", "okx", "gate")
EXCHANGE_LABELS = {
    "all": "All exchanges",
    "bybit": "Bybit",
    "okx": "OKX",
    "gate": "Gate",
}


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def second_bucket(seconds_to_funding: Any) -> int | None:
    value = finite_or_none(seconds_to_funding)
    if value is None:
        return None
    return math.floor(value + 0.5)


def load_recorded_summary(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    rows = conn.execute(
        """
        SELECT exchange,
               COUNT(*) AS event_count,
               COUNT(DISTINCT symbol) AS symbol_count
        FROM funding_events
        WHERE status = 'RECORDED'
        GROUP BY exchange
        """
    ).fetchall()
    for row in rows:
        exchange = str(row["exchange"]).lower()
        summary[exchange] = {
            "event_count": int(row["event_count"]),
            "symbol_count": int(row["symbol_count"]),
        }
    summary["all"] = {
        "event_count": sum(item["event_count"] for item in summary.values()),
        "symbol_count": sum(item["symbol_count"] for item in summary.values()),
    }
    return summary


def load_impact_event_buckets(conn: sqlite3.Connection) -> pd.DataFrame:
    metric_columns = [
        f"{side}_{size}"
        for side in ("buy", "sell")
        for size in POSITION_SIZES_USD
    ]
    metric_columns.extend(("spread", "normalized_move"))
    sql = """
        SELECT o.event_id,
               e.exchange,
               e.symbol,
               CASE
                   WHEN e.funding_rate_final IS NOT NULL AND e.funding_rate_final != 0
                       THEN e.funding_rate_final
                   ELSE e.funding_rate_detected
               END AS funding_rate,
               o.seconds_to_funding,
               o.raw_bids_json,
               o.raw_asks_json
        FROM orderbook_snapshots AS o
        JOIN funding_events AS e ON e.id = o.event_id
        WHERE e.status = 'RECORDED'
        ORDER BY o.event_id, o.seconds_to_funding, o.ts_local
    """
    output: list[dict[str, Any]] = []
    current_key: tuple[int, int] | None = None
    current_meta: tuple[str, str, int, int] | None = None
    current_values = {column: [] for column in metric_columns}
    current_event_id: int | None = None
    event_start_mid: float | None = None
    recipient_direction: int | None = None
    processed = 0

    def flush() -> None:
        nonlocal current_values
        if current_meta is None:
            return
        exchange, symbol, event_id, bucket = current_meta
        row: dict[str, Any] = {
            "exchange": exchange,
            "symbol": symbol,
            "event_id": event_id,
            "bucket": bucket,
        }
        for column, values in current_values.items():
            row[column] = statistics.median(values) if values else math.nan
        output.append(row)
        current_values = {column: [] for column in metric_columns}

    for db_row in conn.execute(sql):
        bucket = second_bucket(db_row["seconds_to_funding"])
        if bucket is None:
            continue
        event_id = int(db_row["event_id"])
        if event_id != current_event_id:
            current_event_id = event_id
            event_start_mid = None
            funding_rate = finite_or_none(db_row["funding_rate"])
            recipient_direction = None if not funding_rate else (1 if funding_rate < 0 else -1)
        key = (event_id, bucket)
        if current_key is not None and key != current_key:
            flush()
        if key != current_key:
            current_key = key
            current_meta = (
                str(db_row["exchange"]).lower(),
                str(db_row["symbol"]),
                event_id,
                bucket,
            )

        bids = parse_levels(db_row["raw_bids_json"], reverse=True)
        asks = parse_levels(db_row["raw_asks_json"], reverse=False)
        if not bids or not asks:
            continue
        best_bid = bids[0][0]
        best_ask = asks[0][0]
        mid = (best_bid + best_ask) / 2
        if mid > 0 and best_ask >= best_bid:
            current_values["spread"].append((best_ask - best_bid) / mid * 10_000)
            if event_start_mid is None:
                event_start_mid = mid
            if recipient_direction is not None and event_start_mid > 0:
                current_values["normalized_move"].append(
                    recipient_direction * (mid / event_start_mid - 1) * 100
                )
        for size in POSITION_SIZES_USD:
            buy = estimate_market_impact_bps("buy", size, bids, asks)
            sell = estimate_market_impact_bps("sell", size, bids, asks)
            if math.isfinite(buy):
                current_values[f"buy_{size}"].append(buy)
            if math.isfinite(sell):
                current_values[f"sell_{size}"].append(sell)
        processed += 1
        if processed % 25_000 == 0:
            logger.info("Processed %s recorded orderbook snapshots", processed)
    flush()
    logger.info("Prepared %s event-second impact buckets", len(output))
    return pd.DataFrame(output)


def collapse_events_to_symbols(
    event_frame: pd.DataFrame,
    value_columns: Iterable[str],
) -> pd.DataFrame:
    columns = list(value_columns)
    if event_frame.empty:
        return pd.DataFrame(columns=["exchange", "symbol", "bucket", "event_count", *columns])
    group_columns = ["exchange", "symbol", "bucket"]
    values = event_frame.groupby(group_columns, as_index=False)[columns].median()
    counts = (
        event_frame.groupby(group_columns, as_index=False)["event_id"]
        .nunique()
        .rename(columns={"event_id": "event_count"})
    )
    return values.merge(counts, on=group_columns, how="left")


def weighted_quantile(values: list[float], weights: list[float], quantile: float) -> float:
    ordered = sorted(zip(values, weights, strict=True), key=lambda item: item[0])
    total_weight = sum(weight for _, weight in ordered)
    if total_weight <= 0:
        return math.nan
    threshold = quantile * total_weight
    cumulative = 0.0
    for value, weight in ordered:
        cumulative += weight
        if cumulative >= threshold:
            return value
    return ordered[-1][0]


def aggregate_metric_set(
    symbol_frame: pd.DataFrame,
    metrics: Iterable[str],
) -> dict[str, dict[str, dict[str, list[Any]]]]:
    metric_columns = list(metrics)
    result: dict[str, dict[str, dict[str, list[Any]]]] = {
        metric: {} for metric in metric_columns
    }
    if symbol_frame.empty:
        return result

    group_columns = ["exchange", "bucket"]
    grouped = symbol_frame.groupby(group_columns, sort=True)
    quantile_frames = {
        quantile: grouped[metric_columns].quantile(quantile)
        for quantile in QUANTILES
    }
    symbol_counts = grouped[metric_columns].count()
    event_values = symbol_frame.loc[:, metric_columns].notna().mul(
        symbol_frame["event_count"],
        axis=0,
    )
    event_values[group_columns] = symbol_frame[group_columns]
    event_counts = event_values.groupby(group_columns, sort=True)[metric_columns].sum()

    available_exchanges = set(symbol_frame["exchange"])
    for exchange in EXCHANGE_ORDER:
        if exchange not in available_exchanges:
            continue
        median_frame = quantile_frames[0.50].xs(exchange, level="exchange")
        p75_frame = quantile_frames[0.75].xs(exchange, level="exchange")
        p90_frame = quantile_frames[0.90].xs(exchange, level="exchange")
        exchange_symbols = symbol_counts.xs(exchange, level="exchange")
        exchange_events = event_counts.xs(exchange, level="exchange")
        for metric in metric_columns:
            valid_buckets = median_frame.index[median_frame[metric].notna()]
            rows = [
                {
                    "x": int(bucket),
                    "median": float(median_frame.at[bucket, metric]),
                    "p75": float(p75_frame.at[bucket, metric]),
                    "p90": float(p90_frame.at[bucket, metric]),
                    "symbols": int(exchange_symbols.at[bucket, metric]),
                    "events": int(exchange_events.at[bucket, metric]),
                    "exchanges": 1,
                }
                for bucket in valid_buckets
            ]
            result[metric][exchange] = transpose_rows(rows)

    all_rows: dict[str, list[dict[str, Any]]] = {metric: [] for metric in metric_columns}
    for bucket, bucket_frame in symbol_frame.groupby("bucket", sort=True):
        for metric in metric_columns:
            valid = bucket_frame.dropna(subset=[metric])
            if valid.empty:
                continue
            exchanges = sorted(set(valid["exchange"]))
            values: list[float] = []
            weights: list[float] = []
            for exchange in exchanges:
                exchange_values = valid.loc[valid["exchange"] == exchange, metric]
                symbol_weight = 1.0 / (len(exchanges) * len(exchange_values))
                values.extend(float(value) for value in exchange_values)
                weights.extend([symbol_weight] * len(exchange_values))
            all_rows[metric].append(
                {
                    "x": int(bucket),
                    "median": weighted_quantile(values, weights, 0.50),
                    "p75": weighted_quantile(values, weights, 0.75),
                    "p90": weighted_quantile(values, weights, 0.90),
                    "symbols": int(len(valid)),
                    "events": int(valid["event_count"].sum()),
                    "exchanges": len(exchanges),
                }
            )
    for metric in metric_columns:
        result[metric]["all"] = transpose_rows(all_rows[metric])
    return result


def aggregate_signed_series(symbol_frame: pd.DataFrame, metric: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    available_exchanges = set(symbol_frame["exchange"])
    for exchange in EXCHANGE_ORDER:
        if exchange not in available_exchanges:
            continue
        rows: list[dict[str, Any]] = []
        selected = symbol_frame.loc[symbol_frame["exchange"] == exchange]
        for bucket, bucket_frame in selected.groupby("bucket", sort=True):
            valid = bucket_frame.dropna(subset=[metric])
            if valid.empty:
                continue
            values = valid[metric]
            rows.append(
                {
                    "x": int(bucket),
                    "p25": float(values.quantile(0.25)),
                    "median": float(values.quantile(0.50)),
                    "p75": float(values.quantile(0.75)),
                    "symbols": int(len(valid)),
                    "events": int(valid["event_count"].sum()),
                    "exchanges": 1,
                }
            )
        result[exchange] = transpose_rows(rows, value_keys=("p25", "median", "p75"))

    all_rows: list[dict[str, Any]] = []
    for bucket, bucket_frame in symbol_frame.groupby("bucket", sort=True):
        valid = bucket_frame.dropna(subset=[metric])
        if valid.empty:
            continue
        exchanges = sorted(set(valid["exchange"]))
        values: list[float] = []
        weights: list[float] = []
        for exchange in exchanges:
            exchange_values = valid.loc[valid["exchange"] == exchange, metric]
            symbol_weight = 1.0 / (len(exchanges) * len(exchange_values))
            values.extend(float(value) for value in exchange_values)
            weights.extend([symbol_weight] * len(exchange_values))
        all_rows.append(
            {
                "x": int(bucket),
                "p25": weighted_quantile(values, weights, 0.25),
                "median": weighted_quantile(values, weights, 0.50),
                "p75": weighted_quantile(values, weights, 0.75),
                "symbols": int(len(valid)),
                "events": int(valid["event_count"].sum()),
                "exchanges": len(exchanges),
            }
        )
    result["all"] = transpose_rows(all_rows, value_keys=("p25", "median", "p75"))
    return result


def transpose_rows(
    rows: list[dict[str, Any]],
    value_keys: tuple[str, ...] = ("median", "p75", "p90"),
) -> dict[str, list[Any]]:
    keys = ("x", *value_keys, "symbols", "events", "exchanges")
    return {key: [row[key] for row in rows] for key in keys}


def build_report_data(
    impact_symbols: pd.DataFrame,
    spread_symbols: pd.DataFrame,
    summary: dict[str, dict[str, int]],
) -> dict[str, Any]:
    impact_metrics = [
        f"{side}_{size}"
        for side in ("buy", "sell")
        for size in POSITION_SIZES_USD
    ]
    aggregated_impact = aggregate_metric_set(impact_symbols, impact_metrics)
    impact: dict[str, Any] = {"buy": {}, "sell": {}}
    for side in ("buy", "sell"):
        for size in POSITION_SIZES_USD:
            metric = f"{side}_{size}"
            impact[side][str(size)] = aggregated_impact[metric]
    spread = aggregate_metric_set(spread_symbols, ["spread"])["spread"]
    normalized = aggregate_signed_series(spread_symbols, "normalized_move")
    return {
        "impact": impact,
        "spread": spread,
        "normalized": normalized,
        "summary": summary,
        "sizes": list(POSITION_SIZES_USD),
        "exchangeLabels": EXCHANGE_LABELS,
    }


def build_html(report_data: dict[str, Any]) -> str:
    data_json = json.dumps(report_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    plotly_js = get_plotlyjs()
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Market Quality Overview</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #080b10;
      --band: #10151d;
      --line: #252d38;
      --text: #edf1f7;
      --muted: #9da8b7;
      --blue: #3b82f6;
      --green: #4caf62;
      --orange: #e16b2d;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: Inter, "Segoe UI", Arial, sans-serif;
      letter-spacing: 0;
    }}
    header {{
      border-bottom: 1px solid var(--line);
      background: #0c1118;
    }}
    .header-inner, main {{
      width: min(1480px, calc(100% - 40px));
      margin: 0 auto;
    }}
    .header-inner {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 28px;
      align-items: end;
      padding: 28px 0 24px;
    }}
    h1 {{ margin: 0 0 7px; font-size: 28px; font-weight: 650; }}
    .subtitle {{ margin: 0; color: var(--muted); font-size: 14px; line-height: 1.5; }}
    .control {{ display: grid; gap: 7px; min-width: 220px; }}
    label {{ color: var(--muted); font-size: 12px; font-weight: 600; text-transform: uppercase; }}
    select {{
      width: 100%;
      min-height: 40px;
      padding: 0 36px 0 12px;
      border: 1px solid #384353;
      border-radius: 4px;
      background: #151c26;
      color: var(--text);
      font: inherit;
    }}
    .summary {{
      display: flex;
      gap: 24px;
      padding: 15px 0;
      color: var(--muted);
      font-size: 13px;
    }}
    .summary strong {{ color: var(--text); font-weight: 650; }}
    main {{ padding: 8px 0 44px; }}
    section {{ padding: 25px 0 30px; border-bottom: 1px solid var(--line); }}
    section:last-child {{ border-bottom: 0; }}
    .section-head {{
      display: flex;
      justify-content: space-between;
      align-items: end;
      gap: 20px;
      margin-bottom: 4px;
    }}
    h2 {{ margin: 0 0 6px; font-size: 18px; font-weight: 650; }}
    .description {{ margin: 0; color: var(--muted); font-size: 13px; line-height: 1.45; }}
    .size-control {{ min-width: 180px; }}
    .chart {{ width: 100%; height: 490px; }}
    .empty {{ color: var(--muted); padding: 80px 0; text-align: center; }}
    @media (max-width: 720px) {{
      .header-inner, main {{ width: min(100% - 24px, 1480px); }}
      .header-inner {{ grid-template-columns: 1fr; align-items: stretch; }}
      .section-head {{ align-items: stretch; flex-direction: column; }}
      .size-control {{ width: 100%; }}
      .summary {{ flex-wrap: wrap; gap: 10px 18px; }}
      .chart {{ height: 440px; }}
    }}
  </style>
  <script>{plotly_js}</script>
</head>
<body>
  <header>
    <div class="header-inner">
      <div>
        <h1>Market Quality Overview</h1>
        <p class="subtitle">Recorded funding events. One-second buckets, equal symbol weight, exchange-balanced All mode.</p>
        <div class="summary" id="summary"></div>
      </div>
      <div class="control">
        <label for="exchange-select">Exchange</label>
        <select id="exchange-select">
          <option value="all">All exchanges</option>
          <option value="bybit">Bybit</option>
          <option value="okx">OKX</option>
          <option value="gate">Gate</option>
        </select>
      </div>
    </div>
  </header>
  <main>
    <section>
      <div class="section-head">
        <div>
          <h2>Buy impact over time</h2>
          <p class="description">Market buy impact. Median is typical; P75 and P90 show progressively worse execution.</p>
        </div>
        <div class="control size-control">
          <label for="buy-size">Position size</label>
          <select id="buy-size"></select>
        </div>
      </div>
      <div id="buy-chart" class="chart"></div>
    </section>
    <section>
      <div class="section-head">
        <div>
          <h2>Sell impact over time</h2>
          <p class="description">Market sell impact. Median is typical; P75 and P90 show progressively worse execution.</p>
        </div>
        <div class="control size-control">
          <label for="sell-size">Position size</label>
          <select id="sell-size"></select>
        </div>
      </div>
      <div id="sell-chart" class="chart"></div>
    </section>
    <section>
      <div class="section-head">
        <div>
          <h2>Spread over time</h2>
          <p class="description">Bid-ask spread across recorded events. P75 and P90 highlight worse market conditions.</p>
        </div>
      </div>
      <div id="spread-chart" class="chart"></div>
    </section>
    <section>
      <div class="section-head">
        <div>
          <h2>Normalized directional move</h2>
          <p class="description">Positive values move toward funding receivers; negative values move against them. P25/P75 show the middle 50% of symbols.</p>
        </div>
      </div>
      <div id="normalized-chart" class="chart"></div>
    </section>
  </main>
  <script>
    const REPORT = {data_json};
    const QUANTILES = [
      ["median", "Median", "#3b82f6"],
      ["p75", "P75", "#4caf62"],
      ["p90", "P90", "#e16b2d"]
    ];
    const SIGNED_QUANTILES = [
      ["p25", "P25", "#e16b2d"],
      ["median", "Median", "#3b82f6"],
      ["p75", "P75", "#4caf62"]
    ];
    const config = {{responsive: true, displaylogo: false, scrollZoom: true}};
    const exchangeSelect = document.getElementById("exchange-select");
    const buySize = document.getElementById("buy-size");
    const sellSize = document.getElementById("sell-size");

    for (const size of REPORT.sizes) {{
      for (const select of [buySize, sellSize]) {{
        const option = document.createElement("option");
        option.value = String(size);
        option.textContent = `${{size.toLocaleString("en-US")}} USDT`;
        if (size === 1000) option.selected = true;
        select.appendChild(option);
      }}
    }}

    function seriesFor(metric, exchange, size) {{
      if (metric === "spread") return REPORT.spread[exchange];
      if (metric === "normalized") return REPORT.normalized[exchange];
      return REPORT.impact[metric][String(size)][exchange];
    }}

    function tracesFor(series, capAt100) {{
      if (!series || !series.x || series.x.length === 0) return [];
      return QUANTILES.map(([key, label, color]) => {{
        const actual = series[key];
        const displayed = actual.map(value => value == null ? null : (capAt100 ? Math.min(value, 100) : value));
        const customdata = actual.map((value, index) => [
          value,
          series.symbols[index],
          series.events[index],
          series.exchanges[index]
        ]);
        return {{
          type: "scatter",
          mode: "lines",
          name: label,
          x: series.x,
          y: displayed,
          customdata,
          connectgaps: false,
          line: {{color, width: 2.2}},
          hovertemplate:
            `${{label}}: %{{customdata[0]:.2f}} bps` +
            `<br>Symbols: %{{customdata[1]}}` +
            `<br>Events: %{{customdata[2]}}` +
            `<br>Exchanges: %{{customdata[3]}}<extra></extra>`
        }};
      }});
    }}

    function normalizedTraces(series) {{
      if (!series || !series.x || series.x.length === 0) return [];
      return SIGNED_QUANTILES.map(([key, label, color]) => {{
        const actual = series[key];
        const customdata = actual.map((value, index) => [
          value,
          series.symbols[index],
          series.events[index],
          series.exchanges[index]
        ]);
        return {{
          type: "scatter",
          mode: "lines",
          name: label,
          x: series.x,
          y: actual,
          customdata,
          connectgaps: false,
          line: {{color, width: key === "median" ? 2.6 : 1.9}},
          hovertemplate:
            `${{label}}: %{{customdata[0]:.4f}}%` +
            `<br>Symbols: %{{customdata[1]}}` +
            `<br>Events: %{{customdata[2]}}` +
            `<br>Exchanges: %{{customdata[3]}}<extra></extra>`
        }};
      }});
    }}

    function layoutFor(title, capAt100) {{
      return {{
        template: "plotly_dark",
        paper_bgcolor: "#080b10",
        plot_bgcolor: "#080b10",
        margin: {{l: 72, r: 28, t: 58, b: 82}},
        title: {{text: title, x: 0, xanchor: "left", font: {{size: 16}}}},
        font: {{family: 'Inter, "Segoe UI", Arial, sans-serif', color: "#dce3ed", size: 12}},
        hovermode: "x unified",
        hoverlabel: {{bgcolor: "#151c26", bordercolor: "#384353", font: {{color: "#edf1f7"}}}},
        legend: {{orientation: "h", x: 0, y: -0.19, xanchor: "left", yanchor: "top"}},
        xaxis: {{
          title: {{text: "Seconds to funding (T=0)", standoff: 14}},
          range: [-120, 60],
          gridcolor: "#222a35",
          zeroline: false,
          fixedrange: false
        }},
        yaxis: {{
          title: {{text: capAt100 ? "Impact (bps)" : "Spread (bps)", standoff: 12}},
          range: capAt100 ? [0, 100] : undefined,
          ticksuffix: " bps",
          gridcolor: "#222a35",
          rangemode: "tozero",
          fixedrange: false
        }},
        shapes: [
          {{type: "rect", x0: -5, x1: 5, y0: 0, y1: 1, yref: "paper", fillcolor: "rgba(148,163,184,0.10)", line: {{width: 0}}, layer: "below"}},
          {{type: "line", x0: 0, x1: 0, y0: 0, y1: 1, yref: "paper", line: {{color: "#e6edf7", width: 1.4, dash: "dash"}}}}
        ],
        annotations: [
          {{x: 0, y: 1, yref: "paper", text: "Funding T=0", showarrow: false, yshift: 13, font: {{size: 11, color: "#cbd5e1"}}}}
        ]
      }};
    }}

    function normalizedLayout(title) {{
      const layout = layoutFor(title, false);
      layout.yaxis.title.text = "Normalized move (%)";
      layout.yaxis.ticksuffix = " %";
      layout.shapes.push({{
        type: "line",
        x0: 0,
        x1: 1,
        xref: "paper",
        y0: 0,
        y1: 0,
        yref: "y",
        line: {{color: "#94a3b8", width: 1.2}}
      }});
      return layout;
    }}

    function renderImpact(side) {{
      const exchange = exchangeSelect.value;
      const size = side === "buy" ? buySize.value : sellSize.value;
      const label = REPORT.exchangeLabels[exchange];
      const series = seriesFor(side, exchange, size);
      Plotly.react(
        `${{side}}-chart`,
        tracesFor(series, true),
        layoutFor(`${{side === "buy" ? "Buy" : "Sell"}} impact — ${{label}} — ${{Number(size).toLocaleString("en-US")}} USDT`, true),
        config
      );
    }}

    function renderSpread() {{
      const exchange = exchangeSelect.value;
      const label = REPORT.exchangeLabels[exchange];
      Plotly.react(
        "spread-chart",
        tracesFor(seriesFor("spread", exchange), false),
        layoutFor(`Spread — ${{label}}`, false),
        config
      );
    }}

    function renderNormalized() {{
      const exchange = exchangeSelect.value;
      const label = REPORT.exchangeLabels[exchange];
      Plotly.react(
        "normalized-chart",
        normalizedTraces(seriesFor("normalized", exchange)),
        normalizedLayout(`Normalized directional move — ${{label}}`),
        config
      );
    }}

    function renderSummary() {{
      const summary = REPORT.summary[exchangeSelect.value] || {{event_count: 0, symbol_count: 0}};
      document.getElementById("summary").innerHTML =
        `<span><strong>${{summary.event_count.toLocaleString("en-US")}}</strong> recorded events</span>` +
        `<span><strong>${{summary.symbol_count.toLocaleString("en-US")}}</strong> exchange-symbols</span>` +
        `<span><strong>1 second</strong> buckets</span>`;
    }}

    function renderAll() {{
      renderSummary();
      renderImpact("buy");
      renderImpact("sell");
      renderSpread();
      renderNormalized();
    }}

    exchangeSelect.addEventListener("change", renderAll);
    buySize.addEventListener("change", () => renderImpact("buy"));
    sellSize.addEventListener("change", () => renderImpact("sell"));
    renderAll();
  </script>
</body>
</html>
"""


def create_report(db_path: Path, output_path: Path) -> Path:
    conn = connect_readonly(db_path)
    try:
        summary = load_recorded_summary(conn)
        if summary.get("all", {}).get("event_count", 0) == 0:
            raise ValueError("No funding_events with status RECORDED")
        impact_events = load_impact_event_buckets(conn)
    finally:
        conn.close()

    impact_columns = [
        f"{side}_{size}"
        for side in ("buy", "sell")
        for size in POSITION_SIZES_USD
    ]
    impact_symbols = collapse_events_to_symbols(impact_events, impact_columns)
    spread_symbols = collapse_events_to_symbols(impact_events, ["spread", "normalized_move"])
    logger.info(
        "Aggregated %s impact and %s spread symbol-second rows",
        len(impact_symbols),
        len(spread_symbols),
    )
    report_data = build_report_data(impact_symbols, spread_symbols, summary)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(build_html(report_data), encoding="utf-8")
    return output_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build Market Quality Overview for all recorded events.")
    parser.add_argument("--db-path", type=Path, default=settings.db_path)
    parser.add_argument(
        "--output",
        type=Path,
        default=settings.project_root / "reports" / "market_quality_overview.html",
    )
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.log_level)
    output_path = create_report(args.db_path, args.output)
    logger.info("Market Quality Overview written to %s", output_path.resolve())


if __name__ == "__main__":
    main()
