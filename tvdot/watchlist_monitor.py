"""One intraday watchlist scan for CLI and scheduled Dot runs."""

from __future__ import annotations

import json
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from tvdot.market_data import fetch_ohlcv_with_meta
from tvdot.screener import STRATEGIES, screen_bars, validate_screen_expr
from tvdot.watchlist import (
    ALL_GROUPS,
    DEFAULT_WATCHLIST_PATH,
    load_watchlist,
    normalize_moomoo_code,
)

INTERVALS = ("5m", "15m", "30m")
DEFAULT_STRATEGY = "volume_breakout"
DEFAULT_STATE_PATH = DEFAULT_WATCHLIST_PATH.with_name("watchlist_monitor.sqlite3")
NO_ALERTS = "NO_WATCHLIST_ALERTS"


def _record_alerts(
    state_path: Path,
    rule: str,
    rows: list[dict[str, Any]],
    now: float,
    cooldown_seconds: float,
    top: int,
) -> list[dict[str, Any]]:
    """Claim hits atomically across overlapping runs sharing the state file."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    alerts = []
    with closing(sqlite3.connect(state_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                rule TEXT, symbol TEXT, bar_end INTEGER, sent_at REAL,
                PRIMARY KEY (rule, symbol)
            )
        """)
        for row in rows:
            key = (rule, row["symbol"])
            bar_end = int(pd.Timestamp(row["bar_end_et"]).timestamp())
            previous = db.execute(
                "SELECT bar_end, sent_at FROM alerts WHERE rule = ? AND symbol = ?", key
            ).fetchone()
            if previous and (bar_end <= previous[0] or now - previous[1] < cooldown_seconds):
                continue
            db.execute(
                "INSERT INTO alerts VALUES (?, ?, ?, ?) "
                "ON CONFLICT(rule, symbol) DO UPDATE SET bar_end=excluded.bar_end, sent_at=excluded.sent_at",
                (*key, bar_end, now),
            )
            alerts.append(row)
            if len(alerts) == top:
                break
    return alerts


