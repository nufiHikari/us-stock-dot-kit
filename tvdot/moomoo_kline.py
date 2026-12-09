"""Moomoo OpenD (LV2) US equity K-line data source and realtime push hub.

The optional ``moomoo-api`` / ``futu-api`` SDK is **never** imported at module
import time.  All SDK access goes through :mod:`tvdot.moomoo_sync`
(``load_quote_sdk`` / ``detect_moomoo_sdks`` / ``get_moomoo_settings`` /
``check_opend_tcp``) so the rest of the toolkit keeps working when the SDK or
the OpenD gateway is unavailable.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import logging
import re
from threading import RLock, Lock
import time
from typing import Any, Callable, Iterable

import pandas as pd

from tvdot.market_data import (
    FAST_INTRADAY_INTERVALS,
    INTRADAY_INTERVALS,
    PERIOD_TO_DAYS,
    _resample_ohlcv,
)
from tvdot.moomoo_sync import (
    check_opend_tcp,
    detect_moomoo_sdks,
    get_moomoo_settings,
    load_quote_sdk,
)

logger = logging.getLogger(__name__)

_HISTORY_RATE_MAX_CALLS = 55
_HISTORY_RATE_WINDOW_SECONDS = 31.0
_HISTORY_CACHE_TTL_SECONDS = 300
_HISTORY_MAX_PAGES = 10
_UNSUBSCRIBE_COOLDOWN_SECONDS = 62.0
_TCP_NEGATIVE_CACHE_SECONDS = 15.0
_USER_INFO_CACHE_SECONDS = 60.0
_CUR_KLINE_MAX = 1000
_OCC_RE = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")
_MARKET_PREFIX_RE = re.compile(r"^[A-Za-z]{1,2}\.")
_KNOWN_COLON_PREFIXES = ("NASDAQ:", "NYSE:", "AMEX:", "ARCA:", "BATS:", "US:", "SMART:")

# interval -> (KLType attribute, SubType attribute, resample rule or None)
INTERVAL_TO_MOOMOO: dict[str, tuple[str, str, str | None]] = {
    "1m": ("K_1M", "K_1M", None),
    "2m": ("K_1M", "K_1M", "2min"),
    "3m": ("K_3M", "K_3M", None),
    "5m": ("K_5M", "K_5M", None),
    "15m": ("K_15M", "K_15M", None),
    "30m": ("K_30M", "K_30M", None),
    "60m": ("K_60M", "K_60M", None),
    "1h": ("K_60M", "K_60M", None),
    "90m": ("K_30M", "K_30M", "90min"),
    "2h": ("K_60M", "K_60M", "2h"),
    "4h": ("K_60M", "K_60M", "4h"),
    "1d": ("K_DAY", "K_DAY", None),
    "1w": ("K_WEEK", "K_WEEK", None),
    "1wk": ("K_WEEK", "K_WEEK", None),
    "1mo": ("K_MON", "K_MON", None),
    "3mo": ("K_QUARTER", "K_QUARTER", None),
}

# Backwards-compatible alias for the historical typo'd name.
INTERVAL_TO_MOOOMOO = INTERVAL_TO_MOOMOO

_FALLBACK_3M = ("K_1M", "K_1M", "3min")

_KTYPE_TO_BASE_INTERVAL = {
    "K_1M": "1m",
    "K_3M": "3m",
    "K_5M": "5m",
    "K_15M": "15m",
    "K_30M": "30m",
    "K_60M": "60m",
    "K_120M": "120m",
    "K_240M": "240m",
    "K_DAY": "1d",
    "K_WEEK": "1wk",
    "K_MON": "1mo",
    "K_QUARTER": "3mo",
}

_AUTYPE_ATTRS = {"qfq": "QFQ", "hfq": "HFQ", "none": "NONE"}
_SESSION_ATTRS = {"RTH": "RTH", "ETH": "ETH", "ALL": "ALL"}


def _env_bool(name: str, default: bool) -> bool:
    import os

    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _clean_symbol(symbol: str) -> str:
    text = str(symbol or "").strip().upper()
    for prefix in _KNOWN_COLON_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return text.strip()


def is_moomoo_kline_symbol(symbol: str) -> bool:
    """Return True only for US common stocks / ETFs supported by Moomoo LV2."""

    text = _clean_symbol(symbol)
    if not text:
        return False
    if text.endswith("-USD"):
        return False
    if text.startswith("^"):
        return False
    if "=" in text:
        return False
    if _OCC_RE.match(text):
        return False
    if text.startswith("US."):
        body = text[3:]
    else:
        # Explicit non-US market prefixes such as HK.00700 / SH.600519.
        if _MARKET_PREFIX_RE.match(text):
            return False
        body = text
        if ":" in body:
            return False
    if not body:
        return False
    return bool(re.match(r"^[A-Z0-9.\-]+$", body))


def to_moomoo_us_code(symbol: str) -> str:
    """Convert a user symbol (``NVDA`` / ``BRK-B`` / ``US.BRK-B``) to ``US.*``."""

    text = _clean_symbol(symbol)
    if text.startswith("US."):
        body = text[3:]
    elif ":" in text:
        body = text.split(":")[-1]
    else:
        body = text
    body = body.strip().upper().replace("/", ".").replace("-", ".")
    return f"US.{body}"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _period_start_dt(period: str) -> datetime:
    p = str(period or "6mo").strip().lower()
    now = _now_utc()
    if p == "max":
        return datetime(2016, 1, 1, tzinfo=timezone.utc)
    if p == "ytd":
        return datetime(now.year, 1, 1, tzinfo=timezone.utc)
    days = PERIOD_TO_DAYS.get(p)
    if days is None and p.endswith("d") and p[:-1].isdigit():
        days = int(p[:-1]) + 2
    if days is None:
        days = 186
    return now - timedelta(days=days)


def _naive_utc(ts: pd.Timestamp) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    if ts.tzinfo is not None:
        return ts.tz_convert("UTC").tz_localize(None)
    return ts


def _normalize_single_time(value: Any, is_intraday: bool) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if not is_intraday:
        if ts.tzinfo is not None:
            ts = ts.tz_convert("America/New_York").tz_localize(None)
        return ts.normalize()
    if ts.tzinfo is None:
        localized = None
        try:
            localized = ts.tz_localize(
                "America/New_York", ambiguous="infer", nonexistent="shift_forward"
            )
        except Exception:
            localized = ts.tz_localize(
                "America/New_York", ambiguous=True, nonexistent="shift_forward"
            )
        ts = localized
    return ts.tz_convert("UTC").tz_localize(None)


def _normalize_time_index(values: Iterable[Any], is_intraday: bool) -> pd.DatetimeIndex:
    stamps = [_normalize_single_time(v, is_intraday) for v in values]
    return pd.DatetimeIndex(stamps)


def _empty_bars() -> pd.DataFrame:
    return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])


def _normalize_bars(raw: Any, is_intraday: bool) -> pd.DataFrame:
    """Normalize a Moomoo K-line DataFrame to the project OHLCV contract."""

    if raw is None:
        return _empty_bars()
    if isinstance(raw, list):
        raw = pd.DataFrame(raw)
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        return _empty_bars()

    frame = raw.copy()
    lower = {str(col).strip().lower(): col for col in frame.columns}
    if "time_key" not in lower:
        return _empty_bars()
    rename: dict[Any, str] = {}
    for canonical in ("open", "high", "low", "close", "volume"):
        if canonical in lower:
            rename[lower[canonical]] = canonical.capitalize()
    if not all(name in rename.values() for name in ("Open", "High", "Low", "Close")):
        return _empty_bars()
    frame = frame.rename(columns=rename)

    out = frame[["Open", "High", "Low", "Close"]].copy()
    out["Volume"] = frame["Volume"] if "Volume" in frame.columns else 0
    out.index = _normalize_time_index(frame[lower["time_key"]], is_intraday)
    for col in out.columns:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    out["Volume"] = out["Volume"].fillna(0)
    if out.empty:
        return _empty_bars()
    out = out.sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out


def _interval_plan(interval: str) -> tuple[str, str, str | None, str, bool]:
    """Return ``(ktype_attr, subtype_attr, resample_rule, base_interval, is_intraday)``."""

    key = str(interval or "1d").strip().lower()
    if key == "1wk":
        key = "1w"
    if key not in INTERVAL_TO_MOOMOO:
        raise ValueError(f"Moomoo 不支持的 K 线周期: {interval!r}")
    ktype_attr, subtype_attr, resample_rule = INTERVAL_TO_MOOMOO[key]
    base_interval = _KTYPE_TO_BASE_INTERVAL[ktype_attr]
    is_intraday = key in INTRADAY_INTERVALS or base_interval in INTRADAY_INTERVALS
    return ktype_attr, subtype_attr, resample_rule, base_interval, is_intraday


def _ret_ok(module: Any, ret: Any) -> bool:
    return ret == getattr(module, "RET_OK", 0)


def _error_text(value: Any) -> str:
    return str(value or "")


_CONNECTION_ERROR_HINTS = (
    "connect",
    "connection",
    "连接",
    "disconnect",
    "closed",
    "broken",
    "reset",
    "timeout",
    "timed out",
)


def _is_connection_error(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    return any(hint in text for hint in _CONNECTION_ERROR_HINTS)


class _SlidingWindowLimiter:
    """55 calls / 31 seconds sliding window guard for history K-line requests."""

    def __init__(
        self,
        *,
        max_calls: int = _HISTORY_RATE_MAX_CALLS,
        window_seconds: float = _HISTORY_RATE_WINDOW_SECONDS,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.max_calls = max(1, int(max_calls))
        self.window_seconds = max(0.0, float(window_seconds))
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._timestamps: deque[float] = deque()

    def wait(self) -> None:
        while True:
            now = self._clock()
            while self._timestamps and now - self._timestamps[0] >= self.window_seconds:
                self._timestamps.popleft()
            if len(self._timestamps) < self.max_calls:
                break
            delay = max(0.01, self.window_seconds - (now - self._timestamps[0]))
            self._sleep(delay)
        self._timestamps.append(self._clock())


class MoomooKlineManager:
    """Low-concurrency Moomoo OpenD K-line manager with realtime push hub."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._fetch_lock = Lock()
        self._settings: dict[str, Any] | None = None
        self._module: Any = None
        self._ctx: Any = None
        self._handler: Any = None
        self._sdk_name = ""
        self._subs: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._live_bars: dict[tuple[str, str], pd.DataFrame] = {}
        self._history_cache: dict[tuple[Any, ...], tuple[float, pd.DataFrame]] = {}
        self._listeners: dict[int, dict[str, Any]] = {}
        self._listener_seq = 0
        self._last_tcp_fail: float | None = None
        self._qot_right = ""
        self._realtime_capable = False
        self._user_info_at = 0.0
        self._sub_used: int | None = None
        self._sub_remain: int | None = None
        self._history_used: int | None = None
        self._history_remain: int | None = None
        self._history_quota_at = 0.0
        self._limiter = _SlidingWindowLimiter()

    # ------------------------------------------------------------------ config
    def _current_settings(self) -> dict[str, Any]:
        with self._lock:
            if self._settings is None:
                base = get_moomoo_settings()
                autype = str(__import__("os").getenv("MOOMOO_KLINE_AUTYPE", "qfq")).strip().lower()
                if autype not in _AUTYPE_ATTRS:
                    autype = "qfq"
                session = str(__import__("os").getenv("MOOMOO_KLINE_SESSION", "eth")).strip().lower()
                if session not in {"eth", "all"}:
                    session = "eth"
                try:
                    max_subs = int(__import__("os").getenv("MOOMOO_KLINE_MAX_SUBS", "40"))
                except (TypeError, ValueError):
                    max_subs = 40
                max_subs = max(5, min(200, max_subs))
                self._settings = {
                    **base,
                    "autype": autype,
                    "session": session,
                    "max_subs": max_subs,
                    "kline_enabled": _env_bool("MOOMOO_KLINE_ENABLED", True),
                    "stream": _env_bool("MOOMOO_KLINE_STREAM", True),
                }
            return self._settings

    def reset_settings(self) -> None:
        """Re-read environment configuration and drop cached history bars."""

        with self._lock:
            self._settings = None
            self._history_cache.clear()
            self._user_info_at = 0.0
            self._history_quota_at = 0.0

    # -------------------------------------------------------------- availability
    def _sdk_for_pref(self) -> bool:
        settings = self._current_settings()
        detected = detect_moomoo_sdks()
        pref = str(settings.get("sdk") or "moomoo").lower()
        if pref == "auto":
            return bool(detected.get("moomoo") or detected.get("futu"))
        return bool(detected.get(pref))

    def is_available(self) -> bool:
        with self._lock:
            if self._ctx is not None:
                return True
        if not self._sdk_for_pref():
            return False
        settings = self._current_settings()
        now = time.monotonic()
        if self._last_tcp_fail is not None and now - self._last_tcp_fail < _TCP_NEGATIVE_CACHE_SECONDS:
            return False
        try:
            check_opend_tcp(settings["host"], settings["port"], timeout=0.5)
            return True
        except Exception:
            with self._lock:
                self._last_tcp_fail = now
            return False

    # --------------------------------------------------------------- connection
    def _make_handler(self, module: Any) -> Any:
        manager = self
        base = getattr(module, "CurKlineHandlerBase")

        class _KlineHandler(base):  # type: ignore[misc, valid-type]
            def on_recv_rsp(self, rsp_pb):
                try:
                    ret, data = base.on_recv_rsp(self, rsp_pb)
                except Exception:
                    return getattr(module, "RET_OK", 0), None
                if ret == getattr(module, "RET_OK", 0) and data is not None:
                    try:
                        manager._handle_push(data)
                    except Exception:
                        logger.debug("Moomoo kline push handling failed", exc_info=True)
                return ret, data

        return _KlineHandler()

    def _ensure_connected_locked(self) -> Any:
        if self._ctx is not None:
            return self._ctx
        settings = self._current_settings()
        if not self._sdk_for_pref():
            raise RuntimeError(
                "未安装 Moomoo SDK，请先安装 moomoo-api 或 futu-api，或改用 Alpaca/Yahoo 数据源。"
            )
        try:
            check_opend_tcp(settings["host"], settings["port"], timeout=1.0)
        except Exception as exc:
            raise RuntimeError(
                f"Moomoo OpenD 不可达 ({settings['host']}:{settings['port']})：{exc}"
            ) from exc
        sdk_name, module = load_quote_sdk(settings.get("sdk", "moomoo"))
        ctx = module.OpenQuoteContext(host=settings["host"], port=settings["port"])
        handler = self._make_handler(module)
        try:
            ctx.set_handler(handler)
        except Exception:
            logger.debug("set_handler failed on OpenQuoteContext", exc_info=True)
        self._module = module
        self._ctx = ctx
        self._handler = handler
        self._sdk_name = sdk_name
        self._last_tcp_fail = None
        return ctx

    def _ensure_connected(self) -> Any:
        with self._lock:
            return self._ensure_connected_locked()

    def close(self) -> None:
        with self._lock:
            ctx = self._ctx
            self._ctx = None
            self._module = None
            self._handler = None
            self._subs.clear()
            self._listeners.clear()
            self._live_bars.clear()
            self._history_cache.clear()
            self._user_info_at = 0.0
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                logger.debug("OpenQuoteContext close failed", exc_info=True)

    # --------------------------------------------------------------- user rights
    def refresh_user_info(self) -> dict[str, Any]:
        with self._lock:
            ctx = self._ensure_connected_locked()
            module = self._module
            now = time.monotonic()
            if self._qot_right and now - self._user_info_at < _USER_INFO_CACHE_SECONDS:
                return {"us_qot_right": self._qot_right, "realtime_capable": self._realtime_capable}
            try:
                fields = [
                    getattr(module.UserInfoField, "QOTRIGHT"),
                    getattr(module.UserInfoField, "API"),
                ]
                ret, data = ctx.get_user_info(info_field=fields)
                if _ret_ok(module, ret) and data is not None:
                    qot = str(
                        _field_value(data, "us_qot_right")
                        or _field_value(data, "US_QOT_RIGHT")
                        or ""
                    ).upper()
                    self._qot_right = qot
                    self._realtime_capable = qot in {"LV1", "LV2", "LV3", "SF"}
                    self._user_info_at = now
            except Exception:
                logger.debug("get_user_info failed", exc_info=True)
            return {"us_qot_right": self._qot_right, "realtime_capable": self._realtime_capable}

    def _refresh_quotas_locked(self, refresh: bool) -> None:
        ctx = self._ctx
        module = self._module
        if ctx is None or module is None:
            return
        now = time.monotonic()
        if not refresh and now - self._history_quota_at < _USER_INFO_CACHE_SECONDS:
            return
        try:
            ret, data = ctx.query_subscription(is_all_conn=True)
            if _ret_ok(module, ret) and data is not None:
                self._sub_used = _safe_int(_first_not_none(data, "total_used", "used"))
                self._sub_remain = _safe_int(_first_not_none(data, "remain"))
        except Exception:
            logger.debug("query_subscription failed", exc_info=True)
        try:
            ret, data = ctx.get_history_kl_quota(get_detail=False)
            if _ret_ok(module, ret) and data is not None:
                if isinstance(data, (tuple, list)) and len(data) >= 2:
                    self._history_used = _safe_int(data[0])
                    self._history_remain = _safe_int(data[1])
                else:
                    self._history_used = _safe_int(
                        _first_not_none(data, "used_quota", "used")
                    )
                    self._history_remain = _safe_int(
                        _first_not_none(data, "remain_quota", "remain")
                    )
        except Exception:
            logger.debug("get_history_kl_quota failed", exc_info=True)
        self._history_quota_at = now

    def _realtime_flag(self) -> bool:
        with self._lock:
            if time.monotonic() - self._user_info_at >= _USER_INFO_CACHE_SECONDS:
                self.refresh_user_info()
            return bool(self._realtime_capable)

    # -------------------------------------------------------------- subscription
    def _session_info(self, prepost: bool) -> tuple[str, str]:
        settings = self._current_settings()
        if not prepost:
            return "RTH", "RTH"
        if settings.get("session") == "all":
            return "ALL", "ALL"
        return "ETH", "ETH"

    def _resolve_enum(self, group: str, attr: str) -> Any:
        module = self._module
        if module is None:
            raise RuntimeError("Moomoo SDK 尚未加载。")
        enum = getattr(module, group)
        return getattr(enum, attr)

    def _evict_lru_locked(self, now: float) -> None:
        settings = self._current_settings()
        max_subs = int(settings.get("max_subs", 40))
        while len(self._subs) >= max_subs:
            candidates = [
                (record.get("last_used", 0.0), key)
                for key, record in self._subs.items()
                if record.get("ref_count", 0) == 0
                and now - record.get("subscribed_at", now) >= _UNSUBSCRIBE_COOLDOWN_SECONDS
            ]
            if not candidates:
                logger.warning(
                    "Moomoo 订阅软上限 %s 已满且无可退订条目，临时超出软上限。", max_subs
                )
                return
            _, victim = min(candidates)
            self._unsubscribe_locked(victim)

    def _unsubscribe_locked(self, key: tuple[str, str, str]) -> None:
        record = self._subs.pop(key, None)
        if record is None:
            return
        ctx = self._ctx
        module = self._module
        if ctx is None or module is None:
            return
        try:
            subtype = getattr(module.SubType, record["subtype_attr"])
            ctx.unsubscribe([record["code"]], [subtype])
        except Exception:
            logger.debug("Moomoo unsubscribe failed", exc_info=True)

    def _call_subscribe(self, code: str, subtype_attr: str, prepost: bool, session_key: str) -> tuple[bool, str]:
        ctx = self._ctx
        module = self._module
        subtype = getattr(module.SubType, subtype_attr)
        session_enum = getattr(module.Session, _SESSION_ATTRS[session_key])
        try:
            ret, err = ctx.subscribe(
                [code],
                [subtype],
                is_first_push=True,
                subscribe_push=True,
                extended_time=bool(prepost),
                session=session_enum,
            )
            return _ret_ok(module, ret), _error_text(err)
        except Exception as exc:
            return False, str(exc)

    def _ensure_subscription_locked(
        self, code: str, base_interval: str, subtype_attr: str, prepost: bool
    ) -> tuple[bool, str]:
        """Ensure a subscription exists; returns ``(session_matches, session_key)``."""

        now = time.monotonic()
        session_key, _ = self._session_info(prepost)
        key = (code, subtype_attr, session_key)
        existing = self._subs.get(key)
        if existing is not None:
            existing["last_used"] = now
            return True, session_key

        # A subscription for the same code/subtype but a different session exists.
        for other_key, other in list(self._subs.items()):
            if other_key[0] == code and other_key[1] == subtype_attr:
                if (
                    other.get("ref_count", 0) == 0
                    and now - other.get("subscribed_at", now) >= _UNSUBSCRIBE_COOLDOWN_SECONDS
                ):
                    self._unsubscribe_locked(other_key)
                else:
                    other["last_used"] = now
                    logger.info("Moomoo 订阅时段切换受限，改用历史 K 线回补当前请求。")
                    return False, other_key[2]

        self._evict_lru_locked(now)
        ok, err = self._call_subscribe(code, subtype_attr, prepost, session_key)
        if not ok and session_key == "ALL":
            session_key = "ETH"
            key = (code, subtype_attr, session_key)
            ok, err = self._call_subscribe(code, subtype_attr, prepost, session_key)
        if not ok:
            if "权限" in err or "permission" in err.lower() or "夜盘" in err:
                raise RuntimeError(f"Moomoo OpenD 无该标的/时段的实时 K 线订阅权限：{err}")
            raise RuntimeError(f"Moomoo 实时 K 线订阅失败：{err}")
        self._subs[key] = {
            "code": code,
            "subtype_attr": subtype_attr,
            "session_key": session_key,
            "ref_count": 0,
            "subscribed_at": now,
            "last_used": now,
        }
        return True, session_key

    def _acquire(self, code: str, base_interval: str, subtype_attr: str, prepost: bool) -> tuple[tuple[str, str, str] | None, bool]:
        with self._lock:
            session_ok, session_key = self._ensure_subscription_locked(
                code, base_interval, subtype_attr, prepost
            )
            key = (code, subtype_attr, session_key)
            record = self._subs.get(key)
            if record is not None:
                record["ref_count"] = int(record.get("ref_count", 0)) + 1
                record["last_used"] = time.monotonic()
                return key, session_ok
            return None, session_ok

    def _release(self, key: tuple[str, str, str] | None) -> None:
        if key is None:
            return
        with self._lock:
            record = self._subs.get(key)
            if record is not None:
                record["ref_count"] = max(0, int(record.get("ref_count", 0)) - 1)
                record["last_used"] = time.monotonic()

    # -------------------------------------------------------------- data fetch
    def _autype(self) -> Any:
        settings = self._current_settings()
        attr = _AUTYPE_ATTRS.get(settings.get("autype", "qfq"), "QFQ")
        with self._lock:
            module = self._module
        return getattr(module.AuType, attr)

    def _get_cur_kline(self, code: str, ktype_attr: str) -> pd.DataFrame:
        with self._lock:
            ctx = self._ctx
            module = self._module
        ktype = getattr(module.KLType, ktype_attr)
        ret, data = ctx.get_cur_kline(
            code,
            _CUR_KLINE_MAX,
            ktype=ktype,
            autype=self._autype(),
        )
        if not _ret_ok(module, ret):
            raise RuntimeError(f"Moomoo 实时 K 线获取失败：{data}")
        return data

    def _fetch_history(
        self,
        code: str,
        ktype_attr: str,
        subtype_attr: str,
        prepost: bool,
        start_dt: datetime,
        is_intraday: bool,
    ) -> pd.DataFrame:
        session_key, _ = self._session_info(prepost)
        start_day = start_dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        end_day = (_now_utc() + timedelta(days=1)).strftime("%Y-%m-%d")
        cache_key = (code, ktype_attr, session_key, start_day, end_day, bool(prepost))
        now_mono = time.monotonic()
        with self._lock:
            cached = self._history_cache.get(cache_key)
            if cached is not None and now_mono < cached[0]:
                return cached[1].copy()

        frames: list[pd.DataFrame] = []
        page_req_key = None
        with self._lock:
            ctx = self._ctx
            module = self._module
        for _ in range(_HISTORY_MAX_PAGES):
            self._limiter.wait()
            session_enum = getattr(module.Session, _SESSION_ATTRS.get(session_key, "ETH"))
            kwargs = dict(
                start=start_day,
                end=end_day,
                ktype=getattr(module.KLType, ktype_attr),
                autype=self._autype(),
                max_count=1000,
                page_req_key=page_req_key,
                extended_time=bool(prepost),
                session=session_enum,
            )
            ret, data, page_req_key = ctx.request_history_kline(code, **kwargs)
            if not _ret_ok(module, ret):
                err = _error_text(data)
                if session_key == "ALL" and (
                    "权限" in err or "permission" in err.lower() or "夜盘" in err
                ):
                    session_key = "ETH"
                    self._limiter.wait()
                    kwargs["session"] = getattr(module.Session, "ETH")
                    ret, data, page_req_key = ctx.request_history_kline(code, **kwargs)
                    if not _ret_ok(module, ret):
                        raise RuntimeError(f"Moomoo 历史 K 线获取失败：{data}")
                else:
                    raise RuntimeError(f"Moomoo 历史 K 线获取失败：{data}")
            frame = _normalize_bars(data, is_intraday)
            if not frame.empty:
                frames.append(frame)
            if not page_req_key:
                break
        if not frames:
            return _empty_bars()
        merged = pd.concat(frames)
        merged = merged.sort_index()
        merged = merged[~merged.index.duplicated(keep="last")]
        with self._lock:
            self._history_cache[cache_key] = (
                time.monotonic() + _HISTORY_CACHE_TTL_SECONDS,
                merged.copy(),
            )
        return merged

    def _merge_live(self, code: str, base_interval: str, frame: pd.DataFrame) -> pd.DataFrame:
        with self._lock:
            live = self._live_bars.get((code, base_interval))
            live = live.copy() if live is not None else None
        if live is None or live.empty:
            return frame
        if frame is None or frame.empty:
            return live
        merged = pd.concat([frame, live])
        merged = merged.sort_index()
        return merged[~merged.index.duplicated(keep="last")]

    def _collect_bars(
        self,
        symbol: str,
        interval: str,
        prepost: bool,
        ktype_attr: str,
        subtype_attr: str,
        resample_rule: str | None,
        base_interval: str,
        is_intraday: bool,
        code: str,
        target_start: datetime,
        realtime_capable: bool,
    ) -> tuple[pd.DataFrame, str | None]:
        cur_df = _empty_bars()
        method: str | None = None
        session_ok = False
        cur_fetched = False
        sub_key: tuple[str, str, str] | None = None
        if realtime_capable:
            sub_key, session_ok = self._acquire(
                code, base_interval, subtype_attr, prepost
            )
            try:
                if session_ok:
                    try:
                        cur_df = _normalize_bars(
                            self._get_cur_kline(code, ktype_attr), is_intraday
                        )
                    except Exception as exc:
                        if str(interval).lower() == "3m":
                            ktype_attr, subtype_attr, resample_rule = _FALLBACK_3M
                            base_interval = _KTYPE_TO_BASE_INTERVAL[ktype_attr]
                            cur_df = _normalize_bars(
                                self._get_cur_kline(code, ktype_attr), is_intraday
                            )
                        else:
                            raise RuntimeError(f"Moomoo 实时 K 线获取失败：{exc}") from exc
                    if cur_df is not None and not cur_df.empty:
                        cur_fetched = True
                        live_key = (code, base_interval)
                        prewarm = cur_df.tail(600)
                        with self._lock:
                            existing_live = self._live_bars.get(live_key)
                            if existing_live is not None and not existing_live.empty:
                                merged_live = pd.concat([existing_live, prewarm])
                                merged_live = merged_live.sort_index()
                                merged_live = merged_live[
                                    ~merged_live.index.duplicated(keep="last")
                                ]
                            else:
                                merged_live = prewarm
                            self._live_bars[live_key] = merged_live.tail(600)
                        cur_df = self._merge_live(code, base_interval, cur_df)
            finally:
                self._release(sub_key)

        needs_history = True
        if cur_fetched and not cur_df.empty:
            cutoff = pd.Timestamp(target_start).tz_localize(None)
            now_naive = pd.Timestamp(_now_utc()).tz_localize(None)
            req_days = max(1, (now_naive - cutoff).days)
            if is_intraday and req_days <= 4:
                if (
                    cur_df.index[-1] - cur_df.index[0] >= timedelta(hours=6)
                    and cur_df.index[0] <= cutoff + timedelta(days=4)
                ):
                    needs_history = False
            else:
                tol_days = 4 if not is_intraday else min(4, max(1, req_days // 3))
                if cur_df.index[0] <= cutoff + timedelta(days=tol_days):
                    needs_history = False

        frame = cur_df
        if needs_history:
            hist = self._fetch_history(
                code, ktype_attr, subtype_attr, prepost, target_start, is_intraday
            )
            if not hist.empty and not cur_df.empty:
                frame = pd.concat([hist, cur_df])
                frame = frame.sort_index()
                frame = frame[~frame.index.duplicated(keep="last")]
                method = "history+cur_kline"
            elif not hist.empty:
                frame = hist
                method = "history_kline"
            elif not cur_df.empty:
                frame = cur_df
                method = "cur_kline"
        else:
            frame = cur_df
            method = "cur_kline"

        if frame is None or frame.empty:
            raise RuntimeError(f"Moomoo OpenD 未返回 {symbol} {interval} 的 K 线数据。")

        if resample_rule:
            frame = _resample_ohlcv(frame, resample_rule)
        cutoff = pd.Timestamp(target_start).tz_localize(None)
        frame = frame[frame.index >= cutoff]
        frame = frame.sort_index()
        frame = frame[~frame.index.duplicated(keep="last")]
        return frame, method

    def fetch_ohlcv_with_meta(
        self,
        symbol: str,
        period: str = "6mo",
        interval: str = "1d",
        prepost: bool = False,
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        """Fetch K-line data from Moomoo, preferring zero-quota ``get_cur_kline``."""

        if not is_moomoo_kline_symbol(symbol):
            raise ValueError(f"{symbol} 不属于美股正股/ETF，无法使用 Moomoo OpenD K 线。")
        ktype_attr, subtype_attr, resample_rule, base_interval, is_intraday = _interval_plan(interval)
        code = to_moomoo_us_code(symbol)
        target_start = _period_start_dt(period)

        frame: pd.DataFrame | None = None
        method: str | None = None
        realtime_capable = False
        with self._fetch_lock:
            for attempt in range(2):
                try:
                    with self._lock:
                        self._ensure_connected_locked()
                    realtime_capable = self._realtime_flag()
                    frame, method = self._collect_bars(
                        symbol,
                        interval,
                        prepost,
                        ktype_attr,
                        subtype_attr,
                        resample_rule,
                        base_interval,
                        is_intraday,
                        code,
                        target_start,
                        realtime_capable,
                    )
                    break
                except Exception as exc:
                    if attempt == 0 and _is_connection_error(exc):
                        self.close()
                        continue
                    raise

        if frame is None:
            raise RuntimeError(f"Moomoo OpenD 未返回 {symbol} {interval} 的 K 线数据。")

        meta = {
            "source_used": "moomoo",
            "feed": "opend:LV2" if realtime_capable else "opend",
            "realtime_capable": bool(realtime_capable),
            "moomoo_method": method,
            "requested_period": str(period).strip().lower(),
            "effective_period": str(period).strip().lower(),
            "clamped": False,
            "fallback_reason": None,
            "qot_right": self._qot_right,
        }
        return frame.copy(), meta

    def fetch_ohlcv(
        self,
        symbol: str,
        period: str = "6mo",
        interval: str = "1d",
        prepost: bool = False,
    ) -> pd.DataFrame:
        df, _ = self.fetch_ohlcv_with_meta(
            symbol, period=period, interval=interval, prepost=prepost
        )
        return df

    # ---------------------------------------------------------------- push hub
    def add_stream_listener(
        self,
        symbol: str,
        interval: str,
        prepost: bool,
        loop: asyncio.AbstractEventLoop,
        queue: Any,
    ) -> int:
        """Subscribe a realtime listener and return a token for later removal."""

        if not is_moomoo_kline_symbol(symbol):
            raise ValueError(f"{symbol} 不属于美股正股/ETF，无法订阅 Moomoo 实时 K 线。")
        ktype_attr, subtype_attr, resample_rule, base_interval, is_intraday = _interval_plan(interval)
        code = to_moomoo_us_code(symbol)
        with self._lock:
            self._ensure_connected_locked()
            session_ok, session_key = self._ensure_subscription_locked(
                code, base_interval, subtype_attr, prepost
            )
            key = (code, subtype_attr, session_key)
            record = self._subs.get(key)
            if record is not None:
                record["ref_count"] = int(record.get("ref_count", 0)) + 1
                record["last_used"] = time.monotonic()
            self._listener_seq += 1
            token = self._listener_seq
            self._listeners[token] = {
                "symbol": str(symbol).strip().upper(),
                "code": code,
                "interval": str(interval).strip().lower(),
                "prepost": bool(prepost),
                "loop": loop,
                "queue": queue,
                "base_interval": base_interval,
                "resample_rule": resample_rule,
                "is_intraday": is_intraday,
                "sub_key": key if record is not None else None,
                "session_ok": session_ok,
            }
        return token

    def remove_stream_listener(self, token: int) -> None:
        with self._lock:
            info = self._listeners.pop(token, None)
        if info is None:
            return
        self._release(info.get("sub_key"))

    def _listeners_for(self, code: str, base_interval: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                info
                for info in self._listeners.values()
                if info.get("code") == code
                and info.get("base_interval") == base_interval
                and info.get("session_ok", True)
            ]

    def _handle_push(self, data: Any) -> None:
        if not isinstance(data, pd.DataFrame) or data.empty:
            return
        lower = {str(col).strip().lower(): col for col in data.columns}
        code_col = lower.get("code")
        if code_col is None:
            return
        for _, row in data.iterrows():
            code = str(row.get(code_col) or "").strip().upper()
            if not code:
                continue
            ktype_raw = row.get(lower.get("k_type")) if "k_type" in lower else None
            ktype_name = str(getattr(ktype_raw, "name", ktype_raw) or "")
            base_interval = _KTYPE_TO_BASE_INTERVAL.get(ktype_name)
            if base_interval is None:
                continue
            is_intraday = base_interval in INTRADAY_INTERVALS
            bar = _normalize_bars(pd.DataFrame([row]), is_intraday)
            if bar.empty:
                continue
            with self._lock:
                existing = self._live_bars.get((code, base_interval))
                merged = pd.concat([existing, bar]) if existing is not None else bar
                merged = merged.sort_index()
                merged = merged[~merged.index.duplicated(keep="last")].tail(600)
                self._live_bars[(code, base_interval)] = merged
            window = merged.tail(24)
            for listener in self._listeners_for(code, base_interval):
                self._dispatch_listener(listener, bar, window)

    def _dispatch_listener(
        self,
        listener: dict[str, Any],
        base_bar: pd.DataFrame,
        window: pd.DataFrame | None = None,
    ) -> None:
        try:
            resample_rule = listener.get("resample_rule")
            if resample_rule:
                source = window if window is not None else base_bar
                bar = _resample_ohlcv(source, resample_rule)
            else:
                bar = base_bar
            if bar.empty:
                return
            event = self._bar_event(bar.iloc[-1], bar.index[-1], bool(listener.get("is_intraday")))
            loop = listener.get("loop")
            queue = listener.get("queue")
            if loop is None or queue is None:
                return
            loop.call_soon_threadsafe(self._push_event, queue, event)
        except RuntimeError:
            logger.debug("Listener event loop is closed", exc_info=True)
        except Exception:
            logger.debug("Failed dispatching kline event", exc_info=True)

    @staticmethod
    def _bar_event(row: pd.Series, ts: pd.Timestamp, is_intraday: bool) -> dict[str, Any]:
        stamp = pd.Timestamp(ts)
        if is_intraday:
            time_value: Any = int(stamp.timestamp())
        else:
            time_value = stamp.strftime("%Y-%m-%d")
        return {
            "time": time_value,
            "open": float(row.get("Open")),
            "high": float(row.get("High")),
            "low": float(row.get("Low")),
            "close": float(row.get("Close")),
            "volume": float(row.get("Volume") or 0),
            "updated_at_utc": _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    @staticmethod
    def _push_event(queue: Any, event: dict[str, Any]) -> None:
        try:
            while True:
                try:
                    queue.put_nowait(event)
                    return
                except asyncio.QueueFull:
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
        except Exception:
            logger.debug("Dropping kline event", exc_info=True)

    # -------------------------------------------------------------------- status
    def status(self, refresh_quota: bool = False) -> dict[str, Any]:
        settings = self._current_settings()
        sdk_installed = detect_moomoo_sdks()
        result: dict[str, Any] = {
            "available": False,
            "connected": False,
            "sdk_installed": sdk_installed,
            "host": settings["host"],
            "port": settings["port"],
            "us_qot_right": "",
            "realtime_capable": False,
            "active_subs": 0,
            "max_subs": int(settings.get("max_subs", 40)),
            "sub_used": self._sub_used,
            "sub_remain": self._sub_remain,
            "history_used": self._history_used,
            "history_remain": self._history_remain,
            "error": "",
        }
        try:
            result["available"] = self.is_available()
            if result["available"]:
                with self._lock:
                    self._ensure_connected_locked()
                    result["connected"] = self._ctx is not None
                    self._refresh_quotas_locked(refresh_quota)
                    self.refresh_user_info()
                    result["us_qot_right"] = self._qot_right
                    result["realtime_capable"] = self._realtime_capable
                    result["active_subs"] = len(self._subs)
                    result["sub_used"] = self._sub_used
                    result["sub_remain"] = self._sub_remain
                    result["history_used"] = self._history_used
                    result["history_remain"] = self._history_remain
        except Exception as exc:
            result["error"] = str(exc) or type(exc).__name__
        return result

    def test(self, symbol: str = "SPY", interval: str = "15m") -> dict[str, Any]:
        """Verify Moomoo K-line access using ``get_cur_kline`` (zero history quota)."""

        start_mono = time.monotonic()
        result: dict[str, Any] = {
            "ok": False,
            "source": "moomoo",
            "symbol": str(symbol).strip().upper(),
            "interval": str(interval).strip().lower(),
            "bars": 0,
            "start": "",
            "end": "",
            "method": "cur_kline",
            "qot_right": self._qot_right,
            "us_qot_right": self._qot_right,
            "realtime_capable": bool(self._realtime_capable),
            "sub_used": self._sub_used,
            "sub_remain": self._sub_remain,
            "history_used": self._history_used,
            "history_remain": self._history_remain,
            "latency_ms": 0.0,
            "message": "",
            "error": "",
        }
        try:
            if not is_moomoo_kline_symbol(symbol):
                raise ValueError(f"{symbol} 不属于美股正股/ETF。")
            ktype_attr, subtype_attr, _, base_interval, is_intraday = _interval_plan(interval)
            code = to_moomoo_us_code(symbol)
            with self._lock:
                self._ensure_connected_locked()
                self.refresh_user_info()
            sub_key, session_ok = self._acquire(code, base_interval, subtype_attr, False)
            try:
                data = self._get_cur_kline(code, ktype_attr)
                df = _normalize_bars(data, is_intraday)
            finally:
                self._release(sub_key)
                with self._lock:
                    self._refresh_quotas_locked(True)
            if df.empty:
                raise RuntimeError("Moomoo 未返回 K 线数据（请检查代码、权限或交易时段）。")
            result.update(
                {
                    "ok": True,
                    "bars": int(len(df)),
                    "start": str(df.index[0]),
                    "end": str(df.index[-1]),
                    "qot_right": self._qot_right or result["qot_right"],
                    "message": f"{result['symbol']} {result['interval']} 拿到 {len(df)} 根 K 线 (Moomoo OpenD)",
                }
            )
        except Exception as exc:
            result["error"] = str(exc) or type(exc).__name__
        finally:
            result["us_qot_right"] = self._qot_right
            result["realtime_capable"] = bool(self._realtime_capable)
            result["sub_used"] = self._sub_used
            result["sub_remain"] = self._sub_remain
            result["history_used"] = self._history_used
            result["history_remain"] = self._history_remain
            result["latency_ms"] = round((time.monotonic() - start_mono) * 1000.0, 2)
        return result


def _safe_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _field_value(data: Any, key: str) -> Any:
    if data is None:
        return None
    if isinstance(data, dict):
        return data.get(key)
    try:
        if hasattr(data, "to_dict"):
            row = data.to_dict()
            if isinstance(row, dict):
                if key in row:
                    return row[key]
                for value in row.values():
                    if isinstance(value, dict) and key in value:
                        return value[key]
    except Exception:
        pass
    return getattr(data, key, None)


def _first_not_none(data: Any, *keys: str) -> Any:
    """Return the first value whose key resolves to something other than ``None``.

    Unlike ``a or b`` this preserves legitimate falsy values such as ``0``.
    """

    for key in keys:
        value = _field_value(data, key)
        if value is not None:
            return value
    return None


_MANAGER: MoomooKlineManager | None = None
_MANAGER_LOCK = RLock()


def get_moomoo_kline_manager() -> MoomooKlineManager:
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = MoomooKlineManager()
        return _MANAGER


def close_moomoo_kline_manager() -> None:
    global _MANAGER
    with _MANAGER_LOCK:
        manager = _MANAGER
        _MANAGER = None
    if manager is not None:
        manager.close()


def get_moomoo_kline_status(refresh_quota: bool = False) -> dict[str, Any]:
    return get_moomoo_kline_manager().status(refresh_quota=refresh_quota)


def test_moomoo_kline(symbol: str = "SPY", interval: str = "15m") -> dict[str, Any]:
    return get_moomoo_kline_manager().test(symbol=symbol, interval=interval)


def fetch_moomoo_ohlcv_with_meta(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    prepost: bool = False,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    return get_moomoo_kline_manager().fetch_ohlcv_with_meta(
        symbol, period=period, interval=interval, prepost=prepost
    )
