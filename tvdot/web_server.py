"""Unified local TradingView-style Web Workstation & AI Agent server (FastAPI + SSE)."""

from __future__ import annotations

import asyncio
from contextlib import aclosing, asynccontextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
import pandas as pd
from pydantic import BaseModel

from tvdot import __version__
from tvdot.alerts import (
    SUPPORTED_CONDITIONS,
    add_alert_rule,
    check_alerts,
    format_alerts_markdown,
    init_alerts_config,
    load_alerts_config,
    remove_alert_rule,
)
from tvdot.analyze import analyze_symbol, format_analysis_markdown
from tvdot.backtest import BACKTEST_STRATEGIES, format_backtest_markdown, run_backtest
from tvdot.chat_store import (
    append_turn,
    clear_session,
    get_session,
    list_sessions,
    normalize_trading_date,
)
from tvdot.indicators import (
    compute_factor_agents,
    compute_indicators,
    compute_price_action,
    compute_signal_summary,
    compute_trade_scenario,
    extract_signal_events,
    sanitize_records,
)
from tvdot.local_agents import (
    LOCAL_AGENT_PROVIDERS,
    build_agent_prompt,
    detect_agent_binary,
    detect_all_local_agents,
    list_local_agent_models,
    stream_antigravity,
    stream_codex,
    test_local_agent,
)
from tvdot.market_data import (
    INTRADAY_INTERVALS,
    UNIVERSES,
    _fetch_alpaca_ohlcv,
    clear_ohlcv_cache,
    fetch_ohlcv,
    fetch_ohlcv_with_meta,
    get_data_source_settings,
    get_fundamentals,
)
from tvdot.moomoo_sync import (
    detect_moomoo_sdks,
    fetch_moomoo_watchlist,
    get_moomoo_settings,
    test_moomoo_connection,
)
from tvdot.screener import (
    STRATEGIES as SCREEN_STRATEGIES,
    format_screen_markdown,
    safe_eval_expr,
    screen_us_stocks,
)
from tvdot.watchlist import (
    get_watchlist_snapshot,
    import_manual_watchlist,
    save_synced_watchlist,
    set_active_group,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_UI_DIR = Path(__file__).resolve().parent / "web_ui"
ENV_PATH = PROJECT_ROOT / ".env"
ALERTS_PATH = PROJECT_ROOT / "alerts.json"
STATE_PATH = PROJECT_ROOT / "alert_state.json"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
CHAT_SESSIONS_PATH = OUTPUTS_DIR / "copilot_sessions.json"
WATCHLIST_PATH = OUTPUTS_DIR / "watchlists.json"
_ENV_UPDATE_LOCK = Lock()

if ENV_PATH.exists():
    load_dotenv(ENV_PATH)
else:
    load_dotenv()

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.5-flash",
    "anthropic": "claude-3-5-sonnet-latest",
    "antigravity": "",
    "codex": "",
}

TICKER_STOPWORDS = {
    "AI", "API", "LLM", "MCP", "SSE", "URL", "HTTP", "JSON", "CSV", "USD",
    "US", "ETF", "RSI", "MACD", "EMA", "SMA", "KDJ", "ADX", "ATR", "VWAP",
    "OBV", "BB", "KC", "UDF", "PE", "PB", "PS", "EPS", "GDP", "CPI", "PPI",
    "FED", "FOMC", "SEC", "THE", "AND", "FOR", "NOT", "YOU", "ARE", "WITH",
    "FROM", "WHAT", "HOW", "WHY", "BUY", "SELL", "HOLD", "LONG", "SHORT",
    "ALL", "ANY", "NEW", "TOP", "LOW", "HIGH", "DAY", "WEEK", "OPEN", "CLOSE",
    "MFI", "WILLR", "SUPERTREND", "ICHIMOKU", "DONCHIAN", "PIVOT", "PNG", "HTML",
    "VOL", "RATIO", "SCORE", "MAG7", "SEMIS", "ETFS", "MOOMOO", "OPEND",
    "WATCHLIST", "CSV",
}

_SCHEDULER_STATE: dict[str, Any] = {
    "enabled": False,
    "interval_minutes": 15,
    "last_run_utc": None,
    "recent_notifications": [],
}


def _send_desktop_notification(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        safe_title = title.replace('"', '\\"')
        safe_msg = message.replace('"', '\\"')
        script = f'display notification "{safe_msg}" with title "{safe_title}"'
        subprocess.Popen(
            ["osascript", "-e", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def _append_notifications(alerts: list[dict[str, Any]]) -> None:
    if not alerts:
        return
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    items = _SCHEDULER_STATE["recent_notifications"]
    for a in alerts:
        entry = {**a, "notified_at_utc": now_str}
        items.insert(0, entry)
        _send_desktop_notification(
            f"QuantDesk 预警: {a.get('symbol')}",
            f"{a.get('reason')} (现价 {a.get('close')})",
        )
    del items[50:]


async def _scheduler_loop() -> None:
    while True:
        await asyncio.sleep(30)
        if not _SCHEDULER_STATE["enabled"]:
            continue
        last_str = _SCHEDULER_STATE["last_run_utc"]
        interval_sec = max(1, int(_SCHEDULER_STATE["interval_minutes"])) * 60
        due = True
        if last_str:
            try:
                last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M:%S UTC").replace(
                    tzinfo=timezone.utc
                )
                elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
                due = elapsed >= interval_sec
            except Exception:
                due = True
        if not due:
            continue
        try:
            init_alerts_config(ALERTS_PATH)
            report = await asyncio.to_thread(
                check_alerts,
                ALERTS_PATH,
                STATE_PATH,
                False,
                False,
                OUTPUTS_DIR,
            )
            _SCHEDULER_STATE["last_run_utc"] = report.get("checked_at_utc")
            if report.get("alerts"):
                _append_notifications(report["alerts"])
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_alerts_config(ALERTS_PATH)
    task = asyncio.create_task(_scheduler_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="QuantDesk Pro · Local TradingView & AI Workbench",
    version=__version__,
    lifespan=lifespan,
)

WEB_UI_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(WEB_UI_DIR)), name="static")


@app.middleware("http")
async def revalidate_web_ui(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


def _clean_num(val: Any, digits: int = 4) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, digits)


def _format_chart_time(ts: pd.Timestamp, is_intraday: bool) -> int | str:
    if is_intraday:
        return int(ts.timestamp())
    return ts.strftime("%Y-%m-%d")


