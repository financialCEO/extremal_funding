from __future__ import annotations

import argparse
import html
import json
import logging
import math
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
from plotly.subplots import make_subplots

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.utils import setup_logging  # noqa: E402
from visual.common import estimate_market_impact_bps, parse_levels  # noqa: E402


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
        vertical_spacing=0.17,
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
                name=f"{size} USDT",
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

    decorate_base_layout(fig, title=event_title(ctx, "Market impact by position size"))
    fig.update_layout(
        height=900,
        hovermode="x unified",
        margin=dict(l=82, r=42, t=120, b=125),
        legend=dict(orientation="h", yanchor="top", y=-0.10, xanchor="left", x=0),
    )
    for row in (1, 2):
        fig.add_vline(
            x=0,
            row=row,
            col=1,
            line_width=2,
            line_dash="dash",
            line_color="#ffffff",
        )
        fig.add_vrect(
            x0=-5,
            x1=5,
            row=row,
            col=1,
            fillcolor="#f77f00",
            opacity=0.16,
            line_width=0,
        )
    fig.add_annotation(
        xref="paper",
        yref="paper",
        x=0.995,
        y=1.025,
        xanchor="right",
        yanchor="bottom",
        text="T=0; shaded zone T-5s..T+5s",
        showarrow=False,
        font=dict(size=11, color="#cbd5e1"),
    )
    fig.update_yaxes(title_text="Buy impact, bps", row=1, col=1)
    fig.update_yaxes(title_text="Sell impact, bps", row=2, col=1)
    fig.update_xaxes(title_text=None, row=1, col=1)
    fig.update_xaxes(title_text="Seconds to funding", row=2, col=1)
    return fig_html(fig), impact_comments(impact_df)


