"""Individual stock news aggregation across Yahoo, Alpaca, Finnhub, Google News and SEC EDGAR."""

from __future__ import annotations

import concurrent.futures
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
import hashlib
import html as html_lib
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
import xml.etree.ElementTree as ET

import httpx
import yfinance as yf

from tvdot.market_data import _cache_get, _cache_set, get_data_source_settings, get_fundamentals
from tvdot import shuji as shuji_feed

# 薯鸡（shuji）需要 API Key，默认不启用：用户在设置里勾选或写入 NEWS_SOURCES 后才请求。
DEFAULT_SOURCES = ("yahoo", "alpaca", "finnhub", "google", "sec")
PROVIDER_PRIORITY = {"alpaca": 0, "finnhub": 1, "yahoo": 2, "google": 3, "shuji": 4}
# 这些源的编辑约定允许没有原文链接（薯鸡的「快讯八合一」天然无 URL）；其余源仍必须有 http(s) 链接。
URL_OPTIONAL_PROVIDERS = frozenset({"shuji"})
SEC_FORMS = {
    "8-K", "10-Q", "10-K", "6-K", "20-F", "S-1", "4", "SC 13D", "SC 13G", "144", "DEF 14A",
}
SEC_ITEM_LABELS = {
    "1.01": "重大协议",
    "2.02": "业绩发布",
    "2.05": "重组/裁员",
    "5.02": "高管变动",
    "7.01": "Reg FD 披露",
    "8.01": "其他事项",
}
DEFAULT_SEC_USER_AGENT = "us-stock-dot-kit/0.1 (contact: unset)"
SOURCE_TIMEOUT_SECONDS = 12.0
TRACKING_QUERY_KEYS = {
    "guccounter", "fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "yclid", "msclkid",
}
_TAG_PATTERNS: dict[str, tuple[str, ...]] = {
    "earnings": (
        r"\bearnings\b", r"\beps\b", r"\brevenue\b", r"\bquarterly results\b",
        r"\bbeats?\b", r"\bmisses?\b", "财报", "业绩",
    ),
    "guidance": (
        r"\bguidance\b", r"\boutlook\b", r"\bforecasts?\b", r"\braises guidance\b",
        r"\bcuts guidance\b", "指引",
    ),
    "analyst": (
        r"\bupgrades?\b", r"\bdowngrades?\b", r"\bprice target\b", r"\binitiates coverage\b",
        r"\boverweight\b", r"\bunderweight\b", "评级", "目标价",
    ),
    "mna": (
        r"\bacqui(?:re|res|red|sition)\b", r"\bmergers?\b", r"\bbuyouts?\b", r"\bstake\b",
        "收购", "并购",
    ),
    "legal": (
        r"\blawsuits?\b", r"\bprobes?\b", r"\binvestigations?\b", r"\bSEC charges\b",
        r"\bantitrust\b", r"\bsettlements?\b", "诉讼", "调查",
    ),
    "product": (
        r"\blaunch(?:es|ed)?\b", r"\bunveils?\b", r"\bnew chip\b", r"\bpartnerships?\b",
        r"\bcontracts?\b", "发布", "合作",
    ),
    "insider": (
        r"\binsiders?\b", r"\bform 4\b", r"\bsells? shares\b", r"\bbuys? shares\b",
        "增持", "减持",
    ),
    "capital": (
        r"\bdividends?\b", r"\bbuybacks?\b", r"\brepurchases?\b", r"\bofferings?\b",
        r"\bstock split\b", "分红", "回购", "拆股",
    ),
}
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


class _SourceSkipped(Exception):
    pass


class _SourceUnavailable(Exception):
    pass


