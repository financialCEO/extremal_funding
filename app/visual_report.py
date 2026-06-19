from __future__ import annotations

import argparse
import html
import logging
import math
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson
import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
from plotly.subplots import make_subplots

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.utils import setup_logging  # noqa: E402


logger = logging.getLogger(__name__)

POSITION_SIZES_USD = (100, 500, 1000, 2000, 5000)
DEPTH_WINDOWS_BPS = (10, 25, 50, 100)
PLOT_TEMPLATE = "plotly_dark"


@dataclass(slots=True)
class EventContext:
    event: dict[str, Any]
    market: pd.DataFrame
    orderbook: pd.DataFrame
    templates: pd.DataFrame
    quality_status: str
    quality_notes: list[str]


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def load_event_context(db_path: Path, event_id: int) -> EventContext:
    conn = connect(db_path)
    try:
        event_row = conn.execute(
            "SELECT * FROM funding_events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if event_row is None:
            raise ValueError(f"funding_events.id={event_id} not found")

        event = dict(event_row)
        market = pd.read_sql_query(
            """
            SELECT *
            FROM market_snapshots
            WHERE event_id = ?
            ORDER BY seconds_to_funding, ts_local
            """,
            conn,
            params=[event_id],
        )
        orderbook = pd.read_sql_query(
            """
            SELECT *
            FROM orderbook_snapshots
            WHERE event_id = ?
            ORDER BY seconds_to_funding, ts_local
            """,
            conn,
            params=[event_id],
        )
        templates = _load_template_results(conn, event_id)
    finally:
        conn.close()

    quality_status, quality_notes = calculate_quality_status(market, orderbook)
    return EventContext(
        event=event,
        market=market,
        orderbook=orderbook,
        templates=templates,
        quality_status=quality_status,
        quality_notes=quality_notes,
    )


def calculate_quality_status(market: pd.DataFrame, orderbook: pd.DataFrame) -> tuple[str, list[str]]:
    notes: list[str] = []
    if market.empty:
        notes.append("No market snapshots.")
    if orderbook.empty:
        notes.append("No orderbook snapshots.")

    if not market.empty:
        pre_count = int((market["seconds_to_funding"] < -10).sum())
        core_count = int(market["seconds_to_funding"].between(-10, 15).sum())
        post_count = int((market["seconds_to_funding"] > 15).sum())
        if pre_count == 0:
            notes.append("No pre-funding market snapshots.")
        if core_count == 0:
            notes.append("No market snapshots inside T-10s..T+15s.")
        if post_count == 0:
            notes.append("No post-funding market snapshots.")
        if "ts_local" in market.columns and len(market) > 1:
            ts_local = pd.Series(market["ts_local"])
            max_gap_ms = int(ts_local.sort_values().diff().max())
            if max_gap_ms > 2_000:
                notes.append(f"Large market timestamp gap: {max_gap_ms} ms.")
        if not {"bid", "ask"}.issubset(market.columns) or market[["bid", "ask"]].dropna().empty:
            notes.append("Missing bid/ask market data.")

    if not orderbook.empty:
        core_ob_count = int(orderbook["seconds_to_funding"].between(-10, 15).sum())
        if core_ob_count == 0:
            notes.append("No orderbook snapshots inside T-10s..T+15s.")
        if orderbook[["raw_bids_json", "raw_asks_json"]].dropna().empty:
            notes.append("Missing raw orderbook JSON.")

    if not notes:
        return "QUALITY_OK", notes
    if market.empty or orderbook.empty or any("T-10s..T+15s" in note for note in notes):
        return "QUALITY_BAD", notes
    return "QUALITY_PARTIAL", notes


def build_price_chart(ctx: EventContext) -> tuple[str, list[str]]:
    df = ctx.market.copy()
    if df.empty:
        return placeholder("Price movement around funding", "No market snapshots for this event."), []

    fig = go.Figure()
    line_specs = [
        ("bid", "Bid", "#4cc9f0", None, 2.0),
        ("ask", "Ask", "#f72585", None, 2.0),
        ("last_price", "Last price", "#e0e1dd", None, 1.2),
        ("mark_price", "Mark price", "#ffd166", "dash", 1.4),
        ("index_price", "Index price", "#80ed99", "dot", 1.4),
    ]
    for column, name, color, dash, width in line_specs:
        if column in df.columns and bool(df[column].notna().any()):
            fig.add_trace(
                go.Scatter(
                    x=df["seconds_to_funding"],
                    y=df[column],
                    mode="lines",
                    name=name,
                    line=dict(color=color, width=width, dash=dash),
                )
            )

    decorate_time_figure(fig, title=event_title(ctx, "Price movement around funding"))
    fig.update_yaxes(title_text="Price")
    comments = price_comments(df)
    return fig_html(fig), comments


def build_normalized_move_chart(ctx: EventContext) -> tuple[str, list[str]]:
    df = ctx.market.copy()
    if df.empty or not {"bid", "ask"}.issubset(df.columns):
        return placeholder("Normalized directional move", "No bid/ask data for normalized move."), []

    df = df.dropna(subset=["bid", "ask"]).copy()
    if df.empty:
        return placeholder("Normalized directional move", "Bid/ask values are empty."), []

    funding_rate = _safe_float(ctx.event.get("funding_rate_final")) or _safe_float(
        ctx.event.get("funding_rate_detected")
    )
    if funding_rate is None or funding_rate == 0:
        return placeholder("Normalized directional move", "Funding rate is zero or missing."), []

    recipient_direction = 1 if funding_rate < 0 else -1
    df["display_mid"] = (df["bid"] + df["ask"]) / 2
    start_mid = df["display_mid"].iloc[0]
    if not start_mid or math.isnan(start_mid):
        return placeholder("Normalized directional move", "Cannot calculate display midpoint."), []

    df["normalized_move_pct"] = recipient_direction * (df["display_mid"] / start_mid - 1) * 100

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=df["seconds_to_funding"],
            y=df["normalized_move_pct"],
            mode="lines",
            name="Move toward funding receivers",
            line=dict(color="#80ed99", width=2.2),
        )
    )
    decorate_time_figure(fig, title=event_title(ctx, "Normalized directional move"))
    fig.update_yaxes(title_text="Normalized move, %")
    fig.add_annotation(
        xref="paper",
        yref="paper",
        x=0.01,
        y=0.98,
        text="Positive = move toward funding receivers",
        showarrow=False,
        align="left",
        font=dict(size=12, color="#d8dee9"),
        bgcolor="rgba(15,23,42,0.65)",
    )
    return fig_html(fig), normalized_comments(df)