def _build_chart_payload(
    symbol: str,
    period: str,
    interval: str,
    prepost: bool = False,
    source: str | None = None,
) -> dict[str, Any]:
    sym = symbol.strip().upper()
    clean_interval = interval.strip().lower()
    df, meta = fetch_ohlcv_with_meta(
        sym,
        period=period,
        interval=clean_interval,
        prepost=prepost,
        source=source,
    )
    if df.empty:
        raise ValueError(f"未能获取 {sym} 的行情数据（请检查股票代码或网络）。")

    ind = compute_indicators(df)
    summary = compute_signal_summary(df, sym)
    fundamentals = get_fundamentals(sym)

    is_intraday = clean_interval in INTRADAY_INTERVALS
    dt_fmt = "%Y-%m-%d %H:%M" if is_intraday else "%Y-%m-%d"
    first_dt: str | None = None
    last_dt: str | None = None

    candles: list[dict[str, Any]] = []
    volumes: list[dict[str, Any]] = []
    seen_times: set[int | str] = set()

    overlay_cols = [
        "EMA9", "EMA20", "EMA50", "SMA20", "SMA50", "SMA200", "VWAP",
        "BB_UPPER", "BB_MID", "BB_LOWER",
        "KC_UPPER", "KC_LOWER",
        "DONCHIAN_UPPER", "DONCHIAN_LOWER",
        "ICHIMOKU_TENKAN", "ICHIMOKU_KIJUN", "ICHIMOKU_SENKOU_A", "ICHIMOKU_SENKOU_B",
    ]
    overlays: dict[str, list[dict[str, Any]]] = {col: [] for col in overlay_cols}
    overlays["SUPERTREND_BULL"] = []
    overlays["SUPERTREND_BEAR"] = []

    osc_cols = [
        "RSI", "MACD", "MACD_SIGNAL", "KDJ_K", "KDJ_D", "KDJ_J",
        "ADX", "PLUS_DI", "MINUS_DI", "ATR", "MFI", "WILLR", "OBV", "VOL_RATIO",
        "VOL_MA5", "VOL_MA10",
    ]
    oscillators: dict[str, list[dict[str, Any]]] = {col: [] for col in osc_cols}
    oscillators["MACD_HIST"] = []

    gmma_fast_cols = ["EMA3", "EMA5", "EMA8", "EMA10", "EMA12", "EMA15"]
    gmma_slow_cols = ["EMA30", "EMA35", "EMA40", "EMA45", "EMA50", "EMA60"]
    gmma_fast: dict[str, list[dict[str, Any]]] = {c: [] for c in gmma_fast_cols}
    gmma_slow: dict[str, list[dict[str, Any]]] = {c: [] for c in gmma_slow_cols}
    td_markers: list[dict[str, Any]] = []
    td_signals: list[dict[str, Any]] = []
    prev_st_dir: int | None = None

    for ts, row in ind.iterrows():
        t = _format_chart_time(ts, is_intraday)
        if t in seen_times:
            continue
        seen_times.add(t)

        o = _clean_num(row.get("Open"), 4)
        h = _clean_num(row.get("High"), 4)
        l = _clean_num(row.get("Low"), 4)
        c = _clean_num(row.get("Close"), 4)
        v = _clean_num(row.get("Volume"), 0) or 0
        if o is None or h is None or l is None or c is None:
            continue

        if first_dt is None:
            first_dt = ts.strftime(dt_fmt)
        last_dt = ts.strftime(dt_fmt)

        candles.append({"time": t, "open": o, "high": h, "low": l, "close": c})
        volumes.append(
            {
                "time": t,
                "value": v,
                "color": "rgba(16, 185, 129, 0.52)" if c >= o else "rgba(244, 63, 94, 0.52)",
            }
        )

        for col in overlay_cols:
            val = _clean_num(row.get(col), 4)
            if val is not None:
                overlays[col].append({"time": t, "value": val})

        for col in gmma_fast_cols:
            val = _clean_num(row.get(col), 4)
            if val is not None:
                gmma_fast[col].append({"time": t, "value": val})
        for col in gmma_slow_cols:
            val = _clean_num(row.get(col), 4)
            if val is not None:
                gmma_slow[col].append({"time": t, "value": val})

        st_val = _clean_num(row.get("SUPERTREND"), 4)
        st_dir = row.get("SUPERTREND_DIR")
        if st_val is not None and pd.notna(st_dir):
            cur_dir = int(st_dir)
            if cur_dir == 1:
                overlays["SUPERTREND_BULL"].append({"time": t, "value": st_val})
                overlays["SUPERTREND_BEAR"].append({"time": t})
            else:
                overlays["SUPERTREND_BULL"].append({"time": t})
                overlays["SUPERTREND_BEAR"].append({"time": t, "value": st_val})
            if prev_st_dir is not None and cur_dir != prev_st_dir:
                td_markers.append(
                    {
                        "time": t,
                        "position": "belowBar" if cur_dir == 1 else "aboveBar",
                        "color": "#10b981" if cur_dir == 1 else "#f43f5e",
                        "shape": "arrowUp" if cur_dir == 1 else "arrowDown",
                        "text": "ST+" if cur_dir == 1 else "ST-",
                    }
                )
            prev_st_dir = cur_dir
        else:
            overlays["SUPERTREND_BULL"].append({"time": t})
            overlays["SUPERTREND_BEAR"].append({"time": t})

        bar_idx = len(candles) - 1
        td_b = int(row.get("TD_BUY_SETUP", 0) or 0)
        td_s = int(row.get("TD_SELL_SETUP", 0) or 0)
        td_ba13 = int(row.get("TD_BUY_A13", 0) or 0)
        td_sa13 = int(row.get("TD_SELL_A13", 0) or 0)
        td_bcd = int(row.get("TD_BUY_CD", 0) or 0)
        td_scd = int(row.get("TD_SELL_CD", 0) or 0)

        if td_ba13 == 13:
            td_signals.append({"time": t, "bar_idx": bar_idx, "kind": "A13_BUY", "label": "A13", "bias": "bull", "price": l})
        if td_sa13 == 13:
            td_signals.append({"time": t, "bar_idx": bar_idx, "kind": "A13_SELL", "label": "A13", "bias": "bear", "price": h})
        if td_bcd == 13:
            td_signals.append({"time": t, "bar_idx": bar_idx, "kind": "CD13_BUY", "label": "13", "bias": "bull", "price": l})
        if td_scd == 13:
            td_signals.append({"time": t, "bar_idx": bar_idx, "kind": "CD13_SELL", "label": "13", "bias": "bear", "price": h})
        if td_b == 9:
            td_signals.append({"time": t, "bar_idx": bar_idx, "kind": "TD9_BUY", "label": "9", "bias": "bull", "price": l})
            td_markers.append(
                {
                    "time": t,
                    "position": "belowBar",
                    "color": "rgba(127, 142, 163, 0.75)",
                    "shape": "circle",
                    "text": "9",
                }
            )
        if td_s == 9:
            td_signals.append({"time": t, "bar_idx": bar_idx, "kind": "TD9_SELL", "label": "9", "bias": "bear", "price": h})
            td_markers.append(
                {
                    "time": t,
                    "position": "aboveBar",
                    "color": "rgba(127, 142, 163, 0.75)",
                    "shape": "circle",
                    "text": "9",
                }
            )

        for col in osc_cols:
            val = _clean_num(row.get(col), 4)
            if val is not None:
                oscillators[col].append({"time": t, "value": val})
            else:
                oscillators[col].append({"time": t})

        hist_val = _clean_num(row.get("MACD_HIST"), 4)
        if hist_val is not None:
            oscillators["MACD_HIST"].append(
                {
                    "time": t,
                    "value": hist_val,
                    "color": "rgba(16, 185, 129, 0.72)" if hist_val >= 0 else "rgba(244, 63, 94, 0.72)",
                }
            )
        else:
            oscillators["MACD_HIST"].append({"time": t})

    price_action = compute_price_action(df)
    scenario = compute_trade_scenario(ind, summary, price_action)
    events = extract_signal_events(ind, is_intraday)

    tail = ind.tail(30).copy()
    tail.insert(0, "Timestamp", tail.index.strftime("%Y-%m-%d %H:%M" if is_intraday else "%Y-%m-%d"))
    matrix_cols = [
        "Timestamp", "Open", "High", "Low", "Close", "Volume",
        "EMA20", "EMA50", "SMA200", "VWAP", "RSI", "MACD", "MACD_SIGNAL",
        "KDJ_J", "ADX", "ATR", "SUPERTREND", "TD_BUY_A13", "TD_SELL_A13",
        "TD_BUY_CD", "TD_SELL_CD", "BB_SQUEEZE", "VOL_RATIO",
    ]
    avail_cols = [col for col in matrix_cols if col in tail.columns]
    matrix = sanitize_records(tail[avail_cols].iloc[::-1].to_dict(orient="records"))

    return {
        "symbol": sym,
        "period": period,
        "effective_period": meta.get("effective_period", period),
        "clamped": bool(meta.get("clamped", False)),
        "source_used": meta.get("source_used", "yfinance"),
        "feed": meta.get("feed", "yahoo"),
        "fallback_reason": meta.get("fallback_reason"),
        "actual_start": first_dt,
        "actual_end": last_dt,
        "bar_count": len(candles),
        "interval": clean_interval,
        "prepost": bool(prepost),
        "is_intraday": is_intraday,
        "candles": candles,
        "volumes": volumes,
        "overlays": overlays,
        "gmma": {"fast": gmma_fast, "slow": gmma_slow},
        "td_markers": td_markers[-80:],
        "td_signals": td_signals,
        "oscillators": oscillators,
        "price_action": sanitize_records([price_action])[0],
        "scenario": sanitize_records([scenario])[0],
        "events": sanitize_records(events),
        "matrix": matrix,
        "summary": sanitize_records([summary])[0],
        "pivots": sanitize_records([summary.get("pivots", {})])[0],
        "fundamentals": sanitize_records([fundamentals])[0],
    }


