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
    if source not in {"auto", "alpaca", "yfinance"}:
        source = "auto"
    feed = os.getenv("ALPACA_DATA_FEED", "iex").strip().lower() or "iex"
    if feed not in {"iex", "sip"}:
        feed = "iex"
    return {
        "source": source,
        "alpaca_api_key": os.getenv("ALPACA_API_KEY", "").strip(),
        "alpaca_api_secret": os.getenv("ALPACA_API_SECRET", "").strip(),
        "alpaca_feed": feed,
    }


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
    with httpx.Client(timeout=20.0) as client:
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
    )
    df = _normalize_ohlcv(raw, clean_symbol)
    if resample_rule and not df.empty:
        df = _resample_ohlcv(df, resample_rule)
    return df, clamped_period


def fetch_ohlcv_with_meta(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    prepost: bool = False,
    source: str | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fetch OHLCV data using Alpaca (when configured) or Yahoo Finance, returning (df, metadata)."""
    clean_symbol = symbol.strip().upper().split(":")[-1]
    clean_interval = interval.strip().lower()
    if clean_interval == "1w":
        clean_interval = "1wk"
    req_period = period.strip().lower()

    cfg = get_data_source_settings()
    pref = (source or cfg["source"]).strip().lower()
    has_alpaca = bool(cfg["alpaca_api_key"] and cfg["alpaca_api_secret"])
    is_crypto = clean_symbol.endswith("-USD")
    try_alpaca = has_alpaca and not is_crypto and pref in {"auto", "alpaca"}

    if clean_interval in FAST_INTRADAY_INTERVALS:
        ttl = 15
    elif clean_interval in INTRADAY_INTERVALS:
        ttl = 60
    else:
        ttl = 300

    source_tag = f"alpaca:{cfg['alpaca_feed']}" if try_alpaca else "yfinance"
    cache_key = ("ohlcv_v2", source_tag, clean_symbol, req_period, clean_interval, bool(prepost))
    cached = _cache_get(cache_key)
    if cached is not None:
        cached_df, cached_meta = cached
        return cached_df.copy(), dict(cached_meta)

    fallback_reason: str | None = None
    if try_alpaca:
        try:
            df = _fetch_alpaca_ohlcv(clean_symbol, period=req_period, interval=clean_interval, prepost=prepost)
            if not df.empty:
                meta = {
                    "source_used": "alpaca",
                    "feed": cfg["alpaca_feed"],
                    "requested_period": req_period,
                    "effective_period": req_period,
                    "clamped": False,
                    "fallback_reason": None,
                }
                _cache_set(cache_key, (df, meta), ttl)
                return df.copy(), dict(meta)
            fallback_reason = f"Alpaca 未返回 {clean_symbol} 数据，已回退 Yahoo Finance"
        except Exception as exc:
            if pref == "alpaca":
                raise
            fallback_reason = f"{exc}（已自动回退 Yahoo Finance）"

    df, eff_period = _fetch_yfinance_ohlcv(clean_symbol, req_period, clean_interval, prepost)
    meta = {
        "source_used": "yfinance",
        "feed": "yahoo",
        "requested_period": req_period,
        "effective_period": eff_period,
        "clamped": eff_period != req_period,
        "fallback_reason": fallback_reason,
    }
    if not df.empty:
        _cache_set(cache_key, (df, meta), ttl)
    return df.copy(), dict(meta)


def fetch_ohlcv(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    prepost: bool = False,
) -> pd.DataFrame:
    """Fetch OHLCV data for a ticker with TTL caching and optional Alpaca / resampling."""
    df, _ = fetch_ohlcv_with_meta(symbol, period=period, interval=interval, prepost=prepost)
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
    raw_key = (universe or "us_top50").strip()
    key = raw_key.lower()
    if key == "watchlist" or key.startswith("watchlist:"):
        group = raw_key.split(":", 1)[1].strip() if ":" in raw_key else None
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