class _RateLimiter:
    def __init__(self, max_calls: int, window_seconds: float) -> None:
        self.max_calls = max(1, int(max_calls))
        self.window_seconds = max(0.0, float(window_seconds))
        self._timestamps: list[float] = []
        self._lock = threading.Lock()

    def wait(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                self._timestamps = [ts for ts in self._timestamps if now - ts < self.window_seconds]
                if len(self._timestamps) < self.max_calls:
                    self._timestamps.append(now)
                    return
                delay = max(0.01, self.window_seconds - (now - self._timestamps[0]))
            time.sleep(delay)


_FINNHUB_LIMITER = _RateLimiter(55, 60.0)
_SEC_LIMITER = _RateLimiter(10, 1.0)
_SHORT_NAME_CACHE: dict[str, str | None] = {}
_SHORT_NAME_LOCK = threading.Lock()
NAME_LOOKUP_BUDGET_SECONDS = 4.0
NAME_RETRY_SECONDS = 900.0
_NAME_LOOKUPS: dict[str, concurrent.futures.Future[str | None]] = {}
_NAME_MISS_AT: dict[str, float] = {}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(lo, min(hi, parsed))


def _split_csv(value: Any, default: list[str]) -> list[str]:
    raw = str(value or "").strip()
    if not raw:
        return list(default)
    return [part.strip().lower() for part in raw.split(",") if part.strip()]


def get_news_settings() -> dict[str, Any]:
    data_settings = get_data_source_settings()
    sources = [src for src in _split_csv(os.getenv("NEWS_SOURCES"), list(DEFAULT_SOURCES)) if src in NEWS_PROVIDERS]
    if not sources:
        sources = list(DEFAULT_SOURCES)
    sec_user_agent = os.getenv("SEC_USER_AGENT", "").strip()
    return {
        "sources": sources,
        "default_days": _clamp_int(os.getenv("NEWS_DEFAULT_DAYS"), 7, 1, 30),
        "default_limit": _clamp_int(os.getenv("NEWS_DEFAULT_LIMIT"), 30, 1, 100),
        "cache_ttl_seconds": _clamp_int(os.getenv("NEWS_CACHE_TTL_SECONDS"), 300, 60, 3600),
        "google_zh": _env_bool("NEWS_GOOGLE_ZH", False),
        "finnhub_api_key": os.getenv("FINNHUB_API_KEY", "").strip(),
        "sec_user_agent": sec_user_agent or DEFAULT_SEC_USER_AGENT,
        "sec_user_agent_custom": bool(sec_user_agent),
        "alpaca_api_key": data_settings.get("alpaca_api_key", ""),
        "alpaca_api_secret": data_settings.get("alpaca_api_secret", ""),
        "sentiment_engine": os.getenv("NEWS_SENTIMENT_ENGINE", "lexicon").strip().lower() or "lexicon",
        "llm_summary": _env_bool("NEWS_LLM_SUMMARY", False),
        "shuji_api_key": os.getenv("SHUJI_API_KEY", "").strip(),
        "shuji_max_items": _clamp_int(
            os.getenv("SHUJI_MAX_ITEMS"), shuji_feed.MAX_ITEMS_DEFAULT, 1, shuji_feed.MAX_ITEMS_CAP
        ),
    }


def _normalize_symbol(symbol: str) -> str:
    text = str(symbol or "").strip().upper()
    if text.startswith("US."):
        text = text[3:]
    return text


def _iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_datetime_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{9,13}", text):
        return _parse_datetime_utc(int(text))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _strip_html(value: Any, limit: int = 600) -> str:
    text = html_lib.unescape(_HTML_TAG_RE.sub(" ", str(value or "")))
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text[:limit]


def _safe_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return text


def _check_blocked(resp: Any) -> str | None:
    status = int(getattr(resp, "status_code", 0) or 0)
    if status in {401, 403, 429}:
        return f"HTTP {status} 访问被限制"
    try:
        text = (resp.text or "").lower()
    except Exception:
        text = ""
    for marker in ("just a moment", "challenges.cloudflare.com", "captcha"):
        if marker in text:
            return f"访问被拦截（验证页：{marker}）"
    return None


def _base_item(
    *,
    provider: str,
    source_id: Any,
    kind: str,
    symbol: str,
    headline: str,
    summary: str,
    url: str,
    source: str,
    published: datetime,
    related: Any = None,
    image: Any = None,
    lang: str = "en",
) -> dict[str, Any]:
    clean_url = _safe_url(url)
    rid = str(source_id or "").strip()
    if not rid:
        rid = hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:16] if clean_url else ""
    related_list: list[str] = []
    if isinstance(related, (list, tuple, set)):
        for value in related:
            code = _normalize_symbol(str(value or ""))
            if code and code != symbol and code not in related_list:
                related_list.append(code)
    elif isinstance(related, str):
        for value in related.split(","):
            code = _normalize_symbol(value)
            if code and code != symbol and code not in related_list:
                related_list.append(code)
    return {
        "id": f"{provider}:{rid}" if rid else f"{provider}:{hashlib.sha1(headline.encode('utf-8')).hexdigest()[:16]}",
        "kind": kind,
        "symbol": symbol,
        "related": sorted(related_list),
        "headline": str(headline or "").strip(),
        "summary": _strip_html(summary),
        "url": clean_url,
        "source": str(source or provider).strip() or provider,
        "provider": provider,
        "providers": [provider],
        "published_at": _iso_utc(published),
        "image": _safe_url(image) or None,
        "lang": "zh" if lang == "zh" else "en",
        "tags": [],
        "sentiment": None,
        "sentiment_label": None,
        "zh_headline": None,
        "zh_summary": None,
        "llm_label": None,
    }