@app.get("/", include_in_schema=False)
def serve_index():
    try:
        html = (WEB_UI_DIR / "index.html").read_text(encoding="utf-8")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Web UI not found")
    for filename in ("styles.css", "app.js"):
        try:
            version = (WEB_UI_DIR / filename).stat().st_mtime_ns
        except FileNotFoundError:
            continue
        url = f"/static/{filename}"
        html = html.replace(url, f"{url}?v={version}")
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/api/chart-data")
async def api_chart_data(
    symbol: str = Query("NVDA"),
    period: str = Query("6mo"),
    interval: str = Query("1d"),
    prepost: bool = Query(False),
    source: str | None = Query(None),
):
    try:
        payload = await asyncio.to_thread(_build_chart_payload, symbol, period, interval, prepost, source)
        return JSONResponse(content=payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"加载图表失败: {exc}")


@app.get("/api/analyze")
async def api_analyze(
    symbol: str = Query("NVDA"),
    timeframes: str = Query("1wk,1d,1h"),
):
    tfs = [x.strip() for x in timeframes.split(",") if x.strip()]
    try:
        report = await asyncio.to_thread(analyze_symbol, symbol, tfs, False, OUTPUTS_DIR)
        return JSONResponse(content=sanitize_records([report])[0])
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"多周期分析失败: {exc}")


def _serialize_mini_chart(df: pd.DataFrame, interval: str, summary: dict[str, Any]) -> dict[str, Any]:
    if df is None or df.empty:
        return {"interval": interval, "candles": [], "ema20": [], "line2": [], "summary": summary}

    ind = compute_indicators(df).tail(70)
    is_intraday = interval in INTRADAY_INTERVALS
    candles: list[dict[str, Any]] = []
    ema20: list[dict[str, Any]] = []
    line2: list[dict[str, Any]] = []
    line2_col = "SMA200" if interval in {"1d", "4h"} else "VWAP"
    seen: set[int | str] = set()

    for ts, row in ind.iterrows():
        t = _format_chart_time(ts, is_intraday)
        if t in seen:
            continue
        seen.add(t)
        o = _clean_num(row.get("Open"), 3)
        h = _clean_num(row.get("High"), 3)
        l = _clean_num(row.get("Low"), 3)
        c = _clean_num(row.get("Close"), 3)
        if o is None or h is None or l is None or c is None:
            continue
        candles.append({"time": t, "open": o, "high": h, "low": l, "close": c})
        e20 = _clean_num(row.get("EMA20"), 3)
        if e20 is not None:
            ema20.append({"time": t, "value": e20})
        l2 = _clean_num(row.get(line2_col), 3)
        if l2 is not None:
            line2.append({"time": t, "value": l2})

    return {
        "interval": interval,
        "line2_label": line2_col,
        "candles": candles,
        "ema20": ema20,
        "line2": line2,
        "summary": sanitize_records([summary])[0],
    }


def _build_terminal_brief(
    symbol: str,
    interval: str = "1d",
    prepost: bool = False,
    source: str | None = None,
) -> dict[str, Any]:
    sym = symbol.strip().upper()
    tf_specs = [("1d", "1y"), ("4h", "3mo"), ("1h", "60d"), ("15m", "14d")]
    tf_dfs: dict[str, pd.DataFrame] = {}
    tf_summaries: dict[str, dict[str, Any]] = {}

    for tf, per in tf_specs:
        try:
            df, _ = fetch_ohlcv_with_meta(sym, period=per, interval=tf, prepost=prepost, source=source)
            if not df.empty:
                tf_dfs[tf] = df
                tf_summaries[tf] = compute_signal_summary(df, sym)
        except Exception:
            continue

    if not tf_dfs:
        raise ValueError(f"未能获取 {sym} 的多周期行情数据。")

    active_tf = interval.strip().lower()
    if active_tf == "1w":
        active_tf = "1wk"
    primary_tf = active_tf if active_tf in tf_dfs else ("1d" if "1d" in tf_dfs else next(iter(tf_dfs)))
    primary_df = tf_dfs[primary_tf]
    primary_ind = compute_indicators(primary_df)
    primary_sum = tf_summaries[primary_tf]
    pa = compute_price_action(primary_df)
    scenario = compute_trade_scenario(primary_ind, primary_sum, pa)
    factor_agents = compute_factor_agents(primary_ind, tf_summaries, pa)

    d1 = tf_summaries.get("1d") or primary_sum
    h4 = tf_summaries.get("4h") or {}
    h1 = tf_summaries.get("1h") or {}
    m15 = tf_summaries.get("15m") or {}
    close = d1.get("close") or primary_sum.get("close")
    l60 = pa.get("l60") or close
    h60 = pa.get("h60") or close
    pct_pos = int(round((float(close) - float(l60)) / max(float(h60) - float(l60), 1e-6) * 100)) if close else 50
    dem = pa.get("demand_zone") or {}
    sup = pa.get("supply_zone") or {}

    narrative = (
        f"大周期 1D 200MA {d1.get('sma200') or '-'} (现价{'上方' if d1.get('sma200') and close > d1['sma200'] else '下方'})；"
        f"4H EMA20 {h4.get('ema20') or '-'} ({h4.get('trend') or '-'})；"
        f"近 60 Bar 区间 {l60}–{h60} (位阶 {pct_pos}%)；"
        f"下方需求区 {dem.get('low', '-')}–{dem.get('high', '-')}，上方供给压力 {sup.get('low', '-')}–{sup.get('high', '-')}；"
        f"1H 评分 {h1.get('score', '-')}，15M EMA20 {m15.get('ema20') or '-'}，ATR(14) {primary_sum.get('atr14') or '-'}。"
    )

    macro_tf = "4h" if "4h" in tf_dfs else ("1d" if "1d" in tf_dfs else primary_tf)
    micro_tf = "15m" if "15m" in tf_dfs else ("1h" if "1h" in tf_dfs else primary_tf)

    return {
        "symbol": sym,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "narrative": narrative,
        "scenario": sanitize_records([scenario])[0],
        "model_mode": _format_model_badge(_llm_settings()),
        "factor_agents": sanitize_records(factor_agents),
        "key_levels_strip": {
            "sma200_1d": d1.get("sma200"),
            "ema20_1d": d1.get("ema20"),
            "ema20_4h": h4.get("ema20"),
            "ema20_1h": h1.get("ema20"),
            "ema20_15m": m15.get("ema20"),
            "atr14": primary_sum.get("atr14"),
            "vwap": primary_sum.get("vwap"),
        },
        "tf_summaries": sanitize_records([tf_summaries])[0],
        "mini_charts": {
            "macro": _serialize_mini_chart(tf_dfs[macro_tf], macro_tf, tf_summaries[macro_tf]),
            "micro": _serialize_mini_chart(tf_dfs[micro_tf], micro_tf, tf_summaries[micro_tf]),
        },
    }


@app.get("/api/terminal-brief")
async def api_terminal_brief(
    symbol: str = Query("NVDA"),
    interval: str = Query("1d"),
    prepost: bool = Query(False),
    source: str | None = Query(None),
):
    try:
        payload = await asyncio.to_thread(_build_terminal_brief, symbol, interval, prepost, source)
        return JSONResponse(content=payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"终端研判生成失败: {exc}")


