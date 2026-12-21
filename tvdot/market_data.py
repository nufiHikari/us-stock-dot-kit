"""Market data fetcher backed by yfinance with TTL caching and clean normalization."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import threading
import time
from typing import Any

import httpx
import pandas as pd
import yfinance as yf

from tvdot.watchlist import get_watchlist_symbols

# In-memory TTL cache: key -> (expires_at, value)
_CACHE: dict[tuple[Any, ...], tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()

INTRADAY_INTERVALS = {"1m", "2m", "3m", "5m", "15m", "30m", "60m", "1h", "90m", "2h", "4h"}
FAST_INTRADAY_INTERVALS = {"1m", "2m", "3m", "5m"}
MINUTE_INTERVALS = {"1m", "2m", "3m", "5m", "15m", "30m", "90m"}
HOUR_INTERVALS = {"60m", "1h", "2h", "4h"}
RESAMPLE_MAP: dict[str, tuple[str, str]] = {
    "3m": ("1m", "3min"),
    "2h": ("1h", "2h"),
    "4h": ("1h", "4h"),
}

ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
ALPACA_TIMEFRAME_MAP: dict[str, str] = {
    "1m": "1Min",
    "2m": "2Min",
    "3m": "3Min",
    "5m": "5Min",
    "15m": "15Min",
    "30m": "30Min",
    "60m": "1Hour",
    "1h": "1Hour",
    "2h": "2Hour",
    "4h": "4Hour",
    "1d": "1Day",
    "1w": "1Week",
    "1wk": "1Week",
    "1mo": "1Month",
    "3mo": "3Month",
}
PERIOD_TO_DAYS: dict[str, int] = {
    "1d": 3,
    "5d": 8,
    "7d": 10,
    "1mo": 32,
    "3mo": 95,
    "6mo": 186,
    "1y": 368,
    "2y": 735,
    "5y": 1830,
}

UNIVERSES: dict[str, list[str]] = {
    "mag7": ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA"],
    "semis": ["NVDA", "AMD", "AVGO", "TSM", "QCOM", "MU", "ASML", "ARM", "INTC", "MRVL"],
    "etfs": [
        "SPY",
        "QQQ",
        "IWM",
        "DIA",
        "XLK",
        "XLF",
        "XLE",
        "XLV",
        "XLI",
        "XLY",
        "XLP",
        "TLT",
        "GLD",
        "SMH",
        "SOXX",
    ],
    "us_top50": [
        "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "BRK-B", "LLY",
        "JPM", "V", "MA", "UNH", "XOM", "COST", "WMT", "HD", "PG", "JNJ",
        "ORCL", "NFLX", "CRM", "AMD", "QCOM", "ADBE", "CSCO", "ACN", "INTU", "TXN",
        "AMAT", "LRCX", "MU", "PANW", "CRWD", "PLTR", "NOW", "ANET", "APP", "SNOW",
        "GS", "MS", "BAC", "CAT", "GE", "BA", "SPY", "QQQ", "IWM", "SMH",
    ],
}


def _cache_get(key: tuple[Any, ...]) -> Any | None:
    now = time.time()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if now >= expires_at:
            _CACHE.pop(key, None)
            return None
        return value


def _cache_set(key: tuple[Any, ...], value: Any, ttl_seconds: int) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time() + ttl_seconds, value)


def clear_ohlcv_cache() -> None:
    """Clear the in-memory market data cache."""
    with _CACHE_LOCK:
        _CACHE.clear()


def get_data_source_settings() -> dict[str, Any]:
    """Read active market data source configuration from environment variables."""
    source = os.getenv("DATA_SOURCE", "auto").strip().lower() or "auto"
    if source not in {"auto", "moomoo", "alpaca", "yfinance"}:
        source = "auto"
    feed = os.getenv("ALPACA_DATA_FEED", "iex").strip().lower() or "iex"
    if feed not in {"iex", "sip"}:
        feed = "iex"

    autype = os.getenv("MOOMOO_KLINE_AUTYPE", "qfq").strip().lower() or "qfq"
    if autype not in {"qfq", "hfq", "none"}:
        autype = "qfq"
    session = os.getenv("MOOMOO_KLINE_SESSION", "eth").strip().lower() or "eth"
    if session not in {"eth", "all"}:
        session = "eth"
    try:
        max_subs = int(os.getenv("MOOMOO_KLINE_MAX_SUBS", "40"))
    except (TypeError, ValueError):
        max_subs = 40
    max_subs = max(5, min(200, max_subs))
    return {
        "source": source,
        "alpaca_api_key": os.getenv("ALPACA_API_KEY", "").strip(),
        "alpaca_api_secret": os.getenv("ALPACA_API_SECRET", "").strip(),
        "alpaca_feed": feed,
        "moomoo_kline_enabled": _env_bool("MOOMOO_KLINE_ENABLED", True),
        "moomoo_kline_autype": autype,
        "moomoo_kline_session": session,
        "moomoo_kline_max_subs": max_subs,
        "moomoo_kline_stream": _env_bool("MOOMOO_KLINE_STREAM", True),
    }


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}



def _period_to_start_iso(period: str) -> str:
    p = period.lower().strip()
    if p == "max":
        return "2016-01-01T00:00:00Z"
    if p == "ytd":
        year = datetime.now(timezone.utc).year
        return f"{year}-01-01T00:00:00Z"
    days = PERIOD_TO_DAYS.get(p)
    if days is None and p.endswith("d") and p[:-1].isdigit():
        days = int(p[:-1]) + 2
    if days is None:
        days = 186
    start_dt = datetime.now(timezone.utc) - timedelta(days=days)
    return start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _fetch_alpaca_ohlcv(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    prepost: bool = False,
    api_key: str | None = None,
    api_secret: str | None = None,
    feed: str | None = None,
) -> pd.DataFrame:
    """Fetch OHLCV bars from Alpaca Market Data v2 (/v2/stocks/bars)."""
    cfg = get_data_source_settings()
    eff_key = (api_key or cfg["alpaca_api_key"]).strip()
    eff_secret = (api_secret or cfg["alpaca_api_secret"]).strip()
    eff_feed = (feed or cfg["alpaca_feed"]).strip().lower() or "iex"
    if eff_feed not in {"iex", "sip"}:
        eff_feed = "iex"
    if not eff_key or not eff_secret:
        raise RuntimeError("Alpaca API Key / Secret 未配置。")

    clean_symbol = symbol.strip().upper().split(":")[-1]
    clean_interval = interval.strip().lower()
    alpaca_tf = ALPACA_TIMEFRAME_MAP.get(clean_interval)
    if not alpaca_tf:
        raise RuntimeError(f"Alpaca 不支持周期 '{clean_interval}'")

    headers = {
        "accept": "application/json",
        "APCA-API-KEY-ID": eff_key,
        "APCA-API-SECRET-KEY": eff_secret,
    }
    params: dict[str, Any] = {
        "symbols": clean_symbol,
        "timeframe": alpaca_tf,
        "feed": eff_feed,
        "start": _period_to_start_iso(period),
        "adjustment": "split",
        "limit": 10000,
        "sort": "desc",
    }

    raw_bars: list[dict[str, Any]] = []
    max_pages = 3
    with httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
        for _ in range(max_pages):
            resp = client.get(ALPACA_BARS_URL, headers=headers, params=params)
            if resp.status_code in (401, 403):
                raise RuntimeError(f"Alpaca 认证失败 (HTTP {resp.status_code})，请检查 Key/Secret 或 Feed 权限。")
            if resp.status_code >= 400:
                raise RuntimeError(f"Alpaca API 错误 (HTTP {resp.status_code}): {resp.text[:200]}")
            payload = resp.json()
            bars_map = payload.get("bars") or {}
            page_bars = bars_map.get(clean_symbol) or []
            raw_bars.extend(page_bars)
            next_token = payload.get("next_page_token")
            if not next_token:
                break
            params["page_token"] = next_token

    if not raw_bars:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

    df = pd.DataFrame(
        {
            "Open": [b["o"] for b in raw_bars],
            "High": [b["h"] for b in raw_bars],
            "Low": [b["l"] for b in raw_bars],
            "Close": [b["c"] for b in raw_bars],
            "Volume": [b["v"] for b in raw_bars],
        },
        index=pd.to_datetime([b["t"] for b in raw_bars], utc=True),
    )
    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    df["Volume"] = df["Volume"].fillna(0)
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]

    if not prepost and clean_interval in INTRADAY_INTERVALS:
        et_idx = df.index.tz_convert("America/New_York")
        hhmm = et_idx.hour * 100 + et_idx.minute
        if clean_interval in MINUTE_INTERVALS:
            mask = (hhmm >= 930) & (hhmm < 1600)
        else:
            # Keep 1h/2h/4h bars overlapping US regular trading session
            mask = (hhmm >= 800) & (hhmm < 1600)
        df = df.loc[mask]

    df.index = df.index.tz_convert("UTC").tz_localize(None)
    return df


def clamp_period(period: str, interval: str) -> str:
    """Clamp period to Yahoo Finance limits for intraday intervals."""
    p = period.lower().strip()
    i = interval.lower().strip()
    base_i = RESAMPLE_MAP[i][0] if i in RESAMPLE_MAP else i
    long_periods = {"3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"}
    if base_i == "1m":
        return "7d" if p not in {"1d", "5d", "7d"} else p
    if base_i in {"2m", "5m", "15m", "30m", "90m"}:
        if p in long_periods or p in {"90d", "180d"}:
            return "60d"
        return p
    if base_i in {"60m", "1h"}:
        if p in {"5y", "10y", "max"}:
            return "2y"
        return p
    return p


def _clamp_period(period: str, interval: str) -> str:
    return clamp_period(period, interval)


def _resample_ohlcv(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resample normalized OHLCV bars to a higher timeframe (e.g. 3min, 2h, 4h)."""
    if df is None or df.empty:
        return df
    resampled = df.resample(rule).agg(
        {
            "Open": "first",
            "High": "max",
            "Low": "min",
            "Close": "last",
            "Volume": "sum",
        }
    )
    resampled = resampled.dropna(subset=["Open", "High", "Low", "Close"])
    resampled["Volume"] = resampled["Volume"].fillna(0)
    return resampled