def _company_short_name(symbol: str) -> str | None:
    clean = _normalize_symbol(symbol)
    if not clean:
        return None
    with _SHORT_NAME_LOCK:
        if clean in _SHORT_NAME_CACHE:
            return _SHORT_NAME_CACHE[clean]
    result: str | None = None
    try:
        name = str((get_fundamentals(clean) or {}).get("name") or "").strip()
        name = re.sub(
            r"\b(?:corporation|corp|incorporated|inc|ltd|limited|holdings?|group|plc|co)\b\.?",
            " ",
            name,
            flags=re.IGNORECASE,
        )
        name = re.sub(r"[^\w\s&-]", " ", name)
        name = _WHITESPACE_RE.sub(" ", name).strip(" -&")
        if len(name) >= 3 and name.upper() != clean:
            result = name
    except Exception:
        result = None
    with _SHORT_NAME_LOCK:
        _SHORT_NAME_CACHE[clean] = result
    return result


def _tag_item(item: dict[str, Any]) -> list[str]:
    text = f"{item.get('headline', '')} {item.get('summary', '')}".lower()
    tags: list[str] = []
    for tag, patterns in _TAG_PATTERNS.items():
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns):
            tags.append(tag)
    if item.get("kind") == "filing" and "filing" not in tags:
        tags.append("filing")
    return tags


def _yahoo_symbol(symbol: str) -> str:
    return symbol.replace(".", "-")


def _fetch_yahoo(symbol: str, start: datetime, end: datetime, settings: dict[str, Any]) -> list[dict[str, Any]]:
    ticker = yf.Ticker(_yahoo_symbol(symbol))
    raw_items = getattr(ticker, "news", None) or []
    items: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        content = entry.get("content") if isinstance(entry.get("content"), dict) else None
        if content:
            content_type = str(content.get("contentType") or "").strip().upper()
            if content_type and content_type not in {"STORY", "VIDEO"}:
                continue
            title = content.get("title") or ""
            summary = content.get("summary") or content.get("description") or ""
            published = _parse_datetime_utc(content.get("pubDate"))
            provider = content.get("provider") if isinstance(content.get("provider"), dict) else {}
            publisher = str(provider.get("displayName") or "").strip()
            canonical = content.get("canonicalUrl") if isinstance(content.get("canonicalUrl"), dict) else {}
            click_through = content.get("clickThroughUrl") if isinstance(content.get("clickThroughUrl"), dict) else {}
            url = canonical.get("url") or click_through.get("url") or ""
            thumbnail = content.get("thumbnail") if isinstance(content.get("thumbnail"), dict) else {}
            image = thumbnail.get("originalUrl")
            source_id = content.get("id") or entry.get("id")
            related = content.get("relatedTickers") or []
        else:
            title = entry.get("title") or ""
            summary = entry.get("summary") or ""
            published = _parse_datetime_utc(entry.get("providerPublishTime"))
            publisher = str(entry.get("publisher") or "").strip()
            url = entry.get("link") or ""
            image = None
            source_id = entry.get("id") or entry.get("uuid")
            related = entry.get("relatedTickers") or []
        if not str(title).strip() or published is None:
            continue
        items.append(
            _base_item(
                provider="yahoo",
                source_id=source_id,
                kind="news",
                symbol=symbol,
                headline=title,
                summary=summary,
                url=url,
                source=publisher or "Yahoo Finance",
                published=published,
                related=related,
                image=image,
            )
        )
    return items


def _fetch_alpaca(symbol: str, start: datetime, end: datetime, settings: dict[str, Any]) -> list[dict[str, Any]]:
    api_key = str(settings.get("alpaca_api_key") or "").strip()
    api_secret = str(settings.get("alpaca_api_secret") or "").strip()
    if not api_key or not api_secret:
        raise _SourceSkipped("未配置 Alpaca Key")
    headers = {"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": api_secret}
    params = {
        "symbols": symbol,
        "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": 50,
        "sort": "desc",
        "include_content": "false",
    }
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        resp = client.get("https://data.alpaca.markets/v1beta1/news", headers=headers, params=params)
    blocked = _check_blocked(resp)
    if blocked:
        raise _SourceUnavailable(blocked)
    resp.raise_for_status()
    data = resp.json() or {}
    entries = data.get("news") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        entries = []
    items: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        published = _parse_datetime_utc(entry.get("created_at") or entry.get("updated_at"))
        if published is None or not str(entry.get("headline") or "").strip():
            continue
        images = entry.get("images") if isinstance(entry.get("images"), list) else []
        image = None
        for candidate in images:
            if isinstance(candidate, dict) and candidate.get("size") == "small":
                image = candidate.get("url")
                break
        if not image and images and isinstance(images[0], dict):
            image = images[0].get("url")
        related = entry.get("symbols") if isinstance(entry.get("symbols"), list) else []
        items.append(
            _base_item(
                provider="alpaca",
                source_id=entry.get("id"),
                kind="news",
                symbol=symbol,
                headline=entry.get("headline") or "",
                summary=entry.get("summary") or "",
                url=entry.get("url") or "",
                source=entry.get("source") or "Alpaca",
                published=published,
                related=related,
                image=image,
            )
        )
    return items


