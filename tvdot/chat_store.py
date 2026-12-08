"""Persist AI Copilot conversations per US (Eastern Time) trading date.

The Copilot sidebar keeps one independent chat window per US stock trading
day.  Sessions live in a small JSON document (``outputs/copilot_sessions.json``
by default) and are written atomically so concurrent readers never observe a
partial file.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

US_EASTERN = ZoneInfo("America/New_York")
DEFAULT_STORE_PATH = Path(__file__).resolve().parent.parent / "outputs" / "copilot_sessions.json"
_WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STORE_LOCK = Lock()
_PREVIEW_LIMIT = 120


def get_current_us_trading_date(now: datetime | None = None) -> dict[str, Any]:
    """Resolve the current US trading date in ``America/New_York``.

    Weekends fall back to the most recent Friday.  Naive datetimes are treated
    as UTC so callers can pass either an aware instant or ``datetime.utcnow``.
    """

    if now is None:
        moment = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        moment = now.replace(tzinfo=timezone.utc)
    else:
        moment = now
    now_et = moment.astimezone(US_EASTERN)

    trading_day: date = now_et.date()
    is_weekend_fallback = False
    if now_et.weekday() == 5:  # Saturday -> Friday
        trading_day -= timedelta(days=1)
        is_weekend_fallback = True
    elif now_et.weekday() == 6:  # Sunday -> Friday
        trading_day -= timedelta(days=2)
        is_weekend_fallback = True

    return {
        "trading_date": trading_day.isoformat(),
        "et_time": now_et.strftime("%Y-%m-%d %H:%M ET"),
        "weekday_zh": _WEEKDAY_ZH[trading_day.weekday()],
        "is_weekend_fallback": is_weekend_fallback,
    }


def normalize_trading_date(date_str: str | None) -> str:
    """Return a validated ``YYYY-MM-DD`` trading date (defaults to today)."""

    if date_str is None or not str(date_str).strip():
        return get_current_us_trading_date()["trading_date"]
    cleaned = str(date_str).strip()
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError(f"美股交易日须为 YYYY-MM-DD 格式: {cleaned!r}")
    try:
        parsed = datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"无效的美股交易日: {cleaned!r}") from exc
    return parsed.isoformat()


def _empty_store() -> dict[str, Any]:
    return {"sessions": {}}


def _load_unlocked(store_path: Path) -> dict[str, Any]:
    path = Path(store_path)
    if not path.is_file():
        return _empty_store()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_store()
    if not isinstance(payload, dict):
        return _empty_store()
    sessions = payload.get("sessions")
    if not isinstance(sessions, dict):
        payload["sessions"] = {}
    return payload


def _save_unlocked(store_path: Path, payload: dict[str, Any]) -> None:
    path = Path(store_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    temp_path: Path | None = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, delete=False) as temp:
            temp.write(encoded)
            temp.flush()
            os.fsync(temp.fileno())
            temp_path = Path(temp.name)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _empty_session(trading_date: str) -> dict[str, Any]:
    return {
        "trading_date": trading_date,
        "created_at": "",
        "updated_at": "",
        "symbols": [],
        "messages": [],
    }


def _session_summary(session: dict[str, Any], *, current_date: str) -> dict[str, Any]:
    messages = session.get("messages")
    messages = messages if isinstance(messages, list) else []
    preview = ""
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        content = str(message.get("content") or "").strip()
        if content:
            preview = " ".join(content.split())[:_PREVIEW_LIMIT]
            break
    trading_date = str(session.get("trading_date") or "")
    symbols = session.get("symbols")
    return {
        "trading_date": trading_date,
        "message_count": len(messages),
        "symbols": [str(s) for s in symbols] if isinstance(symbols, list) else [],
        "preview": preview,
        "updated_at": str(session.get("updated_at") or ""),
        "is_current": trading_date == current_date,
    }


def list_sessions(store_path: Path = DEFAULT_STORE_PATH) -> dict[str, Any]:
    """Return the trading-day window list plus the current ET date metadata."""

    current = get_current_us_trading_date()
    current_date = current["trading_date"]
    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
    raw_sessions = payload.get("sessions")
    raw_sessions = raw_sessions if isinstance(raw_sessions, dict) else {}

    summaries: list[dict[str, Any]] = []
    for key, session in raw_sessions.items():
        if not isinstance(session, dict):
            continue
        normalized = {**session, "trading_date": str(session.get("trading_date") or key)}
        summaries.append(_session_summary(normalized, current_date=current_date))
    summaries.sort(key=lambda item: item["trading_date"], reverse=True)

    current_summary = next((item for item in summaries if item["trading_date"] == current_date), None)
    if current_summary is None:
        current_summary = _session_summary(_empty_session(current_date), current_date=current_date)
    summaries = [current_summary, *(item for item in summaries if item["trading_date"] != current_date)]

    return {
        "current_trading_date": current_date,
        "et_time": current["et_time"],
        "weekday_zh": current["weekday_zh"],
        "is_weekend_fallback": current["is_weekend_fallback"],
        "sessions": summaries,
    }


def get_session(store_path: Path = DEFAULT_STORE_PATH, trading_date: str | None = None) -> dict[str, Any]:
    """Return the complete message history for one trading-day window."""

    normalized_date = normalize_trading_date(trading_date)
    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
    session = payload["sessions"].get(normalized_date)
    if not isinstance(session, dict):
        return _empty_session(normalized_date)

    messages = session.get("messages")
    symbols = session.get("symbols")
    return {
        "trading_date": str(session.get("trading_date") or normalized_date),
        "created_at": str(session.get("created_at") or ""),
        "updated_at": str(session.get("updated_at") or ""),
        "symbols": [str(s) for s in symbols] if isinstance(symbols, list) else [],
        "messages": [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else [],
    }


def append_turn(
    store_path: Path = DEFAULT_STORE_PATH,
    trading_date: str | None = None,
    *,
    user_content: str,
    assistant_content: str,
    steps: list[str] | None = None,
    symbol: str = "",
    interval: str = "1d",
) -> dict[str, Any]:
    """Append one user/assistant turn to a trading-day window."""

    normalized_date = normalize_trading_date(trading_date)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_symbol = (symbol or "").strip().upper()
    clean_interval = (interval or "1d").strip().lower() or "1d"
    step_list = [str(step) for step in (steps or []) if str(step).strip()]

    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
        sessions = payload["sessions"]
        session = sessions.get(normalized_date)
        if not isinstance(session, dict):
            session = _empty_session(normalized_date)
            sessions[normalized_date] = session

        if not session.get("created_at"):
            session["created_at"] = timestamp
        message_symbols = session.get("symbols")
        if not isinstance(message_symbols, list):
            message_symbols = []
            session["symbols"] = message_symbols
        if clean_symbol and clean_symbol not in message_symbols:
            message_symbols.append(clean_symbol)

        messages = session.get("messages")
        if not isinstance(messages, list):
            messages = []
            session["messages"] = messages
        messages.append(
            {
                "role": "user",
                "content": user_content,
                "symbol": clean_symbol,
                "interval": clean_interval,
                "ts": timestamp,
            }
        )
        messages.append(
            {
                "role": "assistant",
                "content": assistant_content,
                "steps": step_list,
                "symbol": clean_symbol,
                "interval": clean_interval,
                "ts": timestamp,
            }
        )
        session["updated_at"] = timestamp
        _save_unlocked(store_path, payload)
        return {
            "trading_date": str(session.get("trading_date") or normalized_date),
            "created_at": str(session.get("created_at") or ""),
            "updated_at": str(session.get("updated_at") or ""),
            "symbols": [str(s) for s in message_symbols],
            "messages": [m for m in messages if isinstance(m, dict)],
        }


def clear_session(store_path: Path = DEFAULT_STORE_PATH, trading_date: str | None = None) -> bool:
    """Delete a trading-day window. Returns True when it existed."""

    normalized_date = normalize_trading_date(trading_date)
    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
        existed = payload["sessions"].pop(normalized_date, None) is not None
        if existed:
            _save_unlocked(store_path, payload)
        return existed