def build_spread_chart(ctx: EventContext) -> tuple[str, list[str]]:
    df = ctx.market.copy()
    if df.empty or not {"bid", "ask"}.issubset(df.columns):
        return placeholder("Spread around funding", "No bid/ask data for spread chart."), []

    df = df.dropna(subset=["bid", "ask"]).copy()
    df["display_mid"] = (df["bid"] + df["ask"]) / 2
    df = df.loc[df["display_mid"] > 0].copy()
    if df.empty:
        return placeholder("Spread around funding", "Cannot calculate spread from bid/ask."), []
    df["spread_bps"] = (df["ask"] - df["bid"]) / df["display_mid"] * 10_000

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=df["seconds_to_funding"],
            y=df["spread_bps"],
            mode="lines",
            name="Spread",
            line=dict(color="#fca311", width=2.0),
        )
    )
    for value in (10, 25, 50, 100):
        fig.add_hline(
            y=value,
            line_width=1,
            line_dash="dot",
            line_color="rgba(220,220,220,0.28)",
            annotation_text=f"{value} bps",
            annotation_position="right",
        )
    decorate_time_figure(fig, title=event_title(ctx, "Spread around funding"))
    fig.update_yaxes(title_text="Spread, bps")
    return fig_html(fig), spread_comments(df)