def _fetch_finnhub(symbol: str, start: datetime, end: datetime, settings: dict[str, Any]) -> list[dict[str, Any]]:
    api_key = str(settings.get("finnhub_api_key") or "").strip()
    if not api_key:
        raise _SourceSkipped("未配置 Finnhub Key")
    _FINNHUB_LIMITER.wait()
    params = {
        "symbol": symbol,
        "from": start.date().isoformat(),
        "to": end.date().isoformat(),
        "token": api_key,
    }
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        resp = client.get("https://finnhub.io/api/v1/company-news", params=params)
    blocked = _check_blocked(resp)
    if blocked:
        raise _SourceUnavailable(blocked)
    resp.raise_for_status()
    entries = resp.json() or []
    if not isinstance(entries, list):
        entries = []
    items: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        published = _parse_datetime_utc(entry.get("datetime"))
        if published is None or not str(entry.get("headline") or "").strip():
            continue
        items.append(
            _base_item(
                provider="finnhub",
                source_id=entry.get("id"),
                kind="news",
                symbol=symbol,
                headline=entry.get("headline") or "",
                summary=entry.get("summary") or "",
                url=entry.get("url") or "",
                source=entry.get("source") or "Finnhub",
                published=published,
                related=entry.get("related") or "",
                image=entry.get("image"),
            )
        )
    return items


def _company_name(symbol: str, timeout: float | None = None) -> str | None:
    """Company short name for building queries, waiting at most ``timeout`` seconds.

    The name comes from a fundamentals lookup that is slow, or unreachable, on some
    networks; a query must fall back to the ticker alone instead of blocking for it.
    """
    clean = _normalize_symbol(symbol)
    if not clean:
        return None
    with _SHORT_NAME_LOCK:
        if clean in _SHORT_NAME_CACHE:
            cached = _SHORT_NAME_CACHE[clean]
            if cached is not None:
                return cached
            # A miss is retried once the fundamentals cache behind it has expired.
            if time.monotonic() - _NAME_MISS_AT.setdefault(clean, time.monotonic()) < NAME_RETRY_SECONDS:
                return None
            _SHORT_NAME_CACHE.pop(clean, None)
            _NAME_MISS_AT.pop(clean, None)
        future = _NAME_LOOKUPS.get(clean)
        if future is None:
            future = concurrent.futures.Future()
            _NAME_LOOKUPS[clean] = future
            threading.Thread(
                target=_resolve_name, args=(clean, future), name=f"news-name-{clean}", daemon=True
            ).start()
    try:
        name = future.result(timeout=NAME_LOOKUP_BUDGET_SECONDS if timeout is None else timeout)
    except concurrent.futures.TimeoutError:
        return None
    except Exception:
        name = None
    with _SHORT_NAME_LOCK:
        _NAME_LOOKUPS.pop(clean, None)
    return name


def _resolve_name(symbol: str, future: concurrent.futures.Future[str | None]) -> None:
    try:
        name = _company_short_name(symbol)
    except Exception as exc:
        future.set_exception(exc)
        return
    with _SHORT_NAME_LOCK:
        if name is None:
            _NAME_MISS_AT[symbol] = time.monotonic()
        else:
            _NAME_MISS_AT.pop(symbol, None)
    future.set_result(name)


def _google_query(symbol: str, days: int) -> str:
    short_name = _company_name(symbol)
    if short_name:
        return f'("{symbol}" OR "{short_name}") stock when:{days}d'
    return f'"{symbol}" stock when:{days}d'


def _google_items(
    client: httpx.Client,
    query: str,
    *,
    symbol: str,
    lang: str,
    hl: str,
    gl: str,
    ceid: str,
) -> list[dict[str, Any]]:
    params = {"q": query, "hl": hl, "gl": gl, "ceid": ceid}
    resp = client.get("https://news.google.com/rss/search", params=params)
    blocked = _check_blocked(resp)
    if blocked:
        raise _SourceUnavailable(blocked)
    resp.raise_for_status()
    try:
        root = ET.fromstring(resp.text or "")
    except ET.ParseError as exc:
        raise RuntimeError(f"RSS 解析失败: {exc}") from exc
    items: list[dict[str, Any]] = []
    for node in root.findall(".//channel/item"):
        title = (node.findtext("title") or "").strip()
        source = (node.findtext("source") or "").strip()
        if source and title.endswith(f" - {source}"):
            title = title[: -(len(source) + 3)].strip()
        elif not source and " - " in title:
            title, source = title.rsplit(" - ", 1)
        published = _parse_datetime_utc(node.findtext("pubDate"))
        link = (node.findtext("link") or "").strip()
        guid = (node.findtext("guid") or link).strip()
        if not title or published is None:
            continue
        items.append(
            _base_item(
                provider="google",
                source_id=guid,
                kind="news",
                symbol=symbol,
                headline=title,
                summary="",
                url=link,
                source=source or "Google News",
                published=published,
                lang=lang,
            )
        )
    return items