def build_template_heatmap(ctx: EventContext, template_name: str | None, size: float | None) -> tuple[str, list[str]]:
    df = ctx.templates.copy()
    if df.empty:
        return placeholder(
            "Template PnL heatmap",
            "template_results table is missing or has no rows for this event.",
        ), ["Offline template simulator has not produced results yet."]

    if template_name is None or template_name not in set(df["template_name"]):
        template_name = str(df["template_name"].iloc[0])
    if size is None or size not in set(df["position_size_usd"]):
        size = float(df[df["template_name"] == template_name]["position_size_usd"].iloc[0])

    fields = (
        "template_name", "position_size_usd", "entry_offset_s", "exit_offset_s",
        "reverse_offset_s", "reverse_hold_s", "confirm_offset_s",
        "confirm_threshold_bps", "stop_bps", "price_entry", "price_reverse",
        "price_exit", "gross_return", "funding_income", "fees", "net_return",
        "stopped", "stop_phase", "exit_reason", "is_valid", "invalid_reason",
    )
    records: list[dict[str, Any]] = []
    for row in df.itertuples(index=False):
        record: dict[str, Any] = {}
        for field in fields:
            value = getattr(row, field, None)
            if value is None or bool(pd.isna(value)):
                record[field] = None
            elif hasattr(value, "item"):
                record[field] = value.item()
            else:
                record[field] = value
        records.append(record)

    chart_id = f"template-explorer-{ctx.event['id']}"
    data_json = json.dumps(records, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    initial_template = json.dumps(template_name)
    initial_size = json.dumps(float(size))
    explorer = f"""
    <div class="template-explorer" id="{chart_id}">
      <div class="template-controls">
        <label>Стратегия<select data-role="strategy"></select></label>
        <label>Размер позиции<select data-role="size"></select></label>
        <label data-control="stop">Стоп-лосс<select data-role="stop"></select></label>
        <label data-control="reverse">Время разворота<select data-role="reverse"></select></label>
        <label data-control="confirm">Время подтверждения<select data-role="confirm"></select></label>
        <label data-control="threshold">Порог подтверждения<select data-role="threshold"></select></label>
      </div>
      <div class="template-guide">
        <strong>Как читать:</strong> каждая ячейка — один вариант сделки. По вертикали выбери время входа,
        по горизонтали — время выхода. Число и цвет показывают итоговую доходность после funding и комиссий.
        Зеленый — прибыль, красный — убыток, серый крест — вариант нельзя рассчитать.
      </div>
      <div class="template-status" data-role="status"></div>
      <div class="template-chart" data-role="chart"></div>
    </div>
    <script>
      (() => {{
        const root = document.getElementById({json.dumps(chart_id)});
        const rows = {data_json};
        const initialTemplate = {initial_template};
        const initialSize = {initial_size};
        const get = role => root.querySelector(`[data-role="${{role}}"]`);
        const control = name => root.querySelector(`[data-control="${{name}}"]`);
        const strategy = get("strategy");
        const size = get("size");
        const stop = get("stop");
        const reverse = get("reverse");
        const confirm = get("confirm");
        const threshold = get("threshold");
        const strategyLabels = {{
          PRE_ONLY: "Вход и выход до funding",
          HOLD_THROUGH_FUNDING: "Удержание через funding",
          POST_REVERSAL_ONLY: "Сделка после funding",
          PRE_THEN_REVERSE: "Вход до funding и разворот",
          PRE_THEN_CONDITIONAL_REVERSE: "Вход до funding и условный разворот"
        }};

        const numericSort = (a, b) => Number(a) - Number(b);
        const unique = (items, field) => [...new Set(items.map(row => row[field] == null ? "none" : String(row[field])))]
          .sort((a, b) => a === "none" ? -1 : b === "none" ? 1 : numericSort(a, b));
        const labelValue = (field, value) => {{
          if (value === "none") return "None";
          if (field === "strategy") return strategyLabels[value] || value;
          if (field === "size") return `${{Number(value).toLocaleString("en-US")}} USDT`;
          if (field === "threshold" || field === "stop") return `${{value}} bps`;
          return `T${{Number(value) >= 0 ? "+" : ""}}${{value}}s`;
        }};
        const setOptions = (select, values, field, preferred) => {{
          const previous = preferred ?? select.value;
          select.innerHTML = "";
          for (const value of values) {{
            const option = document.createElement("option");
            option.value = value;
            option.textContent = labelValue(field, value);
            select.appendChild(option);
          }}
          if (values.includes(String(previous))) select.value = String(previous);
        }};
        const selectedBase = () => rows.filter(row =>
          row.template_name === strategy.value && String(row.position_size_usd) === size.value
        );
        const matches = (row, field, select) =>
          (row[field] == null ? "none" : String(row[field])) === select.value;

        function refreshParameterControls() {{
          let base = selectedBase();
          setOptions(stop, unique(base, "stop_bps"), "stop");
          const needsReverse = strategy.value === "PRE_THEN_REVERSE";
          const needsConfirm = strategy.value === "PRE_THEN_CONDITIONAL_REVERSE";
          control("reverse").hidden = !needsReverse;
          control("confirm").hidden = !needsConfirm;
          control("threshold").hidden = !needsConfirm;
          if (needsReverse) setOptions(reverse, unique(base, "reverse_offset_s"), "reverse");
          if (needsConfirm) {{
            setOptions(confirm, unique(base, "confirm_offset_s"), "confirm");
            setOptions(threshold, unique(base, "confirm_threshold_bps"), "threshold");
          }}
        }}

        function filteredRows() {{
          const needsReverse = strategy.value === "PRE_THEN_REVERSE";
          const needsConfirm = strategy.value === "PRE_THEN_CONDITIONAL_REVERSE";
          return selectedBase().filter(row =>
            matches(row, "stop_bps", stop) &&
            (!needsReverse || matches(row, "reverse_offset_s", reverse)) &&
            (!needsConfirm || (
              matches(row, "confirm_offset_s", confirm) &&
              matches(row, "confirm_threshold_bps", threshold)
            ))
          );
        }}

        function pct(value) {{ return value == null ? null : Number(value) * 100; }}
        function render() {{
          const selected = filteredRows();
          const visibleRows = selected.filter(row => row.is_valid);
          const xs = [...new Set(visibleRows.map(row => Number(row.exit_offset_s)))].sort(numericSort);
          const ys = [...new Set(visibleRows.map(row => Number(row.entry_offset_s)))].sort(numericSort);
          const xLabels = xs.map(value => `T${{value >= 0 ? "+" : ""}}${{value}}s`);
          const yLabels = ys.map(value => `T${{value >= 0 ? "+" : ""}}${{value}}s`);
          const byCell = new Map(visibleRows.map(row => [`${{row.entry_offset_s}}|${{row.exit_offset_s}}`, row]));
          const z = [];
          const custom = [];
          for (const y of ys) {{
            const zRow = [];
            const customRow = [];
            for (const x of xs) {{
              const row = byCell.get(`${{y}}|${{x}}`);
              if (!row) {{
                zRow.push(null);
                customRow.push(null);
                continue;
              }}
              zRow.push(pct(row.net_return));
              customRow.push([
                pct(row.gross_return), pct(row.funding_income), pct(row.fees),
                row.price_entry, row.price_reverse, row.price_exit,
                row.stopped ? "yes" : "no", row.stop_phase || "—", row.exit_reason || "—"
              ]);
            }}
            z.push(zRow);
            custom.push(customRow);
          }}
          const validValues = z.flat().filter(value => value != null && Number.isFinite(value));
          const bound = Math.max(0.1, ...validValues.map(value => Math.abs(value)));
          const traces = [{{
            type: "heatmap", x: xLabels, y: yLabels, z, customdata: custom,
            zmin: -bound, zmax: bound, zmid: 0,
            colorscale: [[0,"#8b1e3f"],[0.45,"#202635"],[0.5,"#111827"],[0.55,"#1f3b32"],[1,"#2a9d8f"]],
            colorbar: {{title: "Итог, %", thickness: 16}},
            xgap: 2, ygap: 2,
            texttemplate: "%{{z:.2f}}%",
            textfont: {{size: 12, color: "#f8fafc"}},
            hoverongaps: false,
            hovertemplate:
              "Вход %{{y}} → выход %{{x}}" +
              "<br>Итог: %{{z:.4f}}%" +
              "<br>До комиссий, включая funding: %{{customdata[0]:.4f}}%" +
              "<br>Funding: %{{customdata[1]:.4f}}%" +
              "<br>Комиссии: %{{customdata[2]:.4f}}%" +
              "<br>Цена входа: %{{customdata[3]:.8g}}" +
              "<br>Цена разворота: %{{customdata[4]:.8g}}" +
              "<br>Цена выхода: %{{customdata[5]:.8g}}" +
              "<br>Стоп: %{{customdata[6]}} (%{{customdata[7]}})" +
              "<br>Причина выхода: %{{customdata[8]}}<extra></extra>"
          }}];
          get("status").textContent = `Показано рассчитанных вариантов: ${{visibleRows.length}}`;
          const chartHeight = Math.max(430, Math.min(620, ys.length * 58 + 190));
          Plotly.react(get("chart"), traces, {{
            template: "plotly_dark", autosize: true, height: chartHeight,
            paper_bgcolor: "#0b1020", plot_bgcolor: "#111827",
            margin: {{l: 125, r: 70, t: 62, b: 105}},
            title: {{text: `${{strategyLabels[strategy.value] || strategy.value}} · ${{Number(size.value).toLocaleString("en-US")}} USDT`, x: 0.01}},
            xaxis: {{
              type: "category", categoryorder: "array", categoryarray: xLabels,
              title: {{text: "Время выхода относительно funding", standoff: 22}},
              tickfont: {{size: 12, color: "#cbd5e1"}}, automargin: true,
              gridcolor: "rgba(255,255,255,0.08)"
            }},
            yaxis: {{
              type: "category", categoryorder: "array", categoryarray: yLabels,
              title: {{text: "Время входа относительно funding", standoff: 20}},
              tickfont: {{size: 12, color: "#cbd5e1"}}, automargin: true,
              gridcolor: "rgba(255,255,255,0.08)"
            }},
            hoverlabel: {{bgcolor: "#151c26"}}
          }}, {{displaylogo: false, responsive: true}});
        }}

        const strategies = [...new Set(rows.map(row => row.template_name))].sort();
        setOptions(strategy, strategies, "strategy", initialTemplate);
        const refreshSizes = () => {{
          const values = unique(rows.filter(row => row.template_name === strategy.value), "position_size_usd");
          setOptions(size, values, "size", initialSize);
        }};
        strategy.addEventListener("change", () => {{ refreshSizes(); refreshParameterControls(); render(); }});
        size.addEventListener("change", () => {{ refreshParameterControls(); render(); }});
        for (const select of [stop, reverse, confirm, threshold]) select.addEventListener("change", render);
        refreshSizes();
        refreshParameterControls();
        render();
      }})();
    </script>
    """
    return explorer, [
        "Green cells are profitable after taker fees; red cells are negative.",
        "Invalid cells have missing snapshots or insufficient saved orderbook depth.",
    ]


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
    clean_html = "\n".join(line.rstrip() for line in html_report.splitlines()) + "\n"
    output_path.write_text(clean_html, encoding="utf-8", newline="\n")
    return output_path


def fig_html(fig: go.Figure) -> str:
    return fig.to_html(
        full_html=False,
        include_plotlyjs=False,
        config={"displaylogo": False, "responsive": True},
    )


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
        annotation_text="Funding uncertainty zone T-5s..T+5s",
        annotation_position="bottom left",
    )


