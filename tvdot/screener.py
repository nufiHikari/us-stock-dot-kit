"""Concurrent US stock technical screener with preset strategies and safe AST expression filter."""

from __future__ import annotations

import ast
import operator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pandas as pd

from tvdot.indicators import compute_indicators, compute_signal_summary
from tvdot.market_data import fetch_ohlcv, get_data_source_settings, resolve_symbols

STRATEGIES: dict[str, str] = {
    "all": "All tickers ranked by technical score",
    "bullish_trend": "Close > EMA20 > EMA50, SuperTrend Bullish, ADX >= 20, Score >= 35",
    "oversold_bounce": "RSI <= 35 (or KDJ_J <= 15) near/above long-term trend",
    "bb_squeeze": "Bollinger Bands squeezed inside Keltner Channel (breakout setup)",
    "volume_breakout": "Near 20D high (>= 99%) with Volume Ratio >= 1.5x",
    "macd_golden_cross": "MACD crossed above Signal within last 2 bars",
    "supertrend_flip": "SuperTrend flipped from Bearish to Bullish within last 2 bars",
    "high_momentum": "Score >= 45, RSI 55..75, Volume Ratio >= 1.1x",
}

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_CMP_OPS = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}


def safe_eval_expr(expr: str, env: dict[str, Any]) -> bool:
    """Safely evaluate a filter expression using an AST allowlist (no eval)."""
    tree = ast.parse(expr.strip(), mode="eval")

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, bool)):
                return node.value
            raise ValueError(f"Unsupported constant: {node.value!r}")
        if isinstance(node, ast.Name):
            key = node.id.upper()
            if key not in env:
                raise ValueError(f"Unknown variable '{node.id}'. Available: {', '.join(sorted(env))}")
            val = env[key]
            if val is None:
                raise ValueError(f"Variable '{key}' is None")
            return val
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(bool(_eval(v)) for v in node.values)
            if isinstance(node.op, ast.Or):
                return any(bool(_eval(v)) for v in node.values)
        if isinstance(node, ast.Compare):
            left = _eval(node.left)
            for op, right_node in zip(node.ops, node.comparators):
                if type(op) not in _CMP_OPS:
                    raise ValueError(f"Unsupported comparison operator: {type(op).__name__}")
                right = _eval(right_node)
                if not _CMP_OPS[type(op)](left, right):
                    return False
                left = right
            return True
        raise ValueError(f"Disallowed syntax in filter expression: {type(node).__name__}")

    return bool(_eval(tree))


def _matches_strategy(ind: pd.DataFrame, summary: dict[str, Any], strategy: str) -> bool:
    if strategy == "all":
        return True
    last = ind.iloc[-1]
    prev = ind.iloc[-2] if len(ind) >= 2 else last
    prev2 = ind.iloc[-3] if len(ind) >= 3 else prev

    close = float(last["Close"])
    ema20 = summary.get("ema20")
    ema50 = summary.get("ema50")
    sma200 = summary.get("sma200")
    rsi = summary.get("rsi14")
    kdj_j = summary.get("kdj_j")
    adx = summary.get("adx14")
    vol_ratio = summary.get("vol_ratio") or 0.0
    score = summary.get("score", 0)

    if strategy == "bullish_trend":
        return (
            ema20 is not None
            and ema50 is not None
            and close > ema20 > ema50
            and summary.get("supertrend_dir") == "Bullish"
            and (adx or 0) >= 20
            and score >= 35
        )
    if strategy == "oversold_bounce":
        oversold = (rsi is not None and rsi <= 35) or (kdj_j is not None and kdj_j <= 15)
        trend_ok = sma200 is None or close >= sma200 * 0.95
        return oversold and trend_ok
    if strategy == "bb_squeeze":
        return bool(summary.get("bb_squeeze"))
    if strategy == "volume_breakout":
        high20 = float(ind["High"].tail(20).max()) if len(ind) >= 5 else close
        return close >= high20 * 0.99 and vol_ratio >= 1.5
    if strategy == "macd_golden_cross":
        c1 = float(last["MACD"]) > float(last["MACD_SIGNAL"]) and float(prev["MACD"]) <= float(prev["MACD_SIGNAL"])
        c2 = float(prev["MACD"]) > float(prev["MACD_SIGNAL"]) and float(prev2["MACD"]) <= float(prev2["MACD_SIGNAL"])
        return c1 or c2
    if strategy == "supertrend_flip":
        d0 = int(last["SUPERTREND_DIR"])
        d1 = int(prev["SUPERTREND_DIR"])
        d2 = int(prev2["SUPERTREND_DIR"])
        return (d0 == 1 and d1 == -1) or (d0 == 1 and d1 == 1 and d2 == -1)
    if strategy == "high_momentum":
        return score >= 45 and rsi is not None and 55 <= rsi <= 75 and vol_ratio >= 1.1
    raise ValueError(f"Unknown strategy '{strategy}'. Available: {', '.join(STRATEGIES)}")


_PRICE_FIELDS = ("Open", "High", "Low", "Close", "Volume")
_SUMMARY_FIELDS = {
    "CHANGE_PCT": "change_pct",
    "SCORE": "score",
    "RSI": "rsi14",
    "MFI": "mfi14",
    "WILLR": "willr14",
    "MACD": "macd",
    "MACD_SIGNAL": "macd_signal",
    "MACD_HIST": "macd_hist",
    "KDJ_K": "kdj_k",
    "KDJ_D": "kdj_d",
    "KDJ_J": "kdj_j",
    "ADX": "adx14",
    "ATR": "atr14",
    "EMA9": "ema9",
    "EMA20": "ema20",
    "EMA50": "ema50",
    "SMA200": "sma200",
    "VWAP": "vwap",
    "BB_UPPER": "bb_upper",
    "BB_LOWER": "bb_lower",
    "BB_POS": "bb_pos",
    "BB_SQUEEZE": "bb_squeeze",
    "SUPERTREND": "supertrend",
    "VOL_RATIO": "vol_ratio",
}