def build_depth_chart(ctx: EventContext) -> tuple[str, list[str]]:
    df = ctx.orderbook.copy()
    required = ["bid_depth_10bps", "ask_depth_10bps", "bid_depth_25bps", "ask_depth_25bps"]
    if df.empty or not all(column in df.columns for column in required):
        return placeholder("Orderbook depth around funding", "Orderbook depth metrics are missing."), []
    if df[required].dropna(how="all").empty:
        return placeholder(
            "Orderbook depth around funding",
            "Depth metrics are NULL. Run calculate/backfill_orderbook_metrics.py first.",
        ), []

    fig = go.Figure()
    specs = [
        ("bid_depth_10bps", "Bid depth 10bps", "#4cc9f0", None),
        ("ask_depth_10bps", "Ask depth 10bps", "#f72585", None),
        ("bid_depth_25bps", "Bid depth 25bps", "#90dbf4", None),
        ("ask_depth_25bps", "Ask depth 25bps", "#ff8fab", None),
        ("bid_depth_50bps", "Bid depth 50bps", "#bde0fe", "legendonly"),
        ("ask_depth_50bps", "Ask depth 50bps", "#ffc2d1", "legendonly"),
        ("bid_depth_100bps", "Bid depth 100bps", "#caf0f8", "legendonly"),
        ("ask_depth_100bps", "Ask depth 100bps", "#ffccd5", "legendonly"),
    ]
    for column, name, color, visible in specs:
        if column in df.columns and bool(df[column].notna().any()):
            fig.add_trace(
                go.Scatter(
                    x=df["seconds_to_funding"],
                    y=df[column],
                    mode="lines",
                    name=name,
                    visible=visible,
                    line=dict(color=color, width=1.8),
                )
            )

    decorate_time_figure(fig, title=event_title(ctx, "Orderbook depth around funding"))
    fig.update_yaxes(title_text="Depth, USDT notional")
    return fig_html(fig), depth_comments(df)


def build_impact_chart(ctx: EventContext) -> tuple[str, list[str]]:
    df = ctx.orderbook.copy()
    if df.empty or not {"raw_bids_json", "raw_asks_json"}.issubset(df.columns):
        return placeholder("Market impact by position size", "No raw orderbook data for impact chart."), []

    impact_df = calculate_impact_frame(df)
    if impact_df.empty:
        return placeholder("Market impact by position size", "Cannot calculate market impact."), []

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.09,
        subplot_titles=("Buy impact through asks", "Sell impact into bids"),
    )
    palette = {
        100: "#80ed99",
        500: "#4cc9f0",
        1000: "#ffd166",
        2000: "#f77f00",
        5000: "#f72585",
    }
    for size in POSITION_SIZES_USD:
        fig.add_trace(
            go.Scatter(
                x=impact_df["seconds_to_funding"],
                y=impact_df[f"buy_{size}"],
                mode="lines",
                name=f"Buy {size} USDT",
                legendgroup=f"{size}",
                line=dict(color=palette[size], width=1.8),
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=impact_df["seconds_to_funding"],
                y=impact_df[f"sell_{size}"],
                mode="lines",
                name=f"Sell {size} USDT",
                legendgroup=f"{size}",
                showlegend=False,
                line=dict(color=palette[size], width=1.8),
            ),
            row=2,
            col=1,
        )

    decorate_time_figure(fig, title=event_title(ctx, "Market impact by position size"))
    fig.update_yaxes(title_text="Buy impact, bps", row=1, col=1)
    fig.update_yaxes(title_text="Sell impact, bps", row=2, col=1)
    fig.update_xaxes(title_text="Seconds to funding", row=2, col=1)
    return fig_html(fig), impact_comments(impact_df)


