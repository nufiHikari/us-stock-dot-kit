"""TradingView-style PNG (matplotlib) and interactive HTML (Lightweight Charts / Plotly) chart renderers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.patches import Rectangle
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from tvdot.indicators import compute_indicators, compute_signal_summary
from tvdot.market_data import INTRADAY_INTERVALS


TV_BG = "#131722"
TV_PANEL = "#181c27"
TV_GRID = "#232938"
TV_TEXT = "#d1d4dc"
TV_MUTED = "#787b86"
TV_UP = "#26a69a"
TV_DOWN = "#ef5350"


def _clean_token_list(items: Iterable[str] | str | None, default: list[str]) -> list[str]:
    if items is None:
        return list(default)
    if isinstance(items, str):
        return [x.strip().upper() for x in items.split(",") if x.strip()]
    return [str(x).strip().upper() for x in items if str(x).strip()]


def render_png_chart(
    df: pd.DataFrame,
    symbol: str,
    out_path: str | Path,
    interval: str = "1d",
    overlays: Iterable[str] | str | None = ("EMA20", "EMA50", "SMA200", "BB", "SUPERTREND"),
    subplots: Iterable[str] | str | None = ("RSI", "MACD"),
    max_bars: int = 160,
) -> Path:
    """Render a TradingView dark-theme candlestick + indicator PNG chart (ASCII-only labels)."""
    if df is None or df.empty:
        raise ValueError(f"No OHLCV data available to chart for {symbol}")

    ind = compute_indicators(df)
    summary = compute_signal_summary(df, symbol)
    plot_df = ind.tail(max_bars).copy()

    overlay_set = set(_clean_token_list(overlays, ["EMA20", "EMA50", "SMA200"]))
    subplot_list = [s for s in _clean_token_list(subplots, ["RSI", "MACD"]) if s in {"RSI", "MACD", "KDJ", "ADX"}]

    n_panels = 2 + len(subplot_list)  # Price + Volume + optional oscillators
    height_ratios = [4.2, 1.1] + [1.35] * len(subplot_list)

    plt.rcParams.update(
        {
            "figure.facecolor": TV_BG,
            "axes.facecolor": TV_PANEL,
            "axes.edgecolor": TV_GRID,
            "axes.labelcolor": TV_TEXT,
            "xtick.color": TV_MUTED,
            "ytick.color": TV_TEXT,
            "grid.color": TV_GRID,
            "font.family": "DejaVu Sans",
            "font.size": 9,
        }
    )

    fig, axes = plt.subplots(
        n_panels,
        1,
        figsize=(14, 6.8 + 1.8 * len(subplot_list)),
        sharex=True,
        gridspec_kw={"height_ratios": height_ratios, "hspace": 0.08},
    )
    if n_panels == 1:
        axes = [axes]

    x = np.arange(len(plot_df))
    opens = plot_df["Open"].to_numpy(dtype=float)
    highs = plot_df["High"].to_numpy(dtype=float)
    lows = plot_df["Low"].to_numpy(dtype=float)
    closes = plot_df["Close"].to_numpy(dtype=float)
    vols = plot_df["Volume"].to_numpy(dtype=float)
    is_up = closes >= opens

    # --- 1. Main Candlestick Panel ---
    ax_price = axes[0]
    ax_price.grid(True, linestyle="--", linewidth=0.5, alpha=0.6)
    bar_w = 0.62
    for i in range(len(plot_df)):
        color = TV_UP if is_up[i] else TV_DOWN
        ax_price.plot([x[i], x[i]], [lows[i], highs[i]], color=color, linewidth=1.0, zorder=2)
        body_low = min(opens[i], closes[i])
        body_h = max(abs(closes[i] - opens[i]), (highs[i] - lows[i]) * 0.015 + 1e-4)
        rect = Rectangle(
            (x[i] - bar_w / 2.0, body_low),
            bar_w,
            body_h,
            facecolor=color,
            edgecolor=color,
            linewidth=0.6,
            zorder=3,
        )
        ax_price.add_patch(rect)

    # Overlays
    ma_styles = {
        "EMA9": ("#ff9800", 1.1, "EMA 9"),
        "EMA20": ("#2962ff", 1.35, "EMA 20"),
        "EMA50": ("#ab47bc", 1.35, "EMA 50"),
        "SMA20": ("#26c6da", 1.1, "SMA 20"),
        "SMA50": ("#ec407a", 1.1, "SMA 50"),
        "SMA200": ("#ffeb3b", 1.5, "SMA 200"),
        "VWAP": ("#ffffff", 1.2, "VWAP"),
    }
    for key, (color, lw, label) in ma_styles.items():
        if key in overlay_set and key in plot_df.columns:
            series = plot_df[key].to_numpy(dtype=float)
            if not np.all(np.isnan(series)):
                ax_price.plot(x, series, color=color, linewidth=lw, label=label, alpha=0.92, zorder=4)

    if "BB" in overlay_set and "BB_UPPER" in plot_df.columns:
        ax_price.plot(x, plot_df["BB_UPPER"], color="#78909c", linewidth=0.9, linestyle="--", label="BB(20,2)", alpha=0.8)
        ax_price.plot(x, plot_df["BB_LOWER"], color="#78909c", linewidth=0.9, linestyle="--", alpha=0.8)
        ax_price.fill_between(x, plot_df["BB_LOWER"], plot_df["BB_UPPER"], color="#546e7a", alpha=0.10)

    if "DONCHIAN" in overlay_set and "DONCHIAN_UPPER" in plot_df.columns:
        ax_price.plot(x, plot_df["DONCHIAN_UPPER"], color="#4dd0e1", linewidth=0.9, linestyle=":", label="Donchian(20)", alpha=0.8)
        ax_price.plot(x, plot_df["DONCHIAN_LOWER"], color="#4dd0e1", linewidth=0.9, linestyle=":", alpha=0.8)

    if "ICHIMOKU" in overlay_set and "ICHIMOKU_SENKOU_A" in plot_df.columns:
        sa = plot_df["ICHIMOKU_SENKOU_A"]
        sb = plot_df["ICHIMOKU_SENKOU_B"]
        ax_price.fill_between(x, sa, sb, where=(sa >= sb), color="#26a69a", alpha=0.12)
        ax_price.fill_between(x, sa, sb, where=(sa < sb), color="#ef5350", alpha=0.12)

    if "SUPERTREND" in overlay_set and "SUPERTREND" in plot_df.columns:
        st_vals = plot_df["SUPERTREND"].to_numpy(dtype=float)
        st_dirs = plot_df["SUPERTREND_DIR"].to_numpy(dtype=float)
        bull_st = np.where(st_dirs == 1, st_vals, np.nan)
        bear_st = np.where(st_dirs == -1, st_vals, np.nan)
        ax_price.plot(x, bull_st, color="#00e676", linewidth=1.6, label="SuperTrend+")
        ax_price.plot(x, bear_st, color="#ff5252", linewidth=1.6, label="SuperTrend-")

    # Latest close line
    last_close = float(closes[-1])
    ax_price.axhline(last_close, color="#90a4ae", linestyle="--", linewidth=0.8, alpha=0.7)
    ax_price.text(
        len(plot_df) - 0.5,
        last_close,
        f" {last_close:.2f}",
        color=TV_TEXT,
        fontsize=8,
        va="center",
        bbox=dict(boxstyle="round,pad=0.2", facecolor="#2a2e39", edgecolor="#434651"),
    )

    chg = summary.get("change_pct", 0.0)
    sign = "+" if chg >= 0 else ""
    title_str = (
        f"{symbol.upper()} ({interval})  Close: {last_close:.2f} ({sign}{chg:.2f}%)  |  "
        f"Score: {summary.get('score', 0):+d} [{summary.get('trend', '')}]"
    )
    ax_price.set_title(title_str, loc="left", color=TV_TEXT, fontsize=12, fontweight="bold", pad=10)
    ax_price.set_ylabel("Price (USD)")
    handles, labels = ax_price.get_legend_handles_labels()
    if handles:
        ax_price.legend(loc="upper left", ncol=min(len(labels), 6), frameon=True, facecolor="#1e222d", edgecolor=TV_GRID, fontsize=8, labelcolor=TV_TEXT)

    # --- 2. Volume Panel ---
    ax_vol = axes[1]
    ax_vol.grid(True, linestyle="--", linewidth=0.5, alpha=0.5)
    vol_colors = [TV_UP if up else TV_DOWN for up in is_up]
    ax_vol.bar(x, vols, width=0.65, color=vol_colors, alpha=0.72)
    if "VOL_MA20" in plot_df.columns:
        ax_vol.plot(x, plot_df["VOL_MA20"], color="#ffb74d", linewidth=1.0, label="Vol MA20")
    ax_vol.set_ylabel("Volume")
    ax_vol.yaxis.set_major_formatter(lambda v, _: f"{v/1e6:.1f}M" if v >= 1e6 else f"{v/1e3:.0f}K" if v >= 1e3 else f"{v:.0f}")

    # --- 3. Oscillator Subplots ---
    for idx_sub, name in enumerate(subplot_list):
        ax_sub = axes[2 + idx_sub]
        ax_sub.grid(True, linestyle="--", linewidth=0.5, alpha=0.5)
        if name == "RSI":
            ax_sub.plot(x, plot_df["RSI"], color="#ab47bc", linewidth=1.3, label="RSI(14)")
            ax_sub.axhline(70, color="#ef5350", linestyle="--", linewidth=0.8, alpha=0.7)
            ax_sub.axhline(30, color="#26a69a", linestyle="--", linewidth=0.8, alpha=0.7)
            ax_sub.axhspan(30, 70, color="#787b86", alpha=0.06)
            ax_sub.set_ylim(0, 100)
            ax_sub.set_ylabel("RSI(14)")
        elif name == "MACD":
            hist = plot_df["MACD_HIST"].fillna(0).to_numpy(dtype=float)
            h_colors = [TV_UP if v >= 0 else TV_DOWN for v in hist]
            ax_sub.bar(x, hist, width=0.65, color=h_colors, alpha=0.65)
            ax_sub.plot(x, plot_df["MACD"], color="#2962ff", linewidth=1.2, label="MACD")
            ax_sub.plot(x, plot_df["MACD_SIGNAL"], color="#ff9800", linewidth=1.2, label="Signal")
            ax_sub.axhline(0, color=TV_MUTED, linewidth=0.7)
            ax_sub.set_ylabel("MACD")
        elif name == "KDJ":
            ax_sub.plot(x, plot_df["KDJ_K"], color="#29b6f6", linewidth=1.1, label="K")
            ax_sub.plot(x, plot_df["KDJ_D"], color="#ffca28", linewidth=1.1, label="D")
            ax_sub.plot(x, plot_df["KDJ_J"], color="#ab47bc", linewidth=1.1, label="J")
            ax_sub.axhline(80, color="#ef5350", linestyle="--", linewidth=0.7, alpha=0.6)
            ax_sub.axhline(20, color="#26a69a", linestyle="--", linewidth=0.7, alpha=0.6)
            ax_sub.set_ylabel("KDJ")
        elif name == "ADX":
            ax_sub.plot(x, plot_df["ADX"], color="#ffffff", linewidth=1.3, label="ADX")
            ax_sub.plot(x, plot_df["PLUS_DI"], color=TV_UP, linewidth=1.0, label="+DI")
            ax_sub.plot(x, plot_df["MINUS_DI"], color=TV_DOWN, linewidth=1.0, label="-DI")
            ax_sub.axhline(20, color=TV_MUTED, linestyle="--", linewidth=0.7)
            ax_sub.set_ylabel("ADX")
        ax_sub.legend(loc="upper left", ncol=3, frameon=False, fontsize=8, labelcolor=TV_TEXT)

    # X-axis date ticks
    step = max(1, len(plot_df) // 9)
    tick_idx = list(range(0, len(plot_df), step))
    if tick_idx[-1] != len(plot_df) - 1:
        tick_idx.append(len(plot_df) - 1)
    fmt = "%Y-%m-%d %H:%M" if interval.lower().strip() in INTRADAY_INTERVALS else "%Y-%m-%d"
    tick_labels = [plot_df.index[i].strftime(fmt) for i in tick_idx]
    axes[-1].set_xticks(tick_idx)
    axes[-1].set_xticklabels(tick_labels, rotation=20, ha="right", fontsize=8)
    axes[-1].set_xlim(-1, len(plot_df) + 2)

    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_file, dpi=150, bbox_inches="tight", facecolor=TV_BG)
    plt.close(fig)
    return out_file


def render_lightweight_html(
    df: pd.DataFrame,
    symbol: str,
    out_path: str | Path,
    interval: str = "1d",
) -> Path:
    """Render an interactive TradingView Lightweight Charts standalone HTML dashboard."""
    if df is None or df.empty:
        raise ValueError(f"No OHLCV data available to chart for {symbol}")

    ind = compute_indicators(df)
    summary = compute_signal_summary(df, symbol)
    is_intraday = interval.lower().strip() in INTRADAY_INTERVALS

    def _to_time(ts: pd.Timestamp) -> int | str:
        if is_intraday:
            return int(ts.timestamp())
        return ts.strftime("%Y-%m-%d")

    candles = []
    volumes = []
    ema20, ema50, sma200, bb_up, bb_low, st_bull, st_bear = [], [], [], [], [], [], []
    rsi_data = []

    for ts, row in ind.iterrows():
        t = _to_time(ts)
        o, h, l, c, v = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]), float(row["Volume"])
        candles.append({"time": t, "open": round(o, 3), "high": round(h, 3), "low": round(l, 3), "close": round(c, 3)})
        volumes.append(
            {
                "time": t,
                "value": round(v, 0),
                "color": "rgba(38, 166, 154, 0.55)" if c >= o else "rgba(239, 83, 80, 0.55)",
            }
        )
        if pd.notna(row.get("EMA20")):
            ema20.append({"time": t, "value": round(float(row["EMA20"]), 3)})
        if pd.notna(row.get("EMA50")):
            ema50.append({"time": t, "value": round(float(row["EMA50"]), 3)})
        if pd.notna(row.get("SMA200")):
            sma200.append({"time": t, "value": round(float(row["SMA200"]), 3)})
        if pd.notna(row.get("BB_UPPER")) and pd.notna(row.get("BB_LOWER")):
            bb_up.append({"time": t, "value": round(float(row["BB_UPPER"]), 3)})
            bb_low.append({"time": t, "value": round(float(row["BB_LOWER"]), 3)})
        if pd.notna(row.get("SUPERTREND")):
            val = round(float(row["SUPERTREND"]), 3)
            if int(row.get("SUPERTREND_DIR", 1)) == 1:
                st_bull.append({"time": t, "value": val})
            else:
                st_bear.append({"time": t, "value": val})
        if pd.notna(row.get("RSI")):
            rsi_data.append({"time": t, "value": round(float(row["RSI"]), 2)})

    payload = {
        "symbol": symbol.upper(),
        "interval": interval,
        "summary": summary,
        "candles": candles,
        "volumes": volumes,
        "ema20": ema20,
        "ema50": ema50,
        "sma200": sma200,
        "bb_up": bb_up,
        "bb_low": bb_low,
        "st_bull": st_bull,
        "st_bear": st_bear,
        "rsi": rsi_data,
    }

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{symbol.upper()} ({interval}) · TradingView Lightweight Charts</title>
<script src="https://unpkg.com/lightweight-charts@4.2.1/dist/lightweight-charts.standalone.production.js"></script>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: #131722; color: #d1d4dc; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
  .topbar {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 16px; background: #181c27; border-bottom: 1px solid #2a2e39; }}
  .title {{ font-size: 16px; font-weight: 700; }}
  .badge {{ display: inline-block; padding: 3px 8px; border-radius: 4px; font-size: 12px; font-weight: 600; margin-left: 8px; background: #263238; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; }}
  .controls label {{ display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }}
  .legend {{ padding: 6px 16px; font-size: 12px; color: #9598a1; background: #131722; border-bottom: 1px solid #1e222d; }}
  #chart-main {{ width: 100%; height: 64vh; min-height: 400px; }}
  #chart-rsi {{ width: 100%; height: 22vh; min-height: 140px; border-top: 1px solid #2a2e39; }}
</style>
</head>
<body>
<div class="topbar">
  <div class="title">
    {symbol.upper()} <span style="color:#787b86;font-weight:500;">({interval})</span>
    <span class="badge">Close: {summary.get("close")} ({summary.get("change_pct"):+.2f}%)</span>
    <span class="badge">Score: {summary.get("score"):+d} · {summary.get("trend")}</span>
  </div>
  <div class="controls">
    <label><input type="checkbox" id="t-ema20" checked /> EMA20</label>
    <label><input type="checkbox" id="t-ema50" checked /> EMA50</label>
    <label><input type="checkbox" id="t-sma200" checked /> SMA200</label>
    <label><input type="checkbox" id="t-bb" /> Bollinger</label>
    <label><input type="checkbox" id="t-st" checked /> SuperTrend</label>
  </div>
</div>
<div class="legend" id="legend">Hover over chart for OHLCV & RSI values.</div>
<div id="chart-main"></div>
<div id="chart-rsi"></div>
<script>
const DATA = {json.dumps(payload)};
const commonOpts = {{
  layout: {{ background: {{ color: '#131722' }}, textColor: '#d1d4dc' }},
  grid: {{ vertLines: {{ color: '#1e222d' }}, horzLines: {{ color: '#1e222d' }} }},
  crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }},
  timeScale: {{ borderColor: '#2a2e39', timeVisible: true }},
  rightPriceScale: {{ borderColor: '#2a2e39' }}
}};

const mainChart = LightweightCharts.createChart(document.getElementById('chart-main'), commonOpts);
const candleSeries = mainChart.addCandlestickSeries({{
  upColor: '#26a69a', downColor: '#ef5350', borderVisible: false,
  wickUpColor: '#26a69a', wickDownColor: '#ef5350'
}});
candleSeries.setData(DATA.candles);

const volSeries = mainChart.addHistogramSeries({{
  priceFormat: {{ type: 'volume' }}, priceScaleId: '',
  scaleMargins: {{ top: 0.82, bottom: 0 }}
}});
volSeries.setData(DATA.volumes);

const sEma20 = mainChart.addLineSeries({{ color: '#2962ff', lineWidth: 1.5, title: 'EMA20' }}); sEma20.setData(DATA.ema20);
const sEma50 = mainChart.addLineSeries({{ color: '#ab47bc', lineWidth: 1.5, title: 'EMA50' }}); sEma50.setData(DATA.ema50);
const sSma200 = mainChart.addLineSeries({{ color: '#ffeb3b', lineWidth: 1.8, title: 'SMA200' }}); sSma200.setData(DATA.sma200);
const sBbUp = mainChart.addLineSeries({{ color: '#78909c', lineWidth: 1, lineStyle: 2, visible: false }}); sBbUp.setData(DATA.bb_up);
const sBbLow = mainChart.addLineSeries({{ color: '#78909c', lineWidth: 1, lineStyle: 2, visible: false }}); sBbLow.setData(DATA.bb_low);
const sStBull = mainChart.addLineSeries({{ color: '#00e676', lineWidth: 2, lineStyle: 0, lastValueVisible: false, priceLineVisible: false }}); sStBull.setData(DATA.st_bull);
const sStBear = mainChart.addLineSeries({{ color: '#ff5252', lineWidth: 2, lineStyle: 0, lastValueVisible: false, priceLineVisible: false }}); sStBear.setData(DATA.st_bear);

const rsiChart = LightweightCharts.createChart(document.getElementById('chart-rsi'), commonOpts);
const rsiSeries = rsiChart.addLineSeries({{ color: '#ab47bc', lineWidth: 1.5, title: 'RSI(14)' }});
rsiSeries.setData(DATA.rsi);
rsiSeries.createPriceLine({{ price: 70, color: '#ef5350', lineWidth: 1, lineStyle: 2, axisLabelVisible: true }});
rsiSeries.createPriceLine({{ price: 30, color: '#26a69a', lineWidth: 1, lineStyle: 2, axisLabelVisible: true }});

mainChart.timeScale().subscribeVisibleLogicalRangeChange(r => {{ if (r) rsiChart.timeScale().setVisibleLogicalRange(r); }});
rsiChart.timeScale().subscribeVisibleLogicalRangeChange(r => {{ if (r) mainChart.timeScale().setVisibleLogicalRange(r); }});

mainChart.subscribeCrosshairMove(param => {{
  const leg = document.getElementById('legend');
  if (!param || !param.time) return;
  const bar = param.seriesData.get(candleSeries);
  const vol = param.seriesData.get(volSeries);
  if (bar) {{
    leg.textContent = `${{DATA.symbol}} | ${{param.time}} | O: ${{bar.open}} H: ${{bar.high}} L: ${{bar.low}} C: ${{bar.close}} | Vol: ${{vol ? vol.value.toLocaleString() : '-'}}`;
  }}
}});

document.getElementById('t-ema20').onchange = e => sEma20.applyOptions({{ visible: e.target.checked }});
document.getElementById('t-ema50').onchange = e => sEma50.applyOptions({{ visible: e.target.checked }});
document.getElementById('t-sma200').onchange = e => sSma200.applyOptions({{ visible: e.target.checked }});
document.getElementById('t-bb').onchange = e => {{ sBbUp.applyOptions({{ visible: e.target.checked }}); sBbLow.applyOptions({{ visible: e.target.checked }}); }};
document.getElementById('t-st').onchange = e => {{ sStBull.applyOptions({{ visible: e.target.checked }}); sStBear.applyOptions({{ visible: e.target.checked }}); }};

window.addEventListener('resize', () => {{
  mainChart.applyOptions({{ width: document.getElementById('chart-main').clientWidth }});
  rsiChart.applyOptions({{ width: document.getElementById('chart-rsi').clientWidth }});
}});
</script>
</body>
</html>
"""
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(html_doc, encoding="utf-8")
    return out_file