def _normalize_ohlcv(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Normalize yfinance output to single-level OHLCV DataFrame with naive UTC timestamps."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        level1 = out.columns.get_level_values(1)
        if symbol in level1:
            out = out.xs(symbol, axis=1, level=1)
        else:
            out.columns = out.columns.get_level_values(0)

    out = out.loc[:, ~out.columns.duplicated()]

    required = ["Open", "High", "Low", "Close"]
    for col in required:
        if col not in out.columns:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
    if "Volume" not in out.columns:
        out["Volume"] = 0

    out = out[["Open", "High", "Low", "Close", "Volume"]].copy()
    for col in out.columns:
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    out["Volume"] = out["Volume"].fillna(0)

    idx = pd.to_datetime(out.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    out.index = idx
    out = out.sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out


def _fetch_yfinance_ohlcv(
    clean_symbol: str,
    period: str,
    clean_interval: str,
    prepost: bool,
) -> tuple[pd.DataFrame, str]:
    base_interval, resample_rule = RESAMPLE_MAP.get(clean_interval, (clean_interval, None))
    clamped_period = clamp_period(period, base_interval)
    raw = yf.download(
        clean_symbol,
        period=clamped_period,
        interval=base_interval,
        prepost=bool(prepost),
        progress=False,
        auto_adjust=True,
        threads=False,
        timeout=8,
    )
    df = _normalize_ohlcv(raw, clean_symbol)
    if resample_rule and not df.empty:
        df = _resample_ohlcv(df, resample_rule)
    return df, clamped_period


_USAGE_VALUES = {"interactive", "alert", "batch"}


def _is_moomoo_symbol(symbol: str) -> bool:
    try:
        from tvdot.moomoo_kline import is_moomoo_kline_symbol

        return bool(is_moomoo_kline_symbol(symbol))
    except Exception:
        return False


def _moomoo_available() -> bool:
    try:
        from tvdot.moomoo_kline import get_moomoo_kline_manager

        return bool(get_moomoo_kline_manager().is_available())
    except Exception:
        return False


def _ttl_for(source: str, interval: str) -> int:
    if source == "moomoo":
        if interval in FAST_INTRADAY_INTERVALS:
            return 3
        if interval in INTRADAY_INTERVALS:
            return 10
        return 30
    if interval in FAST_INTRADAY_INTERVALS:
        return 15
    if interval in INTRADAY_INTERVALS:
        return 60
    return 300


def _route_order(
    pref: str,
    clean_symbol: str,
    usage: str,
    *,
    has_alpaca: bool,
    is_crypto: bool,
    moomoo_enabled: bool,
) -> tuple[list[str], bool, str | None]:
    """Return ``(attempt_order, strict_moomoo, fallback_reason)``."""

    alpaca_ok = has_alpaca and not is_crypto
    fallback_alpaca = ["alpaca", "yfinance"] if alpaca_ok else ["yfinance"]
    moomoo_symbol = _is_moomoo_symbol(clean_symbol)

    if usage == "batch":
        return fallback_alpaca, False, None

    if pref == "moomoo":
        if moomoo_symbol:
            return ["moomoo"], True, None
        target = "Alpaca/Yahoo" if alpaca_ok else "Yahoo Finance"
        return fallback_alpaca, False, (
            f"{clean_symbol} 不属于美股正股/ETF，已自动使用 {target}"
        )
    if pref == "alpaca":
        return ["alpaca"], False, None
    if pref == "yfinance":
        return ["yfinance"], False, None

    # auto
    if moomoo_symbol and moomoo_enabled and _moomoo_available():
        return (["moomoo", "alpaca", "yfinance"] if alpaca_ok else ["moomoo", "yfinance"]), False, None
    reason = None
    if not moomoo_symbol and moomoo_enabled:
        target = "Alpaca/Yahoo" if alpaca_ok else "Yahoo Finance"
        reason = f"{clean_symbol} 不属于美股正股/ETF，已自动使用 {target}"
    return fallback_alpaca, False, reason


def _moomoo_result(
    clean_symbol: str,
    req_period: str,
    clean_interval: str,
    prepost: bool,
    fallback_reason: str | None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    from tvdot.moomoo_kline import get_moomoo_kline_manager

    df, mm_meta = get_moomoo_kline_manager().fetch_ohlcv_with_meta(
        clean_symbol, period=req_period, interval=clean_interval, prepost=prepost
    )
    meta = {
        "source_used": "moomoo",
        "feed": mm_meta.get("feed", "opend"),
        "realtime_capable": bool(mm_meta.get("realtime_capable", False)),
        "moomoo_method": mm_meta.get("moomoo_method"),
        "requested_period": req_period,
        "effective_period": mm_meta.get("effective_period", req_period),
        "clamped": bool(mm_meta.get("clamped", False)),
        "fallback_reason": fallback_reason,
    }
    return df, meta


def _alpaca_result(
    clean_symbol: str,
    req_period: str,
    clean_interval: str,
    prepost: bool,
    cfg: dict[str, Any],
    fallback_reason: str | None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    df = _fetch_alpaca_ohlcv(
        clean_symbol, period=req_period, interval=clean_interval, prepost=prepost
    )
    meta = {
        "source_used": "alpaca",
        "feed": cfg["alpaca_feed"],
        "realtime_capable": False,
        "moomoo_method": None,
        "requested_period": req_period,
        "effective_period": req_period,
        "clamped": False,
        "fallback_reason": fallback_reason,
    }
    return df, meta


def _yfinance_result(
    clean_symbol: str,
    req_period: str,
    clean_interval: str,
    prepost: bool,
    fallback_reason: str | None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    df, eff_period = _fetch_yfinance_ohlcv(clean_symbol, req_period, clean_interval, prepost)
    meta = {
        "source_used": "yfinance",
        "feed": "yahoo",
        "realtime_capable": False,
        "moomoo_method": None,
        "requested_period": req_period,
        "effective_period": eff_period,
        "clamped": eff_period != req_period,
        "fallback_reason": fallback_reason,
    }
    return df, meta


def fetch_ohlcv_with_meta(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    prepost: bool = False,
    source: str | None = None,
    usage: str = "interactive",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fetch OHLCV data with scenario-aware Moomoo / Alpaca / Yahoo routing."""

    clean_symbol = symbol.strip().upper().split(":")[-1]
    clean_interval = interval.strip().lower()
    if clean_interval == "1w":
        clean_interval = "1wk"
    req_period = period.strip().lower()
    usage_key = str(usage or "interactive").strip().lower()
    if usage_key not in _USAGE_VALUES:
        usage_key = "interactive"

    cfg = get_data_source_settings()
    pref = (source or cfg["source"]).strip().lower()
    if pref not in {"auto", "moomoo", "alpaca", "yfinance"}:
        pref = "auto"
    has_alpaca = bool(cfg["alpaca_api_key"] and cfg["alpaca_api_secret"])
    is_crypto = clean_symbol.endswith("-USD")
    order, strict_moomoo, fallback_reason = _route_order(
        pref,
        clean_symbol,
        usage_key,
        has_alpaca=has_alpaca,
        is_crypto=is_crypto,
        moomoo_enabled=bool(cfg["moomoo_kline_enabled"]),
    )

    cache_key = (
        "ohlcv_v3",
        tuple(order),
        usage_key,
        clean_symbol,
        req_period,
        clean_interval,
        bool(prepost),
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        cached_df, cached_meta = cached
        return cached_df.copy(), dict(cached_meta)

    last_error: Exception | None = None
    for idx, route in enumerate(order):
        try:
            if route == "moomoo":
                df, meta = _moomoo_result(
                    clean_symbol, req_period, clean_interval, prepost, fallback_reason
                )
                if df.empty:
                    raise RuntimeError(f"Moomoo 未返回 {clean_symbol} 数据")
            elif route == "alpaca":
                df, meta = _alpaca_result(
                    clean_symbol, req_period, clean_interval, prepost, cfg, fallback_reason
                )
                if df.empty:
                    raise RuntimeError(f"Alpaca 未返回 {clean_symbol} 数据")
            else:
                df, meta = _yfinance_result(
                    clean_symbol, req_period, clean_interval, prepost, fallback_reason
                )
                if df.empty:
                    # Yahoo's strict mode historically returns an empty frame rather than raising.
                    if pref == "yfinance":
                        _cache_set(cache_key, (df, meta), _ttl_for("yfinance", clean_interval))
                    return df.copy(), dict(meta)
            meta["fallback_reason"] = fallback_reason
            _cache_set(cache_key, (df, meta), _ttl_for(route, clean_interval))
            return df.copy(), dict(meta)
        except Exception as exc:
            last_error = exc
            is_last = idx == len(order) - 1
            if route == "moomoo" and (strict_moomoo or is_last):
                raise RuntimeError(
                    f"Moomoo OpenD K 线不可用：{exc}。请启动 OpenD 或切换到 Alpaca/Yahoo 数据源。"
                ) from exc
            if route == "alpaca" and (pref == "alpaca" or is_last):
                raise
            if route == "yfinance" and is_last:
                raise
            target = "Alpaca/Yahoo" if has_alpaca and not is_crypto else "Yahoo Finance"
            reason = f"{exc}（已自动回退 {target}）"
            fallback_reason = f"{fallback_reason}；{reason}" if fallback_reason else reason

    if last_error is not None:
        raise last_error
    raise RuntimeError(f"未能获取 {clean_symbol} 的行情数据。")


def fetch_ohlcv(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    prepost: bool = False,
    source: str | None = None,
    usage: str = "interactive",
) -> pd.DataFrame:
    """Fetch OHLCV data for a ticker with TTL caching and scenario-aware routing."""
    df, _ = fetch_ohlcv_with_meta(
        symbol,
        period=period,
        interval=interval,
        prepost=prepost,
        source=source,
        usage=usage,
    )
    return df



def resolve_symbols(universe: str | None = None, symbols: str | None = None) -> list[str]:
    """Resolve a list of US stock tickers from explicit symbols or a preset universe."""
    if symbols:
        parsed = [s.strip().upper().split(":")[-1] for s in symbols.split(",") if s.strip()]
        seen: set[str] = set()
        unique: list[str] = []
        for s in parsed:
            if s not in seen:
                seen.add(s)
                unique.append(s)
        return unique
    raw_key = universe or "us_top50"
    key = raw_key.strip().lower()
    if key == "watchlist" or key.startswith("watchlist:"):
        group = raw_key.split(":", 1)[1] if ":" in raw_key else None
        resolved = get_watchlist_symbols(group)
        if not resolved:
            raise ValueError("本地自选股列表为空，请先同步 Moomoo 自选股或手动导入代码。")
        return resolved
    if key not in UNIVERSES:
        raise ValueError(f"Unknown universe '{key}'. Available: {', '.join(UNIVERSES)}")
    return list(UNIVERSES[key])


def get_fundamentals(symbol: str) -> dict[str, Any]:
    """Fetch basic fundamental snapshot via yfinance Ticker.info without raising."""
    clean_symbol = symbol.strip().upper().split(":")[-1]
    cache_key = ("fundamentals", clean_symbol)
    cached = _cache_get(cache_key)
    if cached is not None:
        return dict(cached)

    result: dict[str, Any] = {"symbol": clean_symbol}
    try:
        info = yf.Ticker(clean_symbol).info or {}
        result.update(
            {
                "name": info.get("shortName") or info.get("longName") or clean_symbol,
                "sector": info.get("sector"),
                "industry": info.get("industry"),
                "market_cap": info.get("marketCap"),
                "pe_trailing": info.get("trailingPE"),
                "pe_forward": info.get("forwardPE"),
                "peg_ratio": info.get("pegRatio"),
                "price_to_sales": info.get("priceToSalesTrailing12Months"),
                "beta": info.get("beta"),
                "dividend_yield": info.get("dividendYield"),
                "week52_high": info.get("fiftyTwoWeekHigh"),
                "week52_low": info.get("fiftyTwoWeekLow"),
                "avg_volume": info.get("averageVolume"),
                "target_mean_price": info.get("targetMeanPrice"),
                "recommendation": info.get("recommendationKey"),
            }
        )
    except Exception as exc:
        result["error"] = str(exc)

    _cache_set(cache_key, result, 900)
    return result
