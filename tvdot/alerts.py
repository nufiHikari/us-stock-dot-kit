"""Scheduled US stock alert rules evaluator with cooldown deduplication."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tvdot.chart import render_png_chart
from tvdot.indicators import compute_indicators, compute_signal_summary
from tvdot.market_data import fetch_ohlcv

DEFAULT_ALERTS_EXAMPLE: dict[str, Any] = {
    "cooldown_minutes": 240,
    "rules": [
        {
            "id": "nvda-rsi-low",
            "symbol": "NVDA",
            "interval": "1d",
            "condition": "rsi_below",
            "threshold": 35,
            "note": "NVDA pullback oversold watch",
            "enabled": True,
        },
        {
            "id": "spy-supertrend-bear",
            "symbol": "SPY",
            "interval": "1d",
            "condition": "supertrend_bear",
            "note": "SPY daily SuperTrend bearish warning",
            "enabled": True,
        },
        {
            "id": "qqq-bb-squeeze",
            "symbol": "QQQ",
            "interval": "1d",
            "condition": "bb_squeeze",
            "note": "QQQ volatility squeeze breakout watch",
            "enabled": True,
        },
        {
            "id": "aapl-vol-spike",
            "symbol": "AAPL",
            "interval": "1d",
            "condition": "vol_ratio_above",
            "threshold": 1.8,
            "note": "AAPL unusual volume spike",
            "enabled": True,
        },
    ],
}

SUPPORTED_CONDITIONS = {
    "price_above",
    "price_below",
    "pct_change_above",
    "pct_change_below",
    "rsi_above",
    "rsi_below",
    "macd_golden_cross",
    "macd_death_cross",
    "supertrend_bull",
    "supertrend_bear",
    "bb_squeeze",
    "ema_cross_above",
    "ema_cross_below",
    "vol_ratio_above",
    "td_a13_buy",
    "td_a13_sell",
    "td_13_buy",
    "td_13_sell",
}


def init_alerts_config(config_path: str | Path, overwrite: bool = False) -> Path:
    path = Path(config_path)
    if path.exists() and not overwrite:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(DEFAULT_ALERTS_EXAMPLE, indent=2), encoding="utf-8")
    return path


def load_alerts_config(config_path: str | Path) -> dict[str, Any]:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Alert config not found: {path}. Run `tvdot alert init` first.")
    return json.loads(path.read_text(encoding="utf-8"))


def save_alerts_config(config_path: str | Path, data: dict[str, Any]) -> None:
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def add_alert_rule(
    config_path: str | Path,
    symbol: str,
    condition: str,
    threshold: float | None = None,
    interval: str = "1d",
    note: str = "",
    rule_id: str | None = None,
) -> dict[str, Any]:
    if condition not in SUPPORTED_CONDITIONS:
        raise ValueError(f"Unsupported condition '{condition}'. Supported: {', '.join(sorted(SUPPORTED_CONDITIONS))}")
    path = Path(config_path)
    if not path.exists():
        init_alerts_config(path)
    cfg = load_alerts_config(path)
    rules = cfg.setdefault("rules", [])
    sym = symbol.strip().upper()
    rid = rule_id or f"{sym.lower()}-{condition}-{int(time.time()) % 10000}"
    rule = {
        "id": rid,
        "symbol": sym,
        "interval": interval,
        "condition": condition,
        "threshold": threshold,
        "note": note,
        "enabled": True,
    }
    rules.append(rule)
    save_alerts_config(path, cfg)
    return rule


def remove_alert_rule(config_path: str | Path, rule_id: str) -> bool:
    cfg = load_alerts_config(config_path)
    before = len(cfg.get("rules", []))
    cfg["rules"] = [r for r in cfg.get("rules", []) if r.get("id") != rule_id]
    if len(cfg["rules"]) == before:
        return False
    save_alerts_config(config_path, cfg)
    return True


def _load_state(state_path: Path) -> dict[str, float]:
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state_path: Path, state: dict[str, float]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _evaluate_rule(rule: dict[str, Any]) -> tuple[bool, str, dict[str, Any], Any]:
    sym = str(rule["symbol"]).strip().upper()
    interval = str(rule.get("interval", "1d")).lower().strip()
    if interval in {"1m", "3m"}:
        period = "5d"
    elif interval in {"2m", "5m", "15m", "30m", "90m"}:
        period = "60d"
    elif interval in {"1h", "60m", "2h", "4h"}:
        period = "180d"
    else:
        period = "1y"
    df = fetch_ohlcv(sym, period=period, interval=interval, usage="alert")
    if df.empty or len(df) < 5:
        return False, "No data", {}, df

    ind = compute_indicators(df)
    summary = compute_signal_summary(df, sym)
    last = ind.iloc[-1]
    prev = ind.iloc[-2] if len(ind) >= 2 else last

    cond = rule["condition"]
    thresh = rule.get("threshold")
    close = float(last["Close"])
    chg_pct = float(summary.get("change_pct") or 0.0)
    rsi = summary.get("rsi14")
    vol_ratio = summary.get("vol_ratio")

    triggered = False
    reason = ""

    if cond == "price_above" and thresh is not None:
        triggered = close >= float(thresh)
        reason = f"Close {close:.2f} >= {float(thresh):.2f}"
    elif cond == "price_below" and thresh is not None:
        triggered = close <= float(thresh)
        reason = f"Close {close:.2f} <= {float(thresh):.2f}"
    elif cond == "pct_change_above" and thresh is not None:
        triggered = chg_pct >= float(thresh)
        reason = f"Change {chg_pct:+.2f}% >= {float(thresh):+.2f}%"
    elif cond == "pct_change_below" and thresh is not None:
        triggered = chg_pct <= float(thresh)
        reason = f"Change {chg_pct:+.2f}% <= {float(thresh):+.2f}%"
    elif cond == "rsi_above" and thresh is not None and rsi is not None:
        triggered = rsi >= float(thresh)
        reason = f"RSI(14) {rsi:.1f} >= {float(thresh):.1f}"
    elif cond == "rsi_below" and thresh is not None and rsi is not None:
        triggered = rsi <= float(thresh)
        reason = f"RSI(14) {rsi:.1f} <= {float(thresh):.1f}"
    elif cond == "macd_golden_cross":
        triggered = float(last["MACD"]) > float(last["MACD_SIGNAL"]) and float(prev["MACD"]) <= float(prev["MACD_SIGNAL"])
        reason = f"MACD crossed above Signal ({last['MACD']:.3f} > {last['MACD_SIGNAL']:.3f})"
    elif cond == "macd_death_cross":
        triggered = float(last["MACD"]) < float(last["MACD_SIGNAL"]) and float(prev["MACD"]) >= float(prev["MACD_SIGNAL"])
        reason = f"MACD crossed below Signal ({last['MACD']:.3f} < {last['MACD_SIGNAL']:.3f})"
    elif cond == "supertrend_bull":
        triggered = int(last["SUPERTREND_DIR"]) == 1
        reason = f"SuperTrend Bullish (stop {summary.get('supertrend')})"
    elif cond == "supertrend_bear":
        triggered = int(last["SUPERTREND_DIR"]) == -1
        reason = f"SuperTrend Bearish (res {summary.get('supertrend')})"
    elif cond == "bb_squeeze":
        triggered = bool(summary.get("bb_squeeze"))
        reason = "Bollinger Bands squeezed inside Keltner Channel"
    elif cond == "ema_cross_above":
        triggered = float(last["EMA20"]) > float(last["EMA50"]) and float(prev["EMA20"]) <= float(prev["EMA50"])
        reason = f"EMA20 ({last['EMA20']:.2f}) crossed above EMA50 ({last['EMA50']:.2f})"
    elif cond == "ema_cross_below":
        triggered = float(last["EMA20"]) < float(last["EMA50"]) and float(prev["EMA20"]) >= float(prev["EMA50"])
        reason = f"EMA20 ({last['EMA20']:.2f}) crossed below EMA50 ({last['EMA50']:.2f})"
    elif cond == "vol_ratio_above" and thresh is not None and vol_ratio is not None:
        triggered = vol_ratio >= float(thresh)
        reason = f"Volume Ratio {vol_ratio:.2f}x >= {float(thresh):.2f}x"
    elif cond == "td_a13_buy":
        triggered = int(last.get("TD_BUY_A13", 0) or 0) == 13
        reason = f"TD Aggressive 13 底部衰竭买点 (Close {close:.2f})"
    elif cond == "td_a13_sell":
        triggered = int(last.get("TD_SELL_A13", 0) or 0) == 13
        reason = f"TD Aggressive 13 顶部衰竭卖点 (Close {close:.2f})"
    elif cond == "td_13_buy":
        triggered = int(last.get("TD_BUY_CD", 0) or 0) == 13
        reason = f"TD 标准 Countdown 13 买入确认 (Close {close:.2f})"
    elif cond == "td_13_sell":
        triggered = int(last.get("TD_SELL_CD", 0) or 0) == 13
        reason = f"TD 标准 Countdown 13 卖出确认 (Close {close:.2f})"

    return triggered, reason, summary, df


def check_alerts(
    config_path: str | Path = "alerts.json",
    state_path: str | Path = "alert_state.json",
    force: bool = False,
    render_charts: bool = False,
    output_dir: str | Path = "outputs",
) -> dict[str, Any]:
    """Evaluate enabled alert rules with cooldown deduplication."""
    cfg = load_alerts_config(config_path)
    cooldown_sec = float(cfg.get("cooldown_minutes", 240)) * 60.0
    state_file = Path(state_path)
    state = _load_state(state_file)
    now = time.time()

    triggered_items: list[dict[str, Any]] = []
    skipped_cooldown = 0
    evaluated = 0

    for rule in cfg.get("rules", []):
        if not rule.get("enabled", True):
            continue
        evaluated += 1
        rid = str(rule.get("id") or f"{rule['symbol']}-{rule['condition']}")
        last_ts = float(state.get(rid, 0.0))
        if not force and (now - last_ts) < cooldown_sec:
            skipped_cooldown += 1
            continue

        hit, reason, summary, df = _evaluate_rule(rule)
        if hit:
            state[rid] = now
            chart_path = None
            if render_charts and df is not None and not df.empty:
                out_png = Path(output_dir) / f"alert_{rule['symbol'].upper()}_{rule['condition']}.png"
                chart_path = str(render_png_chart(df, rule["symbol"], out_png, interval=rule.get("interval", "1d")))
            triggered_items.append(
                {
                    "id": rid,
                    "symbol": rule["symbol"].upper(),
                    "interval": rule.get("interval", "1d"),
                    "condition": rule["condition"],
                    "reason": reason,
                    "note": rule.get("note", ""),
                    "close": summary.get("close"),
                    "change_pct": summary.get("change_pct"),
                    "score": summary.get("score"),
                    "rsi14": summary.get("rsi14"),
                    "chart_path": chart_path,
                }
            )

    _save_state(state_file, state)
    return {
        "checked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "evaluated": evaluated,
        "skipped_cooldown": skipped_cooldown,
        "triggered_count": len(triggered_items),
        "alerts": triggered_items,
    }


def format_alerts_markdown(report: dict[str, Any]) -> str:
    if report["triggered_count"] == 0:
        return f"NO_ALERTS_TRIGGERED (evaluated={report['evaluated']}, cooldown_skipped={report['skipped_cooldown']})"

    lines = [
        f"## US Stock Alert Report ({report['checked_at_utc']})",
        f"- Triggered: **{report['triggered_count']}** / Evaluated: {report['evaluated']}",
        "",
        "| Rule ID | Symbol | Interval | Trigger Reason | Close | Score | Note |",
        "| :--- | :--- | :--- | :--- | ---: | ---: | :--- |",
    ]
    chart_lines: list[str] = []
    for a in report["alerts"]:
        lines.append(
            f"| {a['id']} | {a['symbol']} | {a['interval']} | {a['reason']} | "
            f"{a.get('close')} ({a.get('change_pct'):+.2f}%) | {a.get('score'):+d} | {a.get('note', '')} |"
        )
        if a.get("chart_path"):
            chart_lines.append(f"- `{a['symbol']}` chart saved: `{a['chart_path']}`")
    if chart_lines:
        lines.append("")
        lines.extend(chart_lines)
    return "\n".join(lines)