def validate_screen_expr(expr: str) -> None:
    """Check the entire expression, including branches evaluation can skip."""
    names = {*_SUMMARY_FIELDS, *(field.upper() for field in _PRICE_FIELDS), "SUPERTREND_DIR"}
    allowed = (
        ast.Expression, ast.Constant, ast.Name, ast.Load, ast.BoolOp, ast.And, ast.Or,
        ast.BinOp, ast.UnaryOp, ast.Compare, *_BIN_OPS, *_UNARY_OPS, *_CMP_OPS,
    )
    for node in ast.walk(ast.parse(expr.strip(), mode="eval")):
        if not isinstance(node, allowed):
            raise ValueError(f"Disallowed syntax in filter expression: {type(node).__name__}")
        if isinstance(node, ast.Name) and node.id.upper() not in names:
            raise ValueError(f"Unknown filter variable: {node.id}")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float, bool)):
            raise ValueError(f"Unsupported constant: {node.value!r}")


def _build_env(ind: pd.DataFrame, summary: dict[str, Any]) -> dict[str, Any]:
    last = ind.iloc[-1]
    return {
        **{field.upper(): float(last[field]) for field in _PRICE_FIELDS},
        **{name: summary.get(key) for name, key in _SUMMARY_FIELDS.items()},
        "SUPERTREND_DIR": int(last.get("SUPERTREND_DIR", 1)),
    }


def screen_bars(
    df: pd.DataFrame, symbol: str, strategy: str, expr: str | None
) -> dict[str, Any] | None:
    """Apply the same strategy and expression filters to prefetched bars."""
    ind = compute_indicators(df)
    summary = compute_signal_summary(df, symbol, indicators=ind)
    if strategy and not _matches_strategy(ind, summary, strategy):
        return None
    if expr and not safe_eval_expr(expr, _build_env(ind, summary)):
        return None
    return summary


def _scan_one(symbol: str, period: str, interval: str, strategy: str, expr: str | None) -> dict[str, Any] | None:
    try:
        df = fetch_ohlcv(symbol, period=period, interval=interval, usage="batch")
        if df.empty or len(df) < 25:
            return None
        return screen_bars(df, symbol, strategy, expr)
    except Exception:
        return None


def screen_us_stocks(
    universe: str = "us_top50",
    symbols: str | None = None,
    strategy: str = "all",
    expr: str | None = None,
    period: str = "1y",
    interval: str = "1d",
    top: int = 15,
    source: str = "yfinance",
) -> dict[str, Any]:
    """Scan US equities and return ranked matches."""
    note = None
    if source == "tvscreener":
        try:
            import tvscreener as tvs  # type: ignore  # noqa: F401
        except ImportError:
            note = "Optional package 'tvscreener' is not installed; falling back to yfinance scanner."

    ds_cfg = get_data_source_settings()
    moomoo_active = ds_cfg["source"] == "moomoo" or (
        ds_cfg["source"] == "auto" and bool(ds_cfg["moomoo_kline_enabled"])
    )
    if moomoo_active:
        guard_note = (
            "批量选股已自动绕开 Moomoo OpenD，改用 Alpaca/Yahoo，"
            "以保护 30 天历史 K 线额度与频控。"
        )
        note = f"{note} {guard_note}".strip() if note else guard_note

    tickers = resolve_symbols(universe=universe, symbols=symbols)
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for item in pool.map(lambda s: _scan_one(s, period, interval, strategy, expr), tickers):
            if item is not None:
                results.append(item)

    results.sort(key=lambda r: (r.get("score", -999), r.get("vol_ratio") or 0), reverse=True)
    return {
        "universe": "custom" if symbols else universe,
        "strategy": strategy,
        "expr": expr,
        "scanned": len(tickers),
        "matched": len(results),
        "note": note,
        "results": results[:top],
    }


def format_screen_markdown(payload: dict[str, Any]) -> str:
    lines = [
        f"## US Stock Screener ({payload['universe']} | strategy: `{payload['strategy']}`)",
        f"- Scanned: {payload['scanned']} | Matched: {payload['matched']}",
    ]
    if payload.get("expr"):
        lines.append(f"- Custom filter: `{payload['expr']}`")
    if payload.get("note"):
        lines.append(f"- Note: {payload['note']}")
    lines.append("")

    rows = payload.get("results", [])
    if not rows:
        lines.append("No stocks matched the criteria.")
        return "\n".join(lines)

    lines.append("| Symbol | Close | Chg% | Score | Trend | RSI14 | MACD | SuperTrend | VolRatio | Squeeze |")
    lines.append("| :--- | ---: | ---: | ---: | :--- | ---: | :--- | :--- | ---: | :---: |")
    for r in rows:
        lines.append(
            f"| {r['symbol']} | {r['close']:.2f} | {r['change_pct']:+.2f}% | {r['score']:+d} | "
            f"{r['trend']} | {r.get('rsi14') or '-'} | {r.get('macd_status')} | "
            f"{r.get('supertrend_dir')} | {r.get('vol_ratio') or '-'} | {'Yes' if r.get('bb_squeeze') else 'No'} |"
        )
    return "\n".join(lines)