def _fetch_google(symbol: str, start: datetime, end: datetime, settings: dict[str, Any]) -> list[dict[str, Any]]:
    days = _clamp_int(round((end - start).total_seconds() / 86400), 7, 1, 30)
    query = _google_query(symbol, days)
    items: list[dict[str, Any]] = []
    # Stays under SOURCE_TIMEOUT_SECONDS together with the name lookup budget.
    with httpx.Client(timeout=8.0, follow_redirects=True) as client:
        items.extend(
            _google_items(
                client, query, symbol=symbol, lang="en", hl="en-US", gl="US", ceid="US:en",
            )
        )
        if settings.get("google_zh"):
            items.extend(
                _google_items(
                    client, query, symbol=symbol, lang="zh", hl="zh-CN", gl="CN", ceid="CN:zh-Hans",
                )
            )
    return items


def _is_us_equity(symbol: str) -> bool:
    text = _normalize_symbol(symbol)
    if not text:
        return False
    if text.endswith("-USD") or text.startswith("^") or "=" in text:
        return False
    if text.startswith(("HK.", "SH.", "SZ.")):
        return False
    return True


def _sec_lookup_cik(client: httpx.Client, symbol: str, headers: dict[str, str]) -> int | None:
    mapping = _cache_get(("sec_cik",))
    if mapping is None:
        resp = client.get("https://www.sec.gov/files/company_tickers.json", headers=headers)
        blocked = _check_blocked(resp)
        if blocked:
            raise _SourceUnavailable(blocked)
        resp.raise_for_status()
        payload = resp.json() or {}
        mapping = {}
        if isinstance(payload, dict):
            for entry in payload.values():
                if not isinstance(entry, dict):
                    continue
                ticker = str(entry.get("ticker") or "").strip().upper()
                cik = entry.get("cik_str")
                if ticker and isinstance(cik, int):
                    mapping[ticker] = cik
        _cache_set(("sec_cik",), mapping, 86400)
    for candidate in (symbol, symbol.replace(".", "-"), symbol.replace("-", ".")):
        cik = mapping.get(candidate.upper()) if isinstance(mapping, dict) else None
        if isinstance(cik, int):
            return cik
    return None


def _sec_headline(form: str, items: str) -> str:
    labels: list[str] = []
    for raw in str(items or "").split(","):
        code = raw.strip()
        label = SEC_ITEM_LABELS.get(code)
        if label:
            labels.append(f"{code} {label}")
    if labels:
        return f"{form}：{'、'.join(labels)}"
    return form


def _fetch_sec(symbol: str, start: datetime, end: datetime, settings: dict[str, Any]) -> list[dict[str, Any]]:
    if not _is_us_equity(symbol):
        raise _SourceSkipped("非美股代码，跳过 SEC")
    headers = {"User-Agent": settings.get("sec_user_agent") or DEFAULT_SEC_USER_AGENT}
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        cik = _sec_lookup_cik(client, symbol, headers)
        if cik is None:
            raise _SourceSkipped("未找到 SEC CIK")
        _SEC_LIMITER.wait()
        resp = client.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", headers=headers)
    blocked = _check_blocked(resp)
    if blocked:
        raise _SourceUnavailable(blocked)
    resp.raise_for_status()
    data = resp.json() or {}
    recent = ((data.get("filings") or {}).get("recent") or {}) if isinstance(data, dict) else {}
    forms = recent.get("form") or []
    filing_dates = recent.get("filingDate") or []
    acceptances = recent.get("acceptanceDateTime") or []
    accessions = recent.get("accessionNumber") or []
    documents = recent.get("primaryDocument") or []
    descriptions = recent.get("primaryDocDescription") or []
    items_field = recent.get("items") or []
    count = min(
        len(forms), len(filing_dates), len(accessions), len(documents),
        len(acceptances) if acceptances else len(forms),
        len(descriptions) if descriptions else len(forms),
        len(items_field) if items_field else len(forms),
    )
    items: list[dict[str, Any]] = []
    for index in range(count):
        form = str(forms[index] or "").strip()
        if form not in SEC_FORMS:
            continue
        acceptance = acceptances[index] if index < len(acceptances) else ""
        published = _parse_datetime_utc(acceptance)
        if published is None:
            published = _parse_datetime_utc(f"{filing_dates[index]}T00:00:00Z")
        if published is None or published < start or published > end + timedelta(minutes=5):
            continue
        accession = str(accessions[index] or "").strip()
        document = str(documents[index] or "").strip()
        if not accession or not document:
            continue
        description = str(descriptions[index] or "").strip() if index < len(descriptions) else ""
        raw_items = str(items_field[index] or "").strip() if index < len(items_field) else ""
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"
        items.append(
            _base_item(
                provider="sec",
                source_id=accession,
                kind="filing",
                symbol=symbol,
                headline=_sec_headline(form, raw_items),
                summary=description,
                url=url,
                source="SEC EDGAR",
                published=published,
            )
        )
    return items