def build_template_heatmap(ctx: EventContext, template_name: str | None, size: float | None) -> tuple[str, list[str]]:
    df = ctx.templates.copy()
    if df.empty:
        return placeholder(
            "Template PnL heatmap",
            "template_results table is missing or has no rows for this event.",
        ), ["Offline template simulator has not produced results yet."]

    if "is_valid" in df.columns:
        valid_mask = df["is_valid"].fillna(1).astype(bool)
    else:
        valid_mask = pd.Series(True, index=df.index)
    df = df.loc[valid_mask].copy()
    if df.empty:
        return placeholder("Template PnL heatmap", "All template rows are invalid."), []

    if template_name is None or template_name not in set(df["template_name"]):
        template_name = str(df["template_name"].iloc[0])
    if size is None or size not in set(df["position_size_usd"]):
        size = float(df[df["template_name"] == template_name]["position_size_usd"].iloc[0])

    selected = df.loc[(df["template_name"] == template_name) & (df["position_size_usd"] == size)].copy()
    if selected.empty:
        return placeholder("Template PnL heatmap", "No template rows match selected template/size."), []
    selected["net_return_pct"] = selected["net_return"] * 100
    pivot = selected.pivot_table(
        index="entry_offset_s",
        columns="exit_offset_s",
        values="net_return_pct",
        aggfunc="mean",
    ).sort_index()

    fig = go.Figure(
        data=go.Heatmap(
            x=list(pivot.columns),
            y=list(pivot.index),
            z=pivot.to_numpy(),
            colorscale=[
                [0.0, "#8b1e3f"],
                [0.45, "#202635"],
                [0.5, "#111827"],
                [0.55, "#1f3b32"],
                [1.0, "#2a9d8f"],
            ],
            zmid=0,
            colorbar=dict(title="Net return, %"),
            hovertemplate=(
                "entry=%{y}s<br>exit=%{x}s<br>"
                "net=%{z:.4f}%<extra></extra>"
            ),
        )
    )
    decorate_base_layout(fig, title=event_title(ctx, f"Template PnL heatmap: {template_name}, {size:g} USDT"))
    fig.update_xaxes(title_text="Exit offset, seconds")
    fig.update_yaxes(title_text="Entry offset, seconds")
    return fig_html(fig), ["Positive cells are green; negative cells are red; center is zero net return."]


def build_report(ctx: EventContext, template_name: str | None, size: float | None) -> str:
    sections = [
        ("1. Price movement around funding", *build_price_chart(ctx)),
        ("2. Normalized directional move", *build_normalized_move_chart(ctx)),
        ("3. Spread around funding", *build_spread_chart(ctx)),
        ("4. Orderbook depth around funding", *build_depth_chart(ctx)),
        ("5. Market impact by position size", *build_impact_chart(ctx)),
        ("6. Template PnL heatmap", *build_template_heatmap(ctx, template_name, size)),
    ]

    fragments: list[str] = []
    for index, (title, figure_html, comments) in enumerate(sections, start=1):
        if figure_html.startswith("<div class='placeholder'"):
            rendered = figure_html
        else:
            rendered = figure_html
        fragments.append(section_html(title, rendered, comments))

    return full_html(ctx, "\n".join(fragments))


def write_report(ctx: EventContext, html_report: str) -> Path:
    event_id = ctx.event["id"]
    symbol = safe_filename(str(ctx.event["symbol"]))
    output_dir = settings.project_root / "reports" / "events"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{event_id}_{symbol}_visual_report.html"
    output_path.write_text(html_report, encoding="utf-8")
    return output_path


def fig_html(fig: go.Figure) -> str:
    return fig.to_html(full_html=False, include_plotlyjs=False, config={"displaylogo": False})


def decorate_time_figure(fig: go.Figure, title: str) -> None:
    decorate_base_layout(fig, title)
    fig.update_layout(hovermode="x unified")
    fig.update_xaxes(title_text="Seconds to funding")
    fig.add_vline(
        x=0,
        line_width=2,
        line_dash="dash",
        line_color="#ffffff",
        annotation_text="Funding T=0",
        annotation_position="bottom right",
    )
    fig.add_vrect(
        x0=-5,
        x1=5,
        fillcolor="#f77f00",
        opacity=0.16,
        line_width=0,
        annotation_text="Bybit uncertainty zone T-5s..T+5s",
        annotation_position="bottom left",
    )


def decorate_base_layout(fig: go.Figure, title: str) -> None:
    fig.update_layout(
        template=PLOT_TEMPLATE,
        title=dict(text=title, x=0.02, xanchor="left"),
        width=1320,
        height=660,
        margin=dict(l=70, r=40, t=110, b=105),
        paper_bgcolor="#0b1020",
        plot_bgcolor="#111827",
        font=dict(color="#e5e7eb", size=13),
        legend=dict(orientation="h", yanchor="top", y=-0.18, xanchor="left", x=0),
    )
    fig.update_xaxes(gridcolor="rgba(255,255,255,0.08)", zeroline=False)
    fig.update_yaxes(gridcolor="rgba(255,255,255,0.08)", zeroline=False)