@app.get("/api/screen")
async def api_screen(
    universe: str = Query("us_top50"),
    strategy: str = Query("all"),
    expr: str = Query(""),
    symbols: str = Query(""),
    top: int = Query(30, ge=1, le=100),
):
    clean_expr = expr.strip() or None
    if clean_expr:
        dummy_env = {
            k: 1.0
            for k in (
                "CLOSE", "OPEN", "HIGH", "LOW", "VOLUME", "CHANGE_PCT", "SCORE",
                "RSI", "MFI", "WILLR", "MACD", "MACD_SIGNAL", "MACD_HIST",
                "KDJ_K", "KDJ_D", "KDJ_J", "ADX", "ATR", "EMA9", "EMA20",
                "EMA50", "SMA200", "VWAP", "BB_UPPER", "BB_LOWER", "BB_POS",
                "BB_SQUEEZE", "SUPERTREND", "SUPERTREND_DIR", "VOL_RATIO",
            )
        }
        try:
            safe_eval_expr(clean_expr, dummy_env)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"筛选表达式无效: {exc}")

    if strategy not in SCREEN_STRATEGIES:
        raise HTTPException(status_code=400, detail=f"未知选股策略: {strategy}")
    raw_universe = universe.strip()
    is_watchlist = raw_universe.lower() == "watchlist" or raw_universe.lower().startswith(
        "watchlist:"
    )
    if not symbols.strip() and not is_watchlist and universe not in UNIVERSES:
        raise HTTPException(status_code=400, detail=f"未知股票池: {universe}")

    try:
        payload = await asyncio.to_thread(
            screen_us_stocks,
            universe=universe,
            symbols=symbols.strip() or None,
            strategy=strategy,
            expr=clean_expr,
            period="1y",
            interval="1d",
            top=top,
            source="yfinance",
        )
        return JSONResponse(content=sanitize_records([payload])[0])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"选股扫描失败: {exc}")


class BacktestRequest(BaseModel):
    symbol: str = "NVDA"
    strategy: str = "supertrend"
    period: str = "2y"
    interval: str = "1d"
    cash: float = 10000.0
    commission: float = 0.001
    optimize: bool = False


@app.post("/api/backtest")
async def api_backtest(req: BacktestRequest):
    if req.strategy not in BACKTEST_STRATEGIES:
        raise HTTPException(status_code=400, detail=f"不支持的回测策略: {req.strategy}")
    try:
        res = await asyncio.to_thread(
            run_backtest,
            symbol=req.symbol,
            strategy=req.strategy,
            period=req.period,
            interval=req.interval,
            cash=req.cash,
            commission=req.commission,
            optimize=req.optimize,
            output_dir=OUTPUTS_DIR,
            include_series=True,
        )
        return JSONResponse(content=sanitize_records([res])[0])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"回测运行失败: {exc}")


class AlertRuleCreate(BaseModel):
    symbol: str
    condition: str
    threshold: float | None = None
    interval: str = "1d"
    note: str = ""
    id: str | None = None


class AlertCheckRequest(BaseModel):
    force: bool = False


class SchedulerUpdateRequest(BaseModel):
    enabled: bool
    interval_minutes: int = 15


@app.get("/api/alerts")
async def api_alerts_list():
    init_alerts_config(ALERTS_PATH)
    cfg = await asyncio.to_thread(load_alerts_config, ALERTS_PATH)
    return {
        "config": cfg,
        "scheduler": {
            "enabled": _SCHEDULER_STATE["enabled"],
            "interval_minutes": _SCHEDULER_STATE["interval_minutes"],
            "last_run_utc": _SCHEDULER_STATE["last_run_utc"],
        },
        "notifications": _SCHEDULER_STATE["recent_notifications"],
        "supported_conditions": sorted(SUPPORTED_CONDITIONS),
    }


@app.post("/api/alerts")
async def api_alerts_add(req: AlertRuleCreate):
    try:
        rule = await asyncio.to_thread(
            add_alert_rule,
            ALERTS_PATH,
            req.symbol,
            req.condition,
            req.threshold,
            req.interval,
            req.note,
            req.id,
        )
        return {"rule": rule}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/alerts/{rule_id}")
async def api_alerts_delete(rule_id: str):
    init_alerts_config(ALERTS_PATH)
    ok = await asyncio.to_thread(remove_alert_rule, ALERTS_PATH, rule_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"未找到规则: {rule_id}")
    return {"deleted": rule_id}


@app.post("/api/alerts/check")
async def api_alerts_check(req: AlertCheckRequest):
    init_alerts_config(ALERTS_PATH)
    report = await asyncio.to_thread(
        check_alerts,
        ALERTS_PATH,
        STATE_PATH,
        req.force,
        False,
        OUTPUTS_DIR,
    )
    _SCHEDULER_STATE["last_run_utc"] = report.get("checked_at_utc")
    if report.get("alerts"):
        _append_notifications(report["alerts"])
    return JSONResponse(content=sanitize_records([report])[0])


@app.post("/api/alerts/scheduler")
async def api_alerts_scheduler(req: SchedulerUpdateRequest):
    _SCHEDULER_STATE["enabled"] = bool(req.enabled)
    _SCHEDULER_STATE["interval_minutes"] = max(1, min(1440, int(req.interval_minutes)))
    return {
        "enabled": _SCHEDULER_STATE["enabled"],
        "interval_minutes": _SCHEDULER_STATE["interval_minutes"],
        "last_run_utc": _SCHEDULER_STATE["last_run_utc"],
    }


@app.post("/api/alerts/notifications/clear")
async def api_alerts_notifications_clear():
    _SCHEDULER_STATE["recent_notifications"].clear()
    return {"cleared": True}


def _llm_settings() -> dict[str, Any]:
    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower() or "openai"
    return _resolve_llm_settings(
        provider=provider,
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        base_url=os.getenv("LLM_BASE_URL", "").strip(),
        model=os.getenv("LLM_MODEL", "").strip(),
        cli_path=os.getenv("LLM_CLI_PATH", "").strip(),
        effort=os.getenv("LLM_EFFORT", "").strip().lower() or "medium",
        attach_chart=os.getenv("LLM_ATTACH_CHART", "").strip().lower() in {"true", "1"},
    )


def _resolve_llm_settings(
    *, provider: str, api_key: str, base_url: str, model: str, cli_path: str, effort: str, attach_chart: bool
) -> dict[str, Any]:
    if provider == "gemini" and not base_url:
        base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
    is_local_agent = provider in LOCAL_AGENT_PROVIDERS
    resolved_cli_path = detect_agent_binary(provider, cli_path) if is_local_agent else ""
    return {
        "provider": provider,
        "api_key": api_key,
        "base_url": base_url,
        "model": model or DEFAULT_MODELS.get(provider, "gpt-4o-mini"),
        "cli_path": cli_path,
        "resolved_cli_path": resolved_cli_path,
        "cli_available": bool(resolved_cli_path),
        "effort": "" if provider == "antigravity" else effort,
        "attach_chart": attach_chart,
        "is_local_agent": is_local_agent,
    }


def _is_llm_ready(cfg: dict[str, Any]) -> bool:
    return bool(cfg["cli_available"] if cfg["provider"] in LOCAL_AGENT_PROVIDERS else cfg["api_key"])


def _format_model_badge(cfg: dict[str, Any]) -> str:
    if not _is_llm_ready(cfg):
        return "deterministic (离线)"
    provider, model = cfg["provider"], cfg["model"]
    if provider == "codex" and (effort := cfg.get("effort")):
        return f"Codex · {model} ({effort})" if model else f"Codex (CLI · {effort})"
    if provider in LOCAL_AGENT_PROVIDERS:
        name = "Antigravity" if provider == "antigravity" else "Codex"
        return f"{name} · {model}" if model else f"{name} (CLI)"
    return f"{provider} · {model}"