def _fetch_shuji(
    symbol: str, start: datetime, end: datetime, settings: dict[str, Any]
) -> list[dict[str, Any]]:
    """薯鸡是全局中文新闻流：叶子模块维护本地缓冲，这里只做按 symbol 取数与字段包装。"""
    if not str(settings.get("shuji_api_key") or "").strip():
        raise _SourceSkipped("未配置 SHUJI_API_KEY")
    # 英短名只是加分项：最多等 0.5 秒，不能让它把 12 秒的源预算吃光。
    short_name = _company_name(symbol, timeout=0.5)
    try:
        records = shuji_feed.fetch_items(
            symbol,
            start,
            end,
            settings,
            extra_names=[short_name] if short_name else [],
            refresh=bool(settings.get("refresh")),
        )
    except shuji_feed.ShujiNotConfigured as exc:
        raise _SourceSkipped(str(exc)) from None
    except (shuji_feed.ShujiAuthError, shuji_feed.ShujiUnavailable) as exc:
        raise _SourceUnavailable(str(exc)) from None
    return [
        _base_item(
            provider="shuji",
            source_id=record.id,
            kind="news",
            symbol=symbol,
            headline=record.title,
            summary=record.summary,
            url=record.url,
            source=record.source,
            published=record.published,
            lang=record.lang,
        )
        for record in records
    ]


NEWS_PROVIDERS: dict[str, Callable[[str, datetime, datetime, dict[str, Any]], list[dict[str, Any]]]] = {
    "yahoo": _fetch_yahoo,
    "alpaca": _fetch_alpaca,
    "finnhub": _fetch_finnhub,
    "google": _fetch_google,
    "sec": _fetch_sec,
    "shuji": _fetch_shuji,
}


def _run_provider(
    provider: str,
    fetch: Callable[[str, datetime, datetime, dict[str, Any]], list[dict[str, Any]]],
    symbol: str,
    start: datetime,
    end: datetime,
    settings: dict[str, Any],
    days: int,
    refresh: bool,
) -> tuple[str, list[dict[str, Any]], str, int, str]:
    started = time.monotonic()
    cache_key = ("news", provider, symbol, days)
    try:
        if not refresh:
            cached = _cache_get(cache_key)
            if cached is not None:
                return ("ok", deepcopy(cached), "", int((time.monotonic() - started) * 1000), "缓存")
        items = fetch(symbol, start, end, dict(settings, refresh=refresh))
        ttl = int(settings.get("cache_ttl_seconds", 300))
        if provider == "google":
            ttl = max(ttl, 600)
        _cache_set(cache_key, deepcopy(items), ttl)
        return ("ok", items, "", int((time.monotonic() - started) * 1000), "")
    except _SourceSkipped as exc:
        return ("skipped", [], str(exc), int((time.monotonic() - started) * 1000), "")
    except _SourceUnavailable as exc:
        return ("unavailable", [], str(exc), int((time.monotonic() - started) * 1000), "")
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        return ("error", [], message, int((time.monotonic() - started) * 1000), "")


def _normalize_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    pairs = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        low = key.lower()
        if low.startswith("utm_") or low in TRACKING_QUERY_KEYS:
            continue
        pairs.append((key, value))
    pairs.sort()
    query = urlencode(pairs)
    path = parsed.path.rstrip("/")
    suffix = f"?{query}" if query else ""
    return f"{host}{path}{suffix}"