def decorate_base_layout(fig: go.Figure, title: str) -> None:
    fig.update_layout(
        template=PLOT_TEMPLATE,
        title=dict(text=title, x=0.02, xanchor="left"),
        autosize=True,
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
      width: min(1680px, calc(100vw - 48px));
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
    .chart-wrap .plotly-graph-div {{
      width: 100% !important;
    }}
    .template-explorer {{ padding: 18px 18px 8px; }}
    .template-controls {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
      margin-bottom: 12px;
    }}
    .template-controls label {{
      display: grid;
      gap: 6px;
      color: var(--muted);
      font-size: 12px;
      font-weight: 650;
      text-transform: uppercase;
    }}
    .template-controls label[hidden] {{ display: none; }}
    .template-controls select {{
      width: 100%;
      min-height: 40px;
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 4px;
      padding: 0 10px;
      background: #151c26;
      color: var(--text);
      font: inherit;
      text-transform: none;
    }}
    .template-guide {{
      margin: 4px 0 12px;
      padding: 10px 12px;
      border-left: 3px solid #2a9d8f;
      background: rgba(42,157,143,0.08);
      color: #cbd5e1;
      font-size: 13px;
      line-height: 1.5;
    }}
    .template-guide strong {{ color: #f8fafc; }}
    .template-status {{
      min-height: 22px;
      color: var(--muted);
      font-size: 13px;
      margin-bottom: 2px;
    }}
    .template-chart {{ width: 100%; min-height: 430px; }}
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
      .page {{ width: min(100vw - 24px, 1680px); }}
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
            comments.append(f"Move inside T-5s..T+5s uncertainty zone: {zone_move:.3f}%.")
    return comments


def normalized_comments(df: pd.DataFrame) -> list[str]:
    comments: list[str] = []
    pre = df[df["seconds_to_funding"] < 0]
    post = df[df["seconds_to_funding"] > 0]
    if not pre.empty:
        comments.append(
            "Normalized move immediately before funding: "
            f"{float(pre.loc[:, 'normalized_move_pct'].iloc[-1]):.3f}% versus recording start."
        )
    if not post.empty:
        comments.append(
            "Normalized move at recording end: "
            f"{float(post.loc[:, 'normalized_move_pct'].iloc[-1]):.3f}% versus recording start."
        )
    return comments


def spread_comments(df: pd.DataFrame) -> list[str]:
    comments = [f"Median spread: {df['spread_bps'].median():.2f} bps; max spread: {df['spread_bps'].max():.2f} bps."]
    zone = df[df["seconds_to_funding"].between(-5, 5)]
    if not zone.empty and zone["spread_bps"].max() > df["spread_bps"].median() * 2:
        comments.append("Spread spiked inside T-5s..T+5s uncertainty zone.")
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
                comments.append(f"{label} depth dropped sharply inside T-5s..T+5s.")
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
        """
        SELECT *
        FROM template_results
        WHERE event_id = ?
          AND engine_version = (
              SELECT engine_version
              FROM template_results
              WHERE event_id = ?
              ORDER BY calculated_at_ms DESC
              LIMIT 1
          )
        ORDER BY template_name, position_size_usd, entry_offset_s, exit_offset_s
        """,
        conn,
        params=[event_id, event_id],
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