def _persist_env_updates(updates: dict[str, str]) -> None:
    entries = {}
    for key, value in updates.items():
        if any(char in value for char in "\r\n\0"):
            raise HTTPException(422, "配置字段须为单行文本。")
        if value.startswith(("'", '"')) or " #" in value or "\t#" in value:
            value = "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
        entries[key] = f"{key}={value}".encode()

    with _ENV_UPDATE_LOCK:
        path = ENV_PATH.resolve()
        lines = path.read_bytes().splitlines(keepends=True) if path.exists() else []
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        newline = b"\r\n" if lines and lines[0].endswith(b"\r\n") else b"\n"
        seen = set()
        for i, line in enumerate(lines):
            key, separator, _ = line.partition(b"=")
            key = key.strip().removeprefix(b"export ").strip().decode("utf-8", errors="replace")
            if separator and key in entries:
                ending = line[len(line.rstrip(b"\r\n")):]
                lines[i] = entries[key] + ending
                seen.add(key)
        missing = entries.keys() - seen
        if missing and lines and not lines[-1].endswith((b"\r", b"\n")):
            lines.append(newline)
        lines.extend(entry + newline for key, entry in entries.items() if key in missing)

        with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            try:
                temp.writelines(lines)
                temp.close()
                temp_path.chmod(mode)
                temp_path.replace(path)
            finally:
                temp_path.unlink(missing_ok=True)
        os.environ.update(updates)


class LLMConfigUpdate(BaseModel):
    provider: str = "openai"
    api_key: str | None = None
    base_url: str = ""
    model: str = ""
    cli_path: str = ""
    effort: str = "medium"
    attach_chart: bool = False
    clear_api_key: bool = False


def _llm_form_values(payload: LLMConfigUpdate) -> dict[str, Any]:
    provider = payload.provider.strip().lower()
    api_key = (payload.api_key or "").strip() or os.getenv("LLM_API_KEY", "").strip()
    return {
        "provider": provider if provider in DEFAULT_MODELS else "openai",
        "api_key": "" if payload.clear_api_key else api_key,
        "base_url": payload.base_url.strip(),
        "model": payload.model.strip(),
        "cli_path": payload.cli_path.strip(),
        "effort": payload.effort.strip().lower() or "medium",
        "attach_chart": payload.attach_chart,
    }


@app.get("/api/llm/config")
def api_llm_get():
    cfg = _llm_settings()
    return {
        **{key: value for key, value in cfg.items() if key != "api_key"},
        "api_key_configured": bool(cfg["api_key"]),
        "ready": _is_llm_ready(cfg),
        "display_label": _format_model_badge(cfg),
        "detected_agents": detect_all_local_agents(cfg["provider"], cfg["cli_path"]),
    }


@app.post("/api/llm/config")
def api_llm_post(payload: LLMConfigUpdate):
    values = _llm_form_values(payload)
    if payload.clear_api_key and (
        values["provider"] in LOCAL_AGENT_PROVIDERS
        or os.getenv("LLM_PROVIDER", "").strip().lower() in LOCAL_AGENT_PROVIDERS
    ):
        values.update(provider="openai", model="", base_url="")

    updates = {
        "LLM_PROVIDER": values["provider"],
        "LLM_API_KEY": values["api_key"],
        "LLM_BASE_URL": values["base_url"],
        "LLM_MODEL": values["model"],
        "LLM_CLI_PATH": values["cli_path"],
        "LLM_EFFORT": "" if values["provider"] == "antigravity" else values["effort"],
        "LLM_ATTACH_CHART": str(values["attach_chart"]).lower(),
    }
    _persist_env_updates(updates)
    return api_llm_get()


@app.get("/api/llm/models")
async def api_llm_models(
    provider: str = Query("antigravity"),
    cli_path: str = Query(""),
    refresh: bool = Query(False),
):
    prov = provider.strip().lower()
    if prov in LOCAL_AGENT_PROVIDERS:
        return await list_local_agent_models(prov, cli_path.strip(), refresh=refresh)
    return {
        "provider": prov,
        "available": True,
        "binary": "",
        "default_model": DEFAULT_MODELS.get(prov, ""),
        "models": [],
        "source": "static",
        "cached": False,
        "error": "",
    }


class DataSourceConfigUpdate(BaseModel):
    source: str = "auto"
    alpaca_api_key: str | None = None
    alpaca_api_secret: str | None = None
    alpaca_feed: str = "iex"
    clear_alpaca_keys: bool = False


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]}"


@app.get("/api/data-source/config")
def api_data_source_get():
    cfg = get_data_source_settings()
    configured = bool(cfg["alpaca_api_key"] and cfg["alpaca_api_secret"])
    return {
        "source": cfg["source"],
        "alpaca_configured": configured,
        "alpaca_feed": cfg["alpaca_feed"],
        "alpaca_key_preview": _mask_key(cfg["alpaca_api_key"]),
    }


@app.post("/api/data-source/config")
def api_data_source_post(payload: DataSourceConfigUpdate):
    source = payload.source.strip().lower() or "auto"
    if source not in {"auto", "alpaca", "yfinance"}:
        source = "auto"

    feed = payload.alpaca_feed.strip().lower() or "iex"
    if feed not in {"iex", "sip"}:
        feed = "iex"

    existing_key = os.getenv("ALPACA_API_KEY", "").strip()
    existing_secret = os.getenv("ALPACA_API_SECRET", "").strip()
    if payload.clear_alpaca_keys:
        new_key = ""
        new_secret = ""
    else:
        new_key = payload.alpaca_api_key.strip() if payload.alpaca_api_key and payload.alpaca_api_key.strip() else existing_key
        new_secret = payload.alpaca_api_secret.strip() if payload.alpaca_api_secret and payload.alpaca_api_secret.strip() else existing_secret

    updates = {
        "DATA_SOURCE": source,
        "ALPACA_API_KEY": new_key,
        "ALPACA_API_SECRET": new_secret,
        "ALPACA_DATA_FEED": feed,
    }
    _persist_env_updates(updates)
    clear_ohlcv_cache()
    return api_data_source_get()


class DataSourceTestRequest(BaseModel):
    alpaca_api_key: str | None = None
    alpaca_api_secret: str | None = None
    alpaca_feed: str | None = None