def render_plotly_html(
    df: pd.DataFrame,
    symbol: str,
    out_path: str | Path,
    interval: str = "1d",
) -> Path:
    """Render an interactive multi-subplot Plotly HTML chart."""
    if df is None or df.empty:
        raise ValueError(f"No OHLCV data available to chart for {symbol}")

    ind = compute_indicators(df)
    summary = compute_signal_summary(df, symbol)
    fig = make_subplots(
        rows=4,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=[0.52, 0.14, 0.17, 0.17],
    )
    fig.add_trace(
        go.Candlestick(
            x=ind.index,
            open=ind["Open"],
            high=ind["High"],
            low=ind["Low"],
            close=ind["Close"],
            name=symbol.upper(),
            increasing_line_color=TV_UP,
            decreasing_line_color=TV_DOWN,
        ),
        row=1,
        col=1,
    )
    for col_name, color in [("EMA20", "#2962ff"), ("EMA50", "#ab47bc"), ("SMA200", "#ffeb3b")]:
        if col_name in ind.columns:
            fig.add_trace(go.Scatter(x=ind.index, y=ind[col_name], mode="lines", name=col_name, line=dict(color=color, width=1.4)), row=1, col=1)

    vol_colors = [TV_UP if c >= o else TV_DOWN for c, o in zip(ind["Close"], ind["Open"])]
    fig.add_trace(go.Bar(x=ind.index, y=ind["Volume"], name="Volume", marker_color=vol_colors, opacity=0.7), row=2, col=1)
    fig.add_trace(go.Scatter(x=ind.index, y=ind["RSI"], mode="lines", name="RSI(14)", line=dict(color="#ab47bc", width=1.5)), row=3, col=1)
    fig.add_hline(y=70, line_dash="dash", line_color="#ef5350", row=3, col=1)
    fig.add_hline(y=30, line_dash="dash", line_color="#26a69a", row=3, col=1)

    hist_colors = [TV_UP if v >= 0 else TV_DOWN for v in ind["MACD_HIST"].fillna(0)]
    fig.add_trace(go.Bar(x=ind.index, y=ind["MACD_HIST"], name="MACD Hist", marker_color=hist_colors, opacity=0.65), row=4, col=1)
    fig.add_trace(go.Scatter(x=ind.index, y=ind["MACD"], mode="lines", name="MACD", line=dict(color="#2962ff", width=1.3)), row=4, col=1)
    fig.add_trace(go.Scatter(x=ind.index, y=ind["MACD_SIGNAL"], mode="lines", name="Signal", line=dict(color="#ff9800", width=1.3)), row=4, col=1)

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=TV_BG,
        plot_bgcolor=TV_PANEL,
        title=f"{symbol.upper()} ({interval}) | Close {summary.get('close')} ({summary.get('change_pct'):+.2f}%) | Score {summary.get('score'):+d}",
        xaxis_rangeslider_visible=False,
        height=880,
    )
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(str(out_file), include_plotlyjs="cdn")
    return out_file