def _normalize_title(title: str) -> str:
    text = str(title or "").strip().lower()
    if " - " in text:
        text = text.rsplit(" - ", 1)[0]
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _title_similar(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return SequenceMatcher(None, left, right).ratio() >= 0.90


def _merge_news(primary: dict[str, Any], secondary: dict[str, Any]) -> dict[str, Any]:
    if PROVIDER_PRIORITY.get(secondary.get("provider", ""), 99) < PROVIDER_PRIORITY.get(
        primary.get("provider", ""), 99
    ):
        primary, secondary = secondary, primary
    merged = dict(primary)
    merged["providers"] = sorted(set(primary.get("providers") or []) | set(secondary.get("providers") or []))
    merged["related"] = sorted(set(primary.get("related") or []) | set(secondary.get("related") or []))
    if not merged.get("summary"):
        merged["summary"] = secondary.get("summary") or ""
    if not merged.get("image"):
        merged["image"] = secondary.get("image")
    return merged


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    news_items = sorted(
        (item for item in items if item.get("kind") == "news"),
        key=lambda item: item.get("published_at", ""),
    )
    filings = [item for item in items if item.get("kind") != "news"]
    merged: list[dict[str, Any]] = []
    parsed_times: list[datetime | None] = []
    window = timedelta(hours=48)
    for item in news_items:
        item_time = _parse_datetime_utc(item.get("published_at"))
        url_key = _normalize_url(item.get("url", ""))
        title_key = _normalize_title(item.get("headline", ""))
        match_index: int | None = None
        for index in range(len(merged) - 1, -1, -1):
            candidate_time = parsed_times[index]
            if item_time and candidate_time and item_time - candidate_time > window:
                break
            candidate = merged[index]
            candidate_url = _normalize_url(candidate.get("url", ""))
            if url_key and candidate_url and url_key == candidate_url:
                match_index = index
                break
            candidate_title = _normalize_title(candidate.get("headline", ""))
            if _title_similar(title_key, candidate_title):
                match_index = index
                break
        if match_index is None:
            merged.append(item)
            parsed_times.append(item_time)
        else:
            merged[match_index] = _merge_news(merged[match_index], item)
            parsed_times[match_index] = _parse_datetime_utc(merged[match_index].get("published_at"))
    return merged + filings


def _filter_items(items: list[dict[str, Any]], start: datetime, end: datetime) -> list[dict[str, Any]]:
    latest = end + timedelta(minutes=5)
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if not str(item.get("headline") or "").strip():
            continue
        raw_url = str(item.get("url") or "").strip()
        clean_url = _safe_url(raw_url)
        if raw_url and not clean_url:
            continue  # 明确给了非法链接（javascript: 等）就丢弃，不降级成无链接条目
        if not clean_url and item.get("provider") not in URL_OPTIONAL_PROVIDERS:
            continue
        published = _parse_datetime_utc(item.get("published_at"))
        if published is None or published < start or published > latest:
            continue
        result.append(item)
    return result


def fetch_news(
    symbol: str,
    days: int | None = None,
    limit: int | None = None,
    sources: list[str] | None = None,
    *,
    refresh: bool = False,
    with_sentiment: bool = True,
) -> dict[str, Any]:
    settings = get_news_settings()
    clean_symbol = _normalize_symbol(symbol)
    clean_days = _clamp_int(days if days is not None else settings["default_days"], 7, 1, 30)
    clean_limit = _clamp_int(limit if limit is not None else settings["default_limit"], 30, 1, 100)
    source_list: list[str] = []
    if sources is None:
        source_list = list(settings["sources"])
    else:
        for value in sources:
            provider = str(value or "").strip().lower()
            if provider in NEWS_PROVIDERS and provider not in source_list:
                source_list.append(provider)

    fetched_at = datetime.now(timezone.utc)
    if not clean_symbol:
        return {
            "symbol": "",
            "items": [],
            "meta": {
                "fetched_at": _iso_utc(fetched_at),
                "cached": False,
                "days": clean_days,
                "limit": clean_limit,
                "sources": {},
            },
        }

    merged_key = ("news", "merged", clean_symbol, clean_days, tuple(sorted(source_list)))
    if not refresh:
        cached_result = _cache_get(merged_key)
        if cached_result is not None:
            result = deepcopy(cached_result)
            result["meta"]["cached"] = True
            return result

    start = fetched_at - timedelta(days=clean_days)
    # 源数量会随用户启用而增加；固定 5 个 worker 会让第 6 个源排队等到 12s 超时。
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=max(5, len(source_list)))
    futures: dict[concurrent.futures.Future, str] = {}
    for provider in source_list:
        fetch = NEWS_PROVIDERS[provider]
        futures[executor.submit(
            _run_provider,
            provider,
            fetch,
            clean_symbol,
            start,
            fetched_at,
            settings,
            clean_days,
            refresh,
        )] = provider
    done, not_done = concurrent.futures.wait(futures, timeout=SOURCE_TIMEOUT_SECONDS)
    for future in not_done:
        future.cancel()
    executor.shutdown(wait=False, cancel_futures=True)

    items: list[dict[str, Any]] = []
    source_meta: dict[str, dict[str, Any]] = {}
    for future in done:
        provider = futures[future]
        try:
            status, provider_items, error, elapsed_ms, note = future.result()
        except Exception as exc:
            status, provider_items, error, elapsed_ms, note = (
                "error", [], str(exc) or type(exc).__name__, int(SOURCE_TIMEOUT_SECONDS * 1000), "",
            )
        if status == "ok":
            items.extend(provider_items)
        entry: dict[str, Any] = {
            "status": status,
            "count": len(provider_items) if status == "ok" else 0,
            "error": error,
            "elapsed_ms": elapsed_ms,
        }
        if note:
            entry["note"] = note
        if provider == "sec" and not settings.get("sec_user_agent_custom"):
            entry["note"] = "未配置 SEC_USER_AGENT，使用默认 UA；建议配置含邮箱的 UA"
        if provider == "shuji" and status == "ok":
            # 薯鸡只覆盖本地缓冲里的时间窗；写清楚漏斗才不会让「0 条」看起来像接入坏了。
            entry["note"] = shuji_feed.coverage_note()
        source_meta[provider] = entry
    for future, provider in futures.items():
        if future in done:
            continue
        source_meta[provider] = {
            "status": "error",
            "count": 0,
            "error": f"超时（{int(SOURCE_TIMEOUT_SECONDS)} 秒）",
            "elapsed_ms": int(SOURCE_TIMEOUT_SECONDS * 1000),
        }

    filtered = _filter_items(items, start, fetched_at)
    merged_items = _dedupe(filtered)
    for item in merged_items:
        item["tags"] = _tag_item(item)
    merged_items.sort(key=lambda item: item.get("published_at", ""), reverse=True)
    merged_items = merged_items[:clean_limit]

    if with_sentiment:
        try:
            from tvdot.sentiment import annotate_news

            annotate_news(merged_items)
        except ImportError:
            pass

    result = {
        "symbol": clean_symbol,
        "items": merged_items,
        "meta": {
            "fetched_at": _iso_utc(fetched_at),
            "cached": False,
            "days": clean_days,
            "limit": clean_limit,
            "sources": source_meta,
        },
    }
    _cache_set(merged_key, deepcopy(result), settings["cache_ttl_seconds"])
    return result