@app.post("/api/data-source/test")
async def api_data_source_test(payload: DataSourceTestRequest | None = None):
    cfg = get_data_source_settings()
    eff_key = (
        payload.alpaca_api_key.strip()
        if payload and payload.alpaca_api_key and payload.alpaca_api_key.strip()
        else cfg["alpaca_api_key"]
    )
    eff_secret = (
        payload.alpaca_api_secret.strip()
        if payload and payload.alpaca_api_secret and payload.alpaca_api_secret.strip()
        else cfg["alpaca_api_secret"]
    )
    eff_feed = (
        payload.alpaca_feed.strip().lower()
        if payload and payload.alpaca_feed and payload.alpaca_feed.strip()
        else cfg["alpaca_feed"]
    )
    if not (eff_key and eff_secret):
        return {"ok": False, "error": "请先填写 Alpaca API Key 和 Secret。"}
    try:
        df = await asyncio.to_thread(
            _fetch_alpaca_ohlcv,
            "SPY",
            "3mo",
            "15m",
            False,
            eff_key,
            eff_secret,
            eff_feed,
        )
        if df.empty:
            return {"ok": False, "error": "连接成功但未返回 SPY 15m 数据。"}
        return {
            "ok": True,
            "bars": len(df),
            "start": str(df.index[0])[:16],
            "end": str(df.index[-1])[:16],
            "feed": eff_feed,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class MoomooConfigUpdate(BaseModel):
    host: str = "127.0.0.1"
    port: int = 11111
    sdk: str = "moomoo"
    groups: str = ""
    us_only: bool = True
    equities_only: bool = True


class MoomooTestRequest(BaseModel):
    host: str | None = None
    port: int | None = None
    sdk: str | None = None


class WatchlistSyncRequest(BaseModel):
    groups: list[str] | None = None
    us_only: bool | None = None
    equities_only: bool | None = None
    replace: bool = True


class WatchlistImportRequest(BaseModel):
    group_name: str = ""
    text: str
    replace: bool = False


class WatchlistActiveGroupRequest(BaseModel):
    group_name: str


def _moomoo_config_payload() -> dict[str, Any]:
    settings = get_moomoo_settings()
    return {**settings, "sdk_installed": detect_moomoo_sdks()}


@app.get("/api/moomoo/config")
def api_moomoo_get():
    return _moomoo_config_payload()


@app.post("/api/moomoo/config")
def api_moomoo_post(payload: MoomooConfigUpdate):
    host = payload.host.strip() or "127.0.0.1"
    if not 1 <= int(payload.port) <= 65535:
        raise HTTPException(status_code=400, detail="OpenD 端口须为 1..65535 的整数。")
    sdk = payload.sdk.strip().lower() or "moomoo"
    if sdk not in {"moomoo", "auto", "futu"}:
        raise HTTPException(status_code=400, detail="MOOMOO_SDK 仅支持 moomoo / auto / futu。")
    groups = ",".join(
        item.strip() for item in payload.groups.split(",") if item.strip()
    )
    _persist_env_updates(
        {
            "MOOMOO_HOST": host,
            "MOOMOO_PORT": str(int(payload.port)),
            "MOOMOO_SDK": sdk,
            "MOOMOO_GROUPS": groups,
            "MOOMOO_US_ONLY": str(bool(payload.us_only)).lower(),
            "MOOMOO_EQUITIES_ONLY": str(bool(payload.equities_only)).lower(),
        }
    )
    return _moomoo_config_payload()


@app.post("/api/moomoo/test")
async def api_moomoo_test(payload: MoomooTestRequest | None = None):
    port = payload.port if payload else None
    if port is not None and not 1 <= int(port) <= 65535:
        raise HTTPException(status_code=400, detail="OpenD 端口须为 1..65535 的整数。")
    sdk = payload.sdk if payload else None
    if sdk is not None and sdk.strip().lower() not in {"moomoo", "auto", "futu"}:
        raise HTTPException(status_code=400, detail="MOOMOO_SDK 仅支持 moomoo / auto / futu。")
    return await asyncio.to_thread(
        test_moomoo_connection,
        host=payload.host if payload else None,
        port=port,
        sdk=sdk,
    )


@app.get("/api/watchlist")
async def api_watchlist_get(group: str | None = Query(None)):
    return await asyncio.to_thread(get_watchlist_snapshot, WATCHLIST_PATH, group)


@app.post("/api/watchlist/sync")
async def api_watchlist_sync(payload: WatchlistSyncRequest | None = None):
    req = payload or WatchlistSyncRequest()
    settings = get_moomoo_settings()
    groups = req.groups if req.groups else settings["groups"]
    us_only = req.us_only if req.us_only is not None else settings["us_only"]
    equities_only = (
        req.equities_only if req.equities_only is not None else settings["equities_only"]
    )
    try:
        fetched = await asyncio.to_thread(
            fetch_moomoo_watchlist,
            groups=groups,
            us_only=us_only,
            equities_only=equities_only,
        )
    except (ConnectionError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    saved = await asyncio.to_thread(
        save_synced_watchlist,
        fetched["groups"],
        sync_meta={
            "source": fetched.get("source", ""),
            "host": fetched.get("host", ""),
            "port": fetched.get("port", 0),
            "synced_at_utc": fetched.get("synced_at_utc", ""),
            "skipped": fetched.get("skipped", {}),
            "warnings": fetched.get("warnings", []),
        },
        replace=req.replace,
        store_path=WATCHLIST_PATH,
    )
    snapshot = await asyncio.to_thread(get_watchlist_snapshot, WATCHLIST_PATH)
    return {"snapshot": snapshot, "sync": saved["last_sync"]}


@app.post("/api/watchlist/import")
async def api_watchlist_import(payload: WatchlistImportRequest):
    if not payload.text.strip():
        raise HTTPException(status_code=400, detail="请粘贴至少一个股票代码或 CSV 内容。")
    await asyncio.to_thread(
        import_manual_watchlist,
        payload.group_name,
        payload.text,
        replace=payload.replace,
        store_path=WATCHLIST_PATH,
    )
    return await asyncio.to_thread(get_watchlist_snapshot, WATCHLIST_PATH)


@app.post("/api/watchlist/active-group")
async def api_watchlist_active_group(payload: WatchlistActiveGroupRequest):
    try:
        await asyncio.to_thread(set_active_group, payload.group_name, WATCHLIST_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await asyncio.to_thread(get_watchlist_snapshot, WATCHLIST_PATH)


class AgentChatRequest(BaseModel):
    message: str
    history: list[dict[str, str]] = []
    symbol: str = "NVDA"
    period: str = "6mo"
    interval: str = "1d"
    trading_date: str | None = None


def _validated_trading_date(trading_date: str | None) -> str:
    try:
        return normalize_trading_date(trading_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/agent/sessions")
async def api_agent_sessions_list():
    return await asyncio.to_thread(list_sessions, CHAT_SESSIONS_PATH)


@app.get("/api/agent/sessions/{trading_date}")
async def api_agent_session_detail(trading_date: str):
    active_date = _validated_trading_date(trading_date)
    return await asyncio.to_thread(get_session, CHAT_SESSIONS_PATH, active_date)


@app.delete("/api/agent/sessions/{trading_date}")
async def api_agent_session_delete(trading_date: str):
    active_date = _validated_trading_date(trading_date)
    await asyncio.to_thread(clear_session, CHAT_SESSIONS_PATH, active_date)
    return {"cleared": True, "trading_date": active_date}



def _extract_tickers(text: str, active_symbol: str) -> list[str]:
    candidates = re.findall(r"\b[A-Z]{2,6}(?:-[A-Z]{2,4})?\b", text.upper())
    found: list[str] = []
    for c in candidates:
        if c not in TICKER_STOPWORDS and c not in found:
            found.append(c)
    active = active_symbol.strip().upper()
    if not found and active:
        found.append(active)
    elif active and active not in found and len(found) < 4:
        # Keep active symbol when user asks relative questions ("对比 SPY 和 QQQ")
        if any(w in text for w in ("当前", "对比", "比较", "vs", "VS")):
            found.insert(0, active)
    return found[:4]


def _detect_screen_intent(text: str) -> tuple[bool, str, str]:
    low = text.lower()
    watchlist_hit = any(k in low for k in ("自选", "自选股", "moomoo", "watchlist"))
    screen_hit = any(
        k in low
        for k in ("选股", "扫描", "筛选", "screen", "squeeze", "收口", "超卖", "金叉", "突破")
    )
    if not watchlist_hit and not screen_hit:
        return False, "us_top50", "all"

    universe = "watchlist" if watchlist_hit else "us_top50"
    if not watchlist_hit:
        if "mag7" in low or "七巨头" in text:
            universe = "mag7"
        elif "semis" in low or "半导体" in text or "芯片" in text:
            universe = "semis"
        elif "etf" in low:
            universe = "etfs"

    strategy = "all" if watchlist_hit else "bullish_trend"
    if "squeeze" in low or "收口" in text:
        strategy = "bb_squeeze"
    elif "超卖" in text or "oversold" in low or "反弹" in text:
        strategy = "oversold_bounce"
    elif "金叉" in text or "macd" in low:
        strategy = "macd_golden_cross"
    elif "突破" in text or "放量" in text or "breakout" in low:
        strategy = "volume_breakout"
    elif "supertrend" in low:
        strategy = "supertrend_flip"
    elif "动量" in text or "momentum" in low:
        strategy = "high_momentum"
    return True, universe, strategy


def _detect_backtest_intent(text: str) -> tuple[bool, str]:
    low = text.lower()
    if not any(k in low for k in ("回测", "backtest", "策略测试", "夏普", "收益率")):
        return False, "supertrend"
    strategy = "supertrend"
    if "ema" in low or "均线" in text:
        strategy = "ema_cross"
    elif "rsi" in low:
        strategy = "rsi_reversion"
    elif "bb" in low or "布林" in text:
        strategy = "bb_breakout"
    elif "macd" in low:
        strategy = "macd_trend"
    return True, strategy


def _detect_alert_intent(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in ("预警", "提醒", "报警", "alert"))


def _llm_http_request(
    cfg: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, str]],
    *,
    stream: bool,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    if cfg["provider"] == "anthropic":
        base = (cfg["base_url"] or "https://api.anthropic.com").rstrip("/")
        return f"{base}/v1/messages", {
            "x-api-key": cfg["api_key"],
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }, {
            "model": cfg["model"],
            "max_tokens": 2048 if stream else 16,
            "system": system_prompt,
            "messages": messages,
            "stream": stream,
        }

    base = (cfg["base_url"] or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    body = {
        "model": cfg["model"],
        "messages": [{"role": "system", "content": system_prompt}, *messages],
        "stream": stream,
    }
    if stream:
        body["temperature"] = 0.3
    else:
        body["max_tokens"] = 16
    return url, headers, body


@app.post("/api/llm/test")
async def api_llm_test(payload: LLMConfigUpdate | None = None):
    cfg = _resolve_llm_settings(**_llm_form_values(payload)) if payload else _llm_settings()
    provider, model = cfg["provider"], cfg["model"]
    start = time.monotonic()
    result = {"ok": False, "provider": provider, "model": model, "reply": "", "error": ""}
    if cfg["is_local_agent"]:
        result.update(await test_local_agent(provider, cfg["resolved_cli_path"], cwd=PROJECT_ROOT, model=model))
    else:
        try:
            if not cfg["api_key"]:
                raise RuntimeError("请填写 API Key。")
            messages = [{"role": "user", "content": "Reply with ONLY the word: OK."}]
            url, headers, body = _llm_http_request(cfg, "This is a connection test.", messages, stream=False)
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
            if provider == "anthropic":
                reply = "".join(block["text"] for block in data["content"] if block.get("type") == "text")
            else:
                reply = data["choices"][0]["message"]["content"] or ""
            if not reply.strip():
                raise RuntimeError("模型返回空响应。")
            result.update(ok=True, reply=reply.strip())
        except Exception as exc:
            result["error"] = str(exc) or type(exc).__name__
    result.setdefault("latency_ms", round((time.monotonic() - start) * 1000))
    return result


async def _stream_openai_compat(
    cfg: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, str]],
):
    url, headers, body = _llm_http_request(cfg, system_prompt, messages, stream=True)
    async with httpx.AsyncClient(timeout=90.0) as client:
        async with client.stream("POST", url, headers=headers, json=body) as resp:
            if resp.status_code >= 400:
                err_txt = await resp.aread()
                raise RuntimeError(f"LLM API HTTP {resp.status_code}: {err_txt.decode('utf-8', 'ignore')[:300]}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    parsed = json.loads(data)
                    delta = parsed["choices"][0]["delta"].get("content")
                    if delta:
                        yield delta
                except Exception:
                    continue


async def _stream_anthropic_compat(
    cfg: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, str]],
):
    url, headers, body = _llm_http_request(cfg, system_prompt, messages, stream=True)
    async with httpx.AsyncClient(timeout=90.0) as client:
        async with client.stream("POST", url, headers=headers, json=body) as resp:
            if resp.status_code >= 400:
                err_txt = await resp.aread()
                raise RuntimeError(f"Anthropic HTTP {resp.status_code}: {err_txt.decode('utf-8', 'ignore')[:300]}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                try:
                    parsed = json.loads(line[5:].strip())
                    if parsed.get("type") == "content_block_delta":
                        txt = parsed.get("delta", {}).get("text")
                        if txt:
                            yield txt
                except Exception:
                    continue


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class _AgentStreamingResponse(StreamingResponse):
    async def stream_response(self, send):
        # A disconnect may interrupt send() while the generator is suspended at a yield.
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


def _agent_price_context(symbol: str, period: str, interval: str) -> dict[str, Any]:
    df = fetch_ohlcv(symbol, period=period, interval=interval)
    if df.empty:
        return {}
    price_action = compute_price_action(df)
    # Same close-price bins as the chart overlay, over the requested period.
    low, high = float(df["Low"].min()), float(df["High"].max())
    if math.isfinite(low) and math.isfinite(high) and high > low:
        step = (high - low) / 34
        bins = [0.0] * 34
        for close, volume in df[["Close", "Volume"]].itertuples(index=False, name=None):
            if math.isfinite(close) and math.isfinite(volume) and volume > 0:
                index = min(33, max(0, math.floor((close - low) / step)))
                bins[index] += volume
        poc = max(range(34), key=bins.__getitem__)
        if bins[poc]:
            price_action["vrvp"] = {
                "range_low": round(low, 4),
                "range_high": round(high, 4),
                "bin_width": round(step, 6),
                "poc": round(low + (poc + 0.5) * step, 4),
                "volume_by_price_bin": bins,
            }
    scenario = compute_trade_scenario(compute_indicators(df), compute_signal_summary(df, symbol), price_action)
    return {"price_action": price_action, "scenario": scenario}


@app.post("/api/agent/chat")
async def api_agent_chat(req: AgentChatRequest):
    active_date = _validated_trading_date(req.trading_date)
    user_msg = req.message.strip()

    async def event_stream():
        steps: list[str] = []
        assistant_chunks: list[str] = []

        def step_sse(text: str) -> str:
            steps.append(text)
            return _sse_event("step", {"text": text})

        def delta_sse(text: str) -> str:
            assistant_chunks.append(text)
            return _sse_event("delta", {"text": text})

        async def persist_turn(primary_symbol: str) -> None:
            if not user_msg:
                return
            try:
                await asyncio.to_thread(
                    append_turn,
                    CHAT_SESSIONS_PATH,
                    active_date,
                    user_content=user_msg,
                    assistant_content="".join(assistant_chunks),
                    steps=steps,
                    symbol=primary_symbol,
                    interval=req.interval,
                )
            except Exception:
                # Persisting history must never break the live stream.
                pass

        try:
            tickers = _extract_tickers(user_msg, req.symbol)
            primary = tickers[0] if tickers else req.symbol.strip().upper()

            tool_sections: list[str] = []
            deterministic_parts: list[str] = []

            # 1. Multi-timeframe analysis for primary symbol
            yield step_sse(f"拉取 {primary} 周线/日线/小时线三周期指标与基本面...")
            primary_analysis = await asyncio.to_thread(analyze_symbol, primary, ["1wk", "1d", "1h"], False, OUTPUTS_DIR)
            tool_sections.append(f"### {primary} 多周期技术分析数据\n{json.dumps(sanitize_records([primary_analysis])[0], ensure_ascii=False)}")
            deterministic_parts.append(format_analysis_markdown(primary_analysis))

            # 2. Additional comparison symbols
            extra_tickers = [t for t in tickers[1:] if t != primary]
            if extra_tickers:
                yield step_sse(f"计算对比标的 {', '.join(extra_tickers)} 实时技术评分...")
                comp_rows: list[dict[str, Any]] = []
                for sym in extra_tickers:
                    df = await asyncio.to_thread(fetch_ohlcv, sym, req.period, req.interval)
                    if not df.empty:
                        comp_rows.append(compute_signal_summary(df, sym))
                if comp_rows:
                    tool_sections.append(f"### 对比标的数据\n{json.dumps(sanitize_records(comp_rows), ensure_ascii=False)}")
                    lines = [
                        "",
                        "### 对比标的技术面快照",
                        "| 标的 | 现价 | 涨跌幅 | 综合评分 | 趋势 | RSI(14) | MACD | SuperTrend | 20D支撑/阻力 |",
                        "| :--- | ---: | ---: | ---: | :--- | ---: | :--- | :--- | :--- |",
                    ]
                    for r in comp_rows:
                        lines.append(
                            f"| {r['symbol']} | {r['close']} | {r['change_pct']:+.2f}% | {r['score']:+d} | "
                            f"{r['trend']} | {r.get('rsi14') or '-'} | {r.get('macd_status')} | "
                            f"{r.get('supertrend_dir')} | {r.get('support_20d')} / {r.get('resistance_20d')} |"
                        )
                    deterministic_parts.append("\n".join(lines))

            # 3. Screener intent
            want_screen, universe, scr_strategy = _detect_screen_intent(user_msg)
            if want_screen:
                empty_watchlist = False
                if universe == "watchlist":
                    snapshot = await asyncio.to_thread(get_watchlist_snapshot, WATCHLIST_PATH)
                    if not snapshot.get("all_symbols"):
                        empty_watchlist = True
                        yield step_sse("本地自选股列表为空，请先同步 Moomoo 自选股或手动导入代码。")
                        guidance = (
                            "> **Moomoo 自选股为空**：请先在底部「自选股」Tab 点击「↻ 同步 Moomoo」，"
                            "或在手动导入区粘贴股票代码后再试。"
                        )
                        tool_sections.append(f"### 自选股扫描\n{guidance}")
                        deterministic_parts.append(guidance)

                if not empty_watchlist:
                    yield step_sse(f"执行选股扫描 ({universe} / {scr_strategy})...")
                    try:
                        scr_res = await asyncio.to_thread(
                            screen_us_stocks,
                            universe=universe,
                            strategy=scr_strategy,
                            top=15,
                        )
                    except ValueError as exc:
                        yield step_sse(f"选股扫描未执行: {exc}")
                        guidance = f"> **选股扫描未执行**：{exc}"
                        tool_sections.append(f"### 选股扫描\n{guidance}")
                        deterministic_parts.append(guidance)
                    else:
                        tool_sections.append(f"### 选股扫描结果\n{json.dumps(sanitize_records([scr_res])[0], ensure_ascii=False)}")
                        deterministic_parts.append(format_screen_markdown(scr_res))

            # 4. Backtest intent
            want_bt, bt_strategy = _detect_backtest_intent(user_msg)
            if want_bt:
                yield step_sse(f"运行 {primary} 近 2 年 `{bt_strategy}` 策略回测...")
                bt_res = await asyncio.to_thread(
                    run_backtest,
                    symbol=primary,
                    strategy=bt_strategy,
                    period="2y",
                    interval="1d",
                    output_dir=OUTPUTS_DIR,
                    include_series=False,
                )
                tool_sections.append(f"### 策略回测结果\n{json.dumps(sanitize_records([bt_res])[0], ensure_ascii=False)}")
                deterministic_parts.append(format_backtest_markdown(bt_res))

            # 5. Alert intent
            if _detect_alert_intent(user_msg):
                yield step_sse("检查预警规则配置与触发状态...")
                init_alerts_config(ALERTS_PATH)
                al_res = await asyncio.to_thread(check_alerts, ALERTS_PATH, STATE_PATH, True, False, OUTPUTS_DIR)
                tool_sections.append(f"### 预警检查结果\n{json.dumps(sanitize_records([al_res])[0], ensure_ascii=False)}")
                deterministic_parts.append(format_alerts_markdown(al_res))

            cfg = _llm_settings()
            if _is_llm_ready(cfg):
                provider = cfg["provider"]
                label = {"antigravity": "Antigravity CLI (agy)", "codex": "Codex CLI (codex)"}.get(
                    provider, _format_model_badge(cfg)
                )
                try:
                    extra_context = await asyncio.to_thread(_agent_price_context, primary, req.period, req.interval)
                    if extra_context:
                        serialized = json.dumps(sanitize_records([extra_context])[0], ensure_ascii=False)
                        tool_sections.insert(0, f"### {primary} 当前周期价格行为和情景（{req.period}, {req.interval}）\n{serialized}")
                except Exception:
                    pass

                image_path = None
                if provider == "codex" and cfg["attach_chart"]:
                    yield step_sse(f"为 {primary} 生成 K 线图 PNG...")
                    try:
                        chart_report = await asyncio.to_thread(
                            analyze_symbol, primary, ["1d"], render_chart=True, output_dir=OUTPUTS_DIR
                        )
                        image_path = chart_report.get("chart_path")
                    except Exception:
                        yield step_sse("K 线图生成失败，继续使用行情与指标文本。")

                yield step_sse(f"调用 {label} 生成深度看盘解读...")
                system_prompt = (
                    "你是 QuantDesk Pro 的专业美股量化看盘 AI Agent。"
                    "请严格基于工具返回的真实实时行情、三周期技术指标、Pivot 支撑阻力位、ATR 止损位、选股/回测/预警数据进行分析，严禁编造数字。\n"
                    "回答请用中文、结构清晰（使用 Markdown 标题与表格），包含：\n"
                    "1. 多周期共振结论（周线/日线/小时线是否一致）；\n"
                    "2. 关键价位与风控参考（Pivot、20D 支撑阻力、1.5x/2.0x ATR 止损位）；\n"
                    "3. 客观的看多/看空情景推演（仅作研究参考，不构成投资建议）。"
                )
                llm_messages: list[dict[str, str]] = []
                history_source = req.history
                if not history_source:
                    try:
                        stored = await asyncio.to_thread(get_session, CHAT_SESSIONS_PATH, active_date)
                        history_source = stored.get("messages") or []
                    except Exception:
                        history_source = []
                for h in history_source[-6:]:
                    if not isinstance(h, dict):
                        continue
                    role = h.get("role")
                    content = (h.get("content") or "").strip()
                    if role in {"user", "assistant"} and content:
                        llm_messages.append({"role": role, "content": content[:2000]})
                context_blob = "\n\n".join(tool_sections)[:14000]
                llm_messages.append(
                    {
                        "role": "user",
                        "content": f"当前看板标的: {req.symbol} ({req.period}, {req.interval})\n用户问题: {user_msg}\n\n[实时工具计算数据]\n{context_blob}",
                    }
                )
                try:
                    if provider in LOCAL_AGENT_PROVIDERS:
                        prompt = build_agent_prompt(system_prompt, llm_messages)
                        args = (cfg["resolved_cli_path"], prompt)
                        options = {"cwd": PROJECT_ROOT, "model": cfg["model"], "effort": cfg["effort"]}
                        if provider == "codex":
                            stream = stream_codex(*args, image_path=image_path, **options)
                        else:
                            stream = stream_antigravity(*args, **options)
                    elif provider == "anthropic":
                        stream = _stream_anthropic_compat(cfg, system_prompt, llm_messages)
                    else:
                        stream = _stream_openai_compat(cfg, system_prompt, llm_messages)
                    async with aclosing(stream):
                        async for chunk in stream:
                            yield delta_sse(chunk)
                except Exception as llm_exc:
                    fallback_md = (
                        f"> **大模型调用失败，已自动降级为本地量化规则输出**：`{llm_exc}`\n\n"
                        + "\n\n---\n\n".join(deterministic_parts)
                    )
                    yield delta_sse(fallback_md)
            else:
                yield step_sse("当前处于本地量化规则引擎模式，输出结构化看盘报告...")
                out_md = (
                    "\n\n---\n\n".join(deterministic_parts)
                    + "\n\n---\n💡 **提示**：当前处于**离线规则引擎模式**。在「**模型设置**」选择本机 Antigravity CLI 或 Codex CLI，即可免 API Key 开启深度推演，也可配置 OpenAI / Gemini / Claude / DeepSeek / 本地 Ollama。"
                )
                for i in range(0, len(out_md), 180):
                    yield delta_sse(out_md[i : i + 180])
                    await asyncio.sleep(0.01)

            await persist_turn(primary)
            yield _sse_event("done", {"trading_date": active_date})
        except Exception as exc:
            yield delta_sse(f"\n\n**Agent 执行异常**: `{exc}`")
            await persist_turn(req.symbol.strip().upper())
            yield _sse_event("done", {"trading_date": active_date})

    return _AgentStreamingResponse(event_stream(), media_type="text/event-stream")