def monitor_watchlist(
    *,
    group: str = ALL_GROUPS,
    strategy: str = DEFAULT_STRATEGY,
    expr: str | None = None,
    interval: str = "15m",
    top: int = 10,
    cooldown_minutes: float = 60,
    preview: bool = False,
    store_path: Path = DEFAULT_WATCHLIST_PATH,
    state_path: Path = DEFAULT_STATE_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Scan the newest completed regular-session bars and return new hits."""
    import exchange_calendars as xcals

    group = group.strip() or ALL_GROUPS
    if group.upper() == ALL_GROUPS:
        group = ALL_GROUPS
    expr = (expr or "").strip() or None
    if strategy not in STRATEGIES or (strategy == "all" and not expr):
        raise ValueError("请指定有效筛选策略。使用 all 时需同时指定筛选表达式。")
    if expr:
        validate_screen_expr(expr)
    if interval not in INTERVALS:
        raise ValueError(f"盘中 K 线周期支持 {', '.join(INTERVALS)}。")
    if top < 1 or not math.isfinite(cooldown_minutes) or cooldown_minutes < 0:
        raise ValueError("top 须大于 0，cooldown_minutes 须是非负有限数。")

    timestamp = pd.Timestamp(now or datetime.now(timezone.utc)).tz_convert("UTC")
    calendar = xcals.get_calendar("XNYS")
    eastern = timestamp.tz_convert(calendar.tz)
    session = eastern.date().isoformat()
    duration = pd.Timedelta(minutes=int(interval[:-1]))
    report: dict[str, Any] = {
        "status": "market_closed",
        "checked_at_et": eastern.isoformat(),
        "group": group,
        "strategy": strategy,
        "expr": expr,
        "interval": interval,
        "preview": preview,
        "scanned": 0,
        "evaluated": 0,
        "matched": 0,
        "alerts": [],
        "skipped": {},
    }
    if not preview and not calendar.is_session(session):
        return report
    session = calendar.date_to_session(session, direction="previous")
    session_open = calendar.session_open(session)
    session_close = calendar.session_close(session)
    if not preview and not session_open <= timestamp < session_close:
        return report
    if timestamp < session_open + duration:
        if not preview:
            return {**report, "status": "awaiting_first_bar"}
        session = calendar.previous_session(session)
        session_open = calendar.session_open(session)
        session_close = calendar.session_close(session)

    groups = load_watchlist(store_path)["groups"]
    if group != ALL_GROUPS and group not in groups:
        raise ValueError(f"未知自选股分组：{group}")
    selected = groups.values() if group == ALL_GROUPS else [groups[group]]
    tickers: dict[str, None] = {}
    for entry in selected:
        for item in entry["items"]:
            symbol, _, _ = normalize_moomoo_code(
                item["raw_code"],
                market=item["market"],
                stock_type=None if item["stock_type"] == "UNKNOWN" else item["stock_type"],
            )
            if symbol:
                tickers[symbol] = None
    if not tickers:
        raise ValueError("自选分组没有美股或 ETF，请先同步 Moomoo 自选股或手动导入代码。")

    cutoff = min(timestamp, session_close)
    earliest_close = cutoff - max(2 * duration, pd.Timedelta(minutes=20))
    history = calendar.schedule.loc[(session - pd.Timedelta(days=65)):session]

    def scan(symbol: str) -> tuple[dict[str, Any] | None, str | None]:
        try:
            df, meta = fetch_ohlcv_with_meta(symbol, period="60d", interval=interval, usage="batch")
            if df.empty:
                return None, "无行情数据"
            starts = pd.to_datetime(df.index, utc=True)
            dates = starts.tz_convert(calendar.tz).normalize().tz_localize(None)
            opens = history["open"].reindex(dates).array
            closes = history["close"].reindex(dates).array
            ends = starts + duration
            valid = (starts >= opens) & (ends <= closes) & (ends <= cutoff)
            df = df.loc[valid]
            if len(df) < 25:
                return None, "已完成的 K 线不足"
            bar_start = starts[valid][-1]
            bar_end = bar_start + duration
            if bar_start < session_open or bar_end < earliest_close:
                return None, "缺少本交易日近期已收盘的 K 线"
            hit = screen_bars(df, symbol, strategy, expr)
            if hit is not None:
                hit["bar_end_et"] = bar_end.tz_convert(calendar.tz).isoformat()
                hit["source"] = meta.get("source_used")
            return hit, None
        except (ArithmeticError, ValueError) as exc:
            return None, str(exc)
        except Exception:
            return None, "行情获取或指标计算失败"

    matches: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for symbol, (hit, error) in zip(tickers, pool.map(scan, tickers)):
            if error is not None:
                report["skipped"][symbol] = error
            elif hit is not None:
                matches.append(hit)
    matches.sort(key=lambda row: (-row["score"], -(row.get("vol_ratio") or 0), row["symbol"]))
    state_rule = json.dumps([group, strategy, expr, interval], ensure_ascii=False)
    alerts = matches[:top] if preview else []
    if matches and not preview:
        alerts = _record_alerts(
            state_path, state_rule, matches, timestamp.timestamp(), cooldown_minutes * 60, top
        )
    evaluated = len(tickers) - len(report["skipped"])
    return {
        **report,
        "status": "ok" if evaluated else "data_unavailable",
        "scanned": len(tickers),
        "evaluated": evaluated,
        "matched": len(matches),
        "alerts": alerts,
    }


def format_watchlist_monitor(report: dict[str, Any]) -> str:
    if report["status"] == "data_unavailable":
        errors = "；".join(f"{symbol} {reason}" for symbol, reason in report["skipped"].items())
        return f"WATCHLIST_SCAN_FAILED 本轮自选股均未完成筛选。{errors}"
    if not report["alerts"]:
        return (
            f'{NO_ALERTS} (status={report["status"]}, evaluated={report["evaluated"]}, '
            f'matched={report["matched"]}, skipped={len(report["skipped"])})'
        )
    lines = [
        "## 自选股筛选预览" if report["preview"] else "## 美股盘中自选股提醒",
        f'- 分组 {report["group"]} · {report["interval"]} K 线 · 美东 {report["checked_at_et"]}',
        f'- 策略 `{report["strategy"]}`'
        + (f' · 条件 `{report["expr"]}`' if report["expr"] else ""),
        f'- 扫描 {report["scanned"]} 只 · 命中 {report["matched"]} 只 · 本次展示 {len(report["alerts"])} 只',
        "",
        "| 代码 | 收盘价 | 较上一根 | 评分 | RSI | 量比 | K 线收盘（美东） | 行情来源 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for row in report["alerts"]:
        lines.append(
            f'| {row["symbol"]} | {row["close"]:.2f} | {row["change_pct"]:+.2f}% | '
            f'{row["score"]:+d} | {row.get("rsi14") if row.get("rsi14") is not None else "—"} | '
            f'{row.get("vol_ratio") if row.get("vol_ratio") is not None else "—"} | '
            f'{row["bar_end_et"]} | {row["source"]} |'
        )
    if report["skipped"]:
        lines.append(f'\n本轮跳过 {len(report["skipped"])} 只。')
    return "\n".join(lines)