def test_news_provider(provider: str, symbol: str = "AAPL") -> dict[str, Any]:
    name = str(provider or "").strip().lower()
    if name not in NEWS_PROVIDERS:
        return {"ok": False, "message": f"未知新闻源: {name}", "count": 0}
    if name == "shuji":
        # 通用「取 5 条」会因当日无命中而误报「没数据」；直接验连接才知道 Key 是否有效。
        result = shuji_feed.test_connection(get_news_settings())
        return {"ok": bool(result.get("ok")), "message": str(result.get("message") or ""), "count": 0}
    result = fetch_news(symbol, 7, 5, [name], refresh=True, with_sentiment=False)
    meta = (result.get("meta", {}).get("sources") or {}).get(name) or {}
    status = meta.get("status", "error")
    count = int(meta.get("count") or 0)
    if status == "ok":
        message = f"已获取 {count} 条"
    elif status == "skipped":
        message = meta.get("error") or "已跳过"
    elif status == "unavailable":
        message = f"源不可用: {meta.get('error') or ''}".strip()
    else:
        message = meta.get("error") or "请求失败"
    return {"ok": status == "ok", "message": message, "count": count}


def _markdown_cell(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def format_news_markdown(
    news_result: dict[str, Any],
    social_result: dict[str, Any] | None = None,
    sentiment_index: dict[str, Any] | None = None,
) -> str:
    symbol = str((news_result or {}).get("symbol") or "").strip().upper()
    items = (news_result or {}).get("items") or []
    lines = [f"## {symbol or '股票'} 新闻资讯", ""]
    if sentiment_index:
        value = sentiment_index.get("value")
        label = sentiment_index.get("label") or "样本不足"
        display = f"{value} / 100（{label}）" if value is not None else "样本不足"
        lines.extend([
            f"**情绪指数（参考）**：{display}",
            f"> {sentiment_index.get('disclaimer') or '情绪指数仅供参考，不计入技术综合评分，不构成投资建议。'}",
            "",
        ])
    if not items:
        lines.append("暂无新闻。")
    else:
        lines.extend([
            "| 时间 (UTC) | 来源 | 标题 | 标签 | 情绪 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ])
        for item in items:
            title = item.get("zh_headline") or item.get("headline") or ""
            url = _safe_url(item.get("url"))
            title_text = f"[{_markdown_cell(title)}]({url})" if url else _markdown_cell(title)
            tags = ", ".join(item.get("tags") or []) or "-"
            lines.append(
                f"| {_markdown_cell(item.get('published_at'))} | {_markdown_cell(item.get('source'))} | "
                f"{title_text} | {_markdown_cell(tags)} | {_markdown_cell(item.get('sentiment_label') or '-')} |"
            )
    posts = (social_result or {}).get("posts") or []
    if posts:
        lines.extend(["", "### Reddit 热帖 Top 5", ""])
        for post in posts[:5]:
            url = _safe_url(post.get("url"))
            title = _markdown_cell(post.get("title"))
            title_text = f"[{title}]({url})" if url else title
            lines.append(
                f"- r/{_markdown_cell(post.get('community'))} · 👍{int(post.get('likes') or 0)} · "
                f"💬{int(post.get('comments') or 0)} · {title_text}"
            )
    return "\n".join(lines)
