"""Multi-timeframe AI Agent briefing generator for US stock technical + fundamental co-piloting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tvdot.chart import render_png_chart
from tvdot.indicators import compute_signal_summary
from tvdot.market_data import fetch_ohlcv, get_fundamentals

_TF_DEFAULT_PERIOD = {
    "1wk": "2y",
    "1d": "1y",
    "1h": "60d",
    "15m": "30d",
}


def analyze_symbol(
    symbol: str,
    timeframes: list[str] | None = None,
    render_chart: bool = False,
    output_dir: str | Path = "outputs",
) -> dict[str, Any]:
    """Build a multi-timeframe technical, S/R, risk-reward & fundamental briefing for an AI agent."""
    sym = symbol.strip().upper()
    tfs = timeframes or ["1wk", "1d", "1h"]

    tf_summaries: dict[str, dict[str, Any]] = {}
    daily_df = None
    for tf in tfs:
        period = _TF_DEFAULT_PERIOD.get(tf, "6mo")
        df = fetch_ohlcv(sym, period=period, interval=tf)
        if tf == "1d":
            daily_df = df
        if not df.empty:
            tf_summaries[tf] = compute_signal_summary(df, sym)

    if not tf_summaries:
        raise ValueError(f"Could not fetch market data for {sym}")

    primary_tf = "1d" if "1d" in tf_summaries else next(iter(tf_summaries))
    primary = tf_summaries[primary_tf]

    scores = [v["score"] for v in tf_summaries.values() if "score" in v]
    avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0
    if all(s >= 15 for s in scores):
        alignment = "Multi-Timeframe Bullish Resonance"
    elif all(s <= -15 for s in scores):
        alignment = "Multi-Timeframe Bearish Resonance"
    else:
        alignment = "Mixed / Divergent Across Timeframes"

    close = float(primary["close"])
    atr = primary.get("atr14")
    risk_plan = {}
    if atr and atr > 0:
        stop_15 = round(close - 1.5 * atr, 2)
        stop_20 = round(close - 2.0 * atr, 2)
        risk_15 = close - stop_15
        risk_20 = close - stop_20
        risk_plan = {
            "atr14": atr,
            "stop_1_5x_atr": stop_15,
            "stop_2_0x_atr": stop_20,
            "target_2r_from_1_5x": round(close + 2.0 * risk_15, 2),
            "target_3r_from_1_5x": round(close + 3.0 * risk_15, 2),
            "target_2r_from_2_0x": round(close + 2.0 * risk_20, 2),
        }

    fundamentals = get_fundamentals(sym)

    chart_path = None
    if render_chart:
        if daily_df is None or daily_df.empty:
            daily_df = fetch_ohlcv(sym, period="6mo", interval="1d")
        if not daily_df.empty:
            chart_path = str(
                render_png_chart(
                    daily_df,
                    sym,
                    Path(output_dir) / f"{sym}_1d_analysis.png",
                    interval="1d",
                )
            )

    return {
        "symbol": sym,
        "primary_timeframe": primary_tf,
        "alignment": alignment,
        "avg_score": avg_score,
        "timeframes": tf_summaries,
        "risk_plan": risk_plan,
        "fundamentals": fundamentals,
        "chart_path": chart_path,
    }


def format_analysis_markdown(report: dict[str, Any]) -> str:
    sym = report["symbol"]
    fund = report.get("fundamentals", {})
    ptf = report["primary_timeframe"]
    p = report["timeframes"][ptf]
    piv = p.get("pivots", {})

    def _fmt_mcap(v: Any) -> str:
        if not v:
            return "-"
        if v >= 1e12:
            return f"${v/1e12:.2f}T"
        if v >= 1e9:
            return f"${v/1e9:.2f}B"
        return f"${v/1e6:.1f}M"

    lines = [
        f"## AI Trading Briefing: {sym} ({fund.get('name', sym)})",
        f"- **Alignment**: {report['alignment']} (Avg Score: `{report['avg_score']:+.1f}`)",
        f"- **Price ({ptf})**: `${p['close']:.2f}` ({p['change_pct']:+.2f}%) | As of: `{p['as_of']}`",
        f"- **Sector / Industry**: {fund.get('sector') or '-'} / {fund.get('industry') or '-'} | MCap: {_fmt_mcap(fund.get('market_cap'))} | Trailing PE: {fund.get('pe_trailing') or '-'} | Forward PE: {fund.get('pe_forward') or '-'}",
        "",
        "### Multi-Timeframe Scorecard",
        "| Timeframe | Close | Score | Trend | RSI(14) | MACD | SuperTrend | ADX(14) |",
        "| :--- | ---: | ---: | :--- | ---: | :--- | :--- | ---: |",
    ]
    for tf, d in report["timeframes"].items():
        lines.append(
            f"| {tf} | {d['close']:.2f} | {d['score']:+d} | {d['trend']} | {d.get('rsi14') or '-'} | "
            f"{d.get('macd_status')} | {d.get('supertrend_dir')} ({d.get('supertrend')}) | {d.get('adx14') or '-'} |"
        )

    lines.extend(
        [
            "",
            "### Key Levels & Risk/Reward (ATR-Based)",
            f"- **20D Support / Resistance**: `{piv.get('low_20d')}` / `{piv.get('high_20d')}` | **60D Range**: `{piv.get('low_60d')}` – `{piv.get('high_60d')}`",
            f"- **Classic Pivots**: S2 `{piv.get('pivot_s2')}` · S1 `{piv.get('pivot_s1')}` · P `{piv.get('pivot_p')}` · R1 `{piv.get('pivot_r1')}` · R2 `{piv.get('pivot_r2')}`",
            f"- **MAs**: EMA20 `{p.get('ema20')}` | EMA50 `{p.get('ema50')}` | SMA200 `{p.get('sma200')}` | VWAP `{p.get('vwap')}`",
        ]
    )
    rp = report.get("risk_plan") or {}
    if rp:
        lines.append(
            f"- **ATR(14) = {rp['atr14']}**: 1.5x ATR Stop `{rp['stop_1_5x_atr']}` (2R Target `{rp['target_2r_from_1_5x']}`, 3R `{rp['target_3r_from_1_5x']}`) | 2.0x ATR Stop `{rp['stop_2_0x_atr']}` (2R `{rp['target_2r_from_2_0x']}`)"
        )

    lines.extend(["", "### Technical Signal Notes"])
    for n in p.get("notes", []):
        lines.append(f"- {n}")

    if report.get("chart_path"):
        lines.append(f"\n- **Chart PNG**: `{report['chart_path']}`")
    lines.append("\n> *Disclaimer: Technical analysis & quantitative metrics are for research only, not investment advice.*")
    return "\n".join(lines)