def event_title(ctx: EventContext, title: str) -> str:
    event = ctx.event
    funding_rate = event.get("funding_rate_final") or event.get("funding_rate_detected")
    funding_ts = format_ts(event.get("next_funding_ts"))
    return (
        f"{title}<br>"
        f"<span style='font-size:12px;color:#aeb7c7'>{event.get('symbol')} | "
        f"event #{event.get('id')} | funding={funding_rate} | T={funding_ts}</span>"
    )


def section_html(title: str, figure_html: str, comments: list[str]) -> str:
    comment_items = "".join(f"<li>{html.escape(comment)}</li>" for comment in comments)
    if not comment_items:
        comment_items = "<li>No deterministic warning from this section.</li>"
    return f"""
    <section class="report-section">
      <h2>{html.escape(title)}</h2>
      <div class="chart-wrap">{figure_html}</div>
      <div class="interpretation">
        <h3>Rule-based notes</h3>
        <ul>{comment_items}</ul>
      </div>
    </section>
    """


def full_html(ctx: EventContext, body: str) -> str:
    event = ctx.event
    quality_notes = "".join(f"<li>{html.escape(note)}</li>" for note in ctx.quality_notes)
    if not quality_notes:
        quality_notes = "<li>No quality warnings.</li>"
    market_count = len(ctx.market)
    orderbook_count = len(ctx.orderbook)
    funding_ts = format_ts(event.get("next_funding_ts"))
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(str(event.get("symbol")))} event #{event.get("id")} visual report</title>
  <script>{get_plotlyjs()}</script>
  <style>
    :root {{
      --bg: #070b16;
      --panel: #0f172a;
      --panel-2: #111827;
      --text: #e5e7eb;
      --muted: #9ca3af;
      --line: rgba(255,255,255,0.10);
      --accent: #4cc9f0;
    }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: Inter, Segoe UI, Arial, sans-serif;
      line-height: 1.45;
    }}
    .page {{
      width: min(1440px, calc(100vw - 48px));
      margin: 0 auto;
      padding: 32px 0 56px;
    }}
    .hero {{
      padding: 26px 28px;
      border: 1px solid var(--line);
      background: linear-gradient(180deg, #111827 0%, #0f172a 100%);
      border-radius: 8px;
      margin-bottom: 22px;
    }}
    h1, h2, h3 {{ margin: 0; letter-spacing: 0; }}
    h1 {{ font-size: 30px; font-weight: 760; }}
    h2 {{ font-size: 21px; margin-bottom: 14px; }}
    h3 {{ font-size: 14px; color: var(--muted); margin-bottom: 8px; }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 12px;
      margin-top: 20px;
    }}
    .meta {{
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      background: rgba(255,255,255,0.03);
    }}
    .label {{ color: var(--muted); font-size: 12px; }}
    .value {{ margin-top: 4px; font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }}
    .report-section {{
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel);
      padding: 20px 20px 18px;
      margin: 18px 0;
    }}
    .chart-wrap {{
      overflow-x: auto;
      background: var(--panel-2);
      border-radius: 8px;
      border: 1px solid rgba(255,255,255,0.06);
    }}
    .interpretation {{
      margin-top: 14px;
      padding: 13px 15px;
      background: rgba(76,201,240,0.07);
      border: 1px solid rgba(76,201,240,0.18);
      border-radius: 8px;
    }}
    ul {{ margin: 0; padding-left: 19px; color: #d1d5db; }}
    .placeholder {{
      min-height: 210px;
      display: grid;
      place-items: center;
      color: var(--muted);
      padding: 24px;
      text-align: center;
      background: #111827;
    }}
    @media (max-width: 900px) {{
      .meta-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .page {{ width: min(100vw - 24px, 1440px); }}
    }}
  </style>
</head>
<body>
  <main class="page">
    <header class="hero">
      <h1>{html.escape(str(event.get("symbol")))} Visual Funding Report</h1>
      <div class="meta-grid">
        {meta("Event ID", event.get("id"))}
        {meta("Exchange", event.get("exchange"))}
        {meta("Funding T", funding_ts)}
        {meta("Status", event.get("status"))}
        {meta("Funding detected", event.get("funding_rate_detected"))}
        {meta("Funding final", event.get("funding_rate_final"))}
        {meta("Market snapshots", market_count)}
        {meta("Orderbook snapshots", orderbook_count)}
        {meta("Quality", ctx.quality_status)}
      </div>
      <div class="interpretation" style="margin-top:16px">
        <h3>Data quality notes</h3>
        <ul>{quality_notes}</ul>
      </div>
    </header>
    {body}
  </main>
</body>
</html>"""


def meta(label: str, value: Any) -> str:
    return f"""
    <div class="meta">
      <div class="label">{html.escape(label)}</div>
      <div class="value">{html.escape(str(value))}</div>
    </div>
    """


def placeholder(title: str, message: str) -> str:
    return (
        "<div class='placeholder'>"
        f"<div><strong>{html.escape(title)}</strong><br>{html.escape(message)}</div>"
        "</div>"
    )


def calculate_impact_frame(orderbook: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, float]] = []
    for row in orderbook.itertuples(index=False):
        raw_bids = getattr(row, "raw_bids_json", "")
        raw_asks = getattr(row, "raw_asks_json", "")
        bids = parse_levels(raw_bids, reverse=True)
        asks = parse_levels(raw_asks, reverse=False)
        if not bids or not asks:
            continue

        output: dict[str, float] = {"seconds_to_funding": float(getattr(row, "seconds_to_funding"))}
        for size in POSITION_SIZES_USD:
            output[f"buy_{size}"] = estimate_market_impact_bps("buy", size, bids, asks)
            output[f"sell_{size}"] = estimate_market_impact_bps("sell", size, bids, asks)
        rows.append(output)
    return pd.DataFrame(rows)


def estimate_market_impact_bps(
    side: str,
    position_size_usd: float,
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
) -> float:
    if side == "buy":
        best_ask = asks[0][0]
        remaining_usd = position_size_usd
        total_qty = 0.0
        total_cost = 0.0
        for price, size in asks:
            level_notional = price * size
            take_notional = min(remaining_usd, level_notional)
            take_qty = take_notional / price
            total_qty += take_qty
            total_cost += take_notional
            remaining_usd -= take_notional
            if remaining_usd <= 1e-9:
                break
        if remaining_usd > 1e-9 or total_qty <= 0:
            return math.nan
        avg_price = total_cost / total_qty
        return max(0.0, (avg_price - best_ask) / best_ask * 10_000)

    best_bid = bids[0][0]
    target_qty = position_size_usd / best_bid
    remaining_qty = target_qty
    total_proceeds = 0.0
    for price, size in bids:
        take_qty = min(remaining_qty, size)
        total_proceeds += take_qty * price
        remaining_qty -= take_qty
        if remaining_qty <= 1e-12:
            break
    if remaining_qty > 1e-12 or target_qty <= 0:
        return math.nan
    avg_price = total_proceeds / target_qty
    return max(0.0, (best_bid - avg_price) / best_bid * 10_000)


def parse_levels(raw_json: str, reverse: bool) -> list[tuple[float, float]]:
    try:
        levels = orjson.loads(raw_json)
    except orjson.JSONDecodeError:
        return []
    parsed: list[tuple[float, float]] = []
    if not isinstance(levels, list):
        return parsed
    for level in levels:
        if not isinstance(level, list) or len(level) < 2:
            continue
        try:
            price = float(level[0])
            size = float(level[1])
        except (TypeError, ValueError):
            continue
        if price > 0 and size > 0:
            parsed.append((price, size))
    parsed.sort(key=lambda item: item[0], reverse=reverse)
    return parsed


def price_comments(df: pd.DataFrame) -> list[str]:
    comments: list[str] = []
    if {"bid", "ask"}.issubset(df.columns) and not df[["bid", "ask"]].dropna().empty:
        view = df.dropna(subset=["bid", "ask"]).copy()
        view["mid"] = (view["bid"] + view["ask"]) / 2
        start = float(view["mid"].iloc[0])
        end = float(view["mid"].iloc[-1])
        if start > 0:
            comments.append(f"Display midpoint changed by {(end / start - 1) * 100:.3f}% over the recorded window.")
        zone = view[view["seconds_to_funding"].between(-5, 5)]
        if not zone.empty and start > 0:
            zone_mid = zone.loc[:, "mid"]
            zone_move = (float(zone_mid.iloc[-1]) / float(zone_mid.iloc[0]) - 1) * 100
            comments.append(f"Move inside T±5s uncertainty zone: {zone_move:.3f}%.")
    return comments


def normalized_comments(df: pd.DataFrame) -> list[str]:
    comments: list[str] = []
    pre = df[df["seconds_to_funding"] < 0]
    post = df[df["seconds_to_funding"] > 0]
    if not pre.empty:
        comments.append(
            f"Pre-funding normalized move ended at {float(pre.loc[:, 'normalized_move_pct'].iloc[-1]):.3f}%."
        )
    if not post.empty:
        comments.append(
            f"Post-funding normalized move ended at {float(post.loc[:, 'normalized_move_pct'].iloc[-1]):.3f}%."
        )
    return comments


def spread_comments(df: pd.DataFrame) -> list[str]:
    comments = [f"Median spread: {df['spread_bps'].median():.2f} bps; max spread: {df['spread_bps'].max():.2f} bps."]
    zone = df[df["seconds_to_funding"].between(-5, 5)]
    if not zone.empty and zone["spread_bps"].max() > df["spread_bps"].median() * 2:
        comments.append("Spread spiked inside T±5s uncertainty zone.")
    return comments


def depth_comments(df: pd.DataFrame) -> list[str]:
    comments: list[str] = []
    zone = df[df["seconds_to_funding"].between(-5, 5)]
    for column, label in (("bid_depth_10bps", "Bid 10bps"), ("ask_depth_10bps", "Ask 10bps")):
        if column in df.columns and bool(df[column].notna().any()):
            median_depth = df[column].median()
            zone_min = zone.loc[:, column].min() if not zone.empty else math.nan
            comments.append(f"{label} median depth: {median_depth:,.0f} USDT.")
            if not math.isnan(zone_min) and median_depth > 0 and zone_min < median_depth * 0.5:
                comments.append(f"{label} depth dropped sharply inside T±5s.")
    return comments


def impact_comments(df: pd.DataFrame) -> list[str]:
    comments: list[str] = []
    for size in (1000, 5000):
        buy_col = f"buy_{size}"
        sell_col = f"sell_{size}"
        if buy_col in df.columns:
            comments.append(f"{size} USDT buy median impact: {df[buy_col].median(skipna=True):.2f} bps.")
        if sell_col in df.columns:
            comments.append(f"{size} USDT sell median impact: {df[sell_col].median(skipna=True):.2f} bps.")
    return comments


def _load_template_results(conn: sqlite3.Connection, event_id: int) -> pd.DataFrame:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='template_results'"
    ).fetchone()
    if not exists:
        return pd.DataFrame()
    return pd.read_sql_query(
        "SELECT * FROM template_results WHERE event_id = ?",
        conn,
        params=[event_id],
    )


def format_ts(ts_ms: Any) -> str:
    ts = _safe_float(ts_ms)
    if ts is None:
        return "n/a"
    return datetime.fromtimestamp(ts / 1000, tz=UTC).isoformat()


def safe_filename(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in value)


def _safe_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create an interactive visual report for one funding event.")
    parser.add_argument("--event-id", type=int, required=True)
    parser.add_argument("--template", dest="template_name")
    parser.add_argument("--size", type=float)
    parser.add_argument("--db-path", type=Path, default=settings.db_path)
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.log_level)
    ctx = load_event_context(args.db_path, args.event_id)
    html_report = build_report(ctx, args.template_name, args.size)
    output_path = write_report(ctx, html_report)
    logger.info("Visual report written to %s", output_path)


if __name__ == "__main__":
    main()
