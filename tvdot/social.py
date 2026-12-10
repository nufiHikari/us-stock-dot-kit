"""Reddit social sentiment aggregation with placeholder providers for X / xAI / StockTwits."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import math
import os
import re
import threading
import time
from typing import Any, Protocol

import httpx

from tvdot.market_data import _cache_get, _cache_set
from tvdot.news import _company_short_name, _normalize_symbol
from tvdot.sentiment import annotate_social

REDDIT_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_SEARCH_URL = "https://oauth.reddit.com/r/{subreddits}/search"
DEFAULT_USER_AGENT = "linux:us-stock-dot-kit:0.1 (by /u/unknown)"
DEFAULT_SUBREDDITS = "wallstreetbets,stocks,investing,StockMarket,options"
PLACEHOLDER_PROVIDERS = ("x", "xai", "stocktwits")
PROMO_MARKERS = ("discord.gg", "telegram", "t.me/", "join my", "free signals", "pump")
STOPWORD_TICKERS = {
    "AI", "ALL", "NOW", "IT", "ON", "OR", "AT", "BE", "SO", "GO", "PM", "AM", "DD", "CEO",
    "CFO", "USA", "US", "ETF", "IPO", "OK", "NO", "YES", "FOR", "THE", "AND", "OUT", "NEW",
    "ONE", "TWO", "BIG", "LOW", "HIGH", "BUY", "SELL", "HOLD", "LONG", "SHORT", "ANY", "CAN",
}
_CASHTAG_RE = re.compile(r"\$([A-Z]{1,5})\b")
_WHITESPACE_RE = re.compile(r"\s+")

_TOKEN_CACHE: dict[str, tuple[float, str]] = {}
_TOKEN_LOCK = threading.Lock()


class _SocialSkipped(Exception):
    pass


class _SocialUnavailable(Exception):
    pass


class SocialProvider(Protocol):
    name: str

    def fetch(self, symbol: str, settings: dict[str, Any]) -> list[dict[str, Any]]: ...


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


_REDDIT_LIMITER = _RateLimiter(90, 60.0)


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
    return [part.strip() for part in raw.split(",") if part.strip()]


def get_social_settings() -> dict[str, Any]:
    raw_sources = os.getenv("SOCIAL_SOURCES", "reddit").strip().lower()
    if raw_sources == "off":
        sources: list[str] = []
    else:
        sources = [src for src in _split_csv(raw_sources, ["reddit"]) if src in SOCIAL_PROVIDERS]
        if not sources:
            sources = ["reddit"]
    return {
        "sources": sources,
        "client_id": os.getenv("REDDIT_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("REDDIT_CLIENT_SECRET", "").strip(),
        "user_agent": os.getenv("REDDIT_USER_AGENT", "").strip() or DEFAULT_USER_AGENT,
        "subreddits": [
            name.strip()
            for name in _split_csv(os.getenv("REDDIT_SUBREDDITS"), DEFAULT_SUBREDDITS.split(","))
            if name.strip()
        ],
        "min_score": _clamp_int(os.getenv("SOCIAL_MIN_SCORE"), 2, 0, 100000),
        "cache_ttl_seconds": _clamp_int(os.getenv("SOCIAL_CACHE_TTL_SECONDS"), 900, 300, 3600),
        "reddit_configured": bool(
            os.getenv("REDDIT_CLIENT_ID", "").strip() and os.getenv("REDDIT_CLIENT_SECRET", "").strip()
        ),
    }


def _iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(value: Any) -> datetime | None:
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
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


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


def _get_token(client: httpx.Client, settings: dict[str, Any]) -> str:
    client_id = settings["client_id"]
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(client_id)
        if cached and cached[0] > time.time():
            return cached[1]
    _REDDIT_LIMITER.wait()
    resp = client.post(
        REDDIT_TOKEN_URL,
        auth=httpx.BasicAuth(client_id, settings["client_secret"]),
        headers={"User-Agent": settings["user_agent"]},
        data={"grant_type": "client_credentials"},
    )
    blocked = _check_blocked(resp)
    if blocked:
        raise _SocialUnavailable(blocked)
    resp.raise_for_status()
    payload = resp.json() or {}
    token = str(payload.get("access_token") or "")
    if not token:
        raise RuntimeError("Reddit 未返回 access_token")
    try:
        expires_in = float(payload.get("expires_in") or 3600)
    except (TypeError, ValueError):
        expires_in = 3600.0
    with _TOKEN_LOCK:
        _TOKEN_CACHE[client_id] = (time.time() + max(1.0, expires_in - 60.0), token)
    return token


def _map_post(entry: dict[str, Any], symbol: str) -> dict[str, Any] | None:
    created = _parse_utc(entry.get("created_utc"))
    if created is None:
        return None
    title = str(entry.get("title") or "").strip()
    if not title:
        return None
    text = str(entry.get("selftext") or "")[:500]
    permalink = str(entry.get("permalink") or "")
    url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else str(entry.get("url") or "")
    return {
        "id": f"reddit:{entry.get('id') or ''}",
        "provider": "reddit",
        "symbol": symbol,
        "title": title,
        "text": text,
        "url": url,
        "author": str(entry.get("author") or ""),
        "community": str(entry.get("subreddit") or ""),
        "created_at": _iso_utc(created),
        "likes": int(entry.get("score") or 0),
        "comments": int(entry.get("num_comments") or 0),
        "reposts": None,
        "upvote_ratio": float(entry.get("upvote_ratio")) if entry.get("upvote_ratio") is not None else None,
        "followers": None,
        "cashtags": sorted(set(_CASHTAG_RE.findall(f"{title} {text}"))),
        "sentiment": None,
        "sentiment_label": None,
        "_over_18": bool(entry.get("over_18")),
        "_stickied": bool(entry.get("stickied")),
    }


def _query_text(symbol: str, short_name: str | None) -> str:
    query = f'"{symbol}" OR "${symbol}"'
    if short_name:
        query += f' OR "{short_name}"'
    return query


def _fetch_reddit(symbol: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
    if not settings.get("client_id") or not settings.get("client_secret"):
        raise _SocialSkipped("未配置 Reddit Client ID / Secret")
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        token = _get_token(client, settings)
        _REDDIT_LIMITER.wait()
        subreddits = "+".join(settings["subreddits"]) or "wallstreetbets"
        short_name = _company_short_name(symbol)
        resp = client.get(
            REDDIT_SEARCH_URL.format(subreddits=subreddits),
            headers={
                "Authorization": f"bearer {token}",
                "User-Agent": settings["user_agent"],
            },
            params={
                "q": _query_text(symbol, short_name),
                "restrict_sr": 1,
                "sort": "new",
                "t": "week",
                "limit": 100,
                "raw_json": 1,
            },
        )
    blocked = _check_blocked(resp)
    if blocked:
        raise _SocialUnavailable(blocked)
    resp.raise_for_status()
    payload = resp.json() or {}
    children = ((payload.get("data") or {}).get("children") or []) if isinstance(payload, dict) else []
    posts: list[dict[str, Any]] = []
    for child in children:
        if not isinstance(child, dict):
            continue
        data = child.get("data")
        if not isinstance(data, dict):
            continue
        post = _map_post(data, symbol)
        if post is not None:
            posts.append(post)
    return posts


class _RedditProvider:
    name = "reddit"
    status = ""

    def fetch(self, symbol: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
        return _fetch_reddit(symbol, settings)


class _PlaceholderProvider:
    status = "not_implemented"

    def __init__(self, name: str) -> None:
        self.name = name

    def fetch(self, symbol: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
        return []


SOCIAL_PROVIDERS: dict[str, SocialProvider] = {
    "reddit": _RedditProvider(),
    "x": _PlaceholderProvider("x"),
    "xai": _PlaceholderProvider("xai"),
    "stocktwits": _PlaceholderProvider("stocktwits"),
}


def _symbol_pattern(symbol: str) -> re.Pattern[str]:
    escaped = re.escape(symbol)
    return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])")


def _matches_symbol(post: dict[str, Any], symbol: str, short_name: str | None) -> bool:
    text = f"{post.get('title') or ''} {post.get('text') or ''}"
    escaped = re.escape(symbol)
    if re.search(rf"\${escaped}(?![A-Za-z0-9])", text):
        return True
    if short_name and short_name.lower() in text.lower():
        return True
    if len(symbol) <= 2 or symbol.upper() in STOPWORD_TICKERS:
        return False
    return _symbol_pattern(symbol).search(text) is not None


def _normalize_title(title: str) -> str:
    text = str(title or "").strip().lower()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _clean_posts(
    posts: list[dict[str, Any]],
    symbol: str,
    short_name: str | None,
    min_score: int,
) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen_titles: dict[str, int] = {}
    for post in posts:
        over_18 = bool(post.pop("_over_18", False))
        stickied = bool(post.pop("_stickied", False))
        if over_18 or stickied:
            continue
        author = str(post.get("author") or "").strip().lower()
        if author in {"[deleted]", "automoderator", "deleted"}:
            continue
        if int(post.get("likes") or 0) < min_score:
            continue
        if len(post.get("cashtags") or []) > 5:
            continue
        body = f"{post.get('title') or ''} {post.get('text') or ''}".lower()
        if any(marker in body for marker in PROMO_MARKERS):
            continue
        if not _matches_symbol(post, symbol, short_name):
            continue
        title_key = _normalize_title(post.get("title") or "")
        if title_key in seen_titles:
            index = seen_titles[title_key]
            current_engagement = int(post.get("likes") or 0) + 2 * int(post.get("comments") or 0)
            existing = cleaned[index]
            existing_engagement = int(existing.get("likes") or 0) + 2 * int(existing.get("comments") or 0)
            if current_engagement > existing_engagement:
                cleaned[index] = post
            continue
        seen_titles[title_key] = len(cleaned)
        cleaned.append(post)
    return cleaned


def _build_metrics(posts: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    cutoff_24h = now - timedelta(hours=24)
    cutoff_7d = now - timedelta(days=7)
    mentions_24h = 0
    mentions_7d = 0
    engagement_24h = 0
    communities: dict[str, int] = {}
    for post in posts:
        created = _parse_utc(post.get("created_at"))
        if created is None:
            continue
        if created >= cutoff_7d:
            mentions_7d += 1
        if created >= cutoff_24h:
            mentions_24h += 1
            engagement_24h += max(int(post.get("likes") or 0), 0) + max(int(post.get("comments") or 0), 0)
        name = str(post.get("community") or "").strip()
        if name:
            communities[name] = communities.get(name, 0) + 1
    ratio = round(mentions_24h / (mentions_7d / 7.0), 2) if mentions_7d >= 7 else None
    top_communities = [
        {"name": name, "count": count}
        for name, count in sorted(communities.items(), key=lambda pair: (-pair[1], pair[0]))[:5]
    ]
    return {
        "mentions_24h": mentions_24h,
        "mentions_7d": mentions_7d,
        "mention_ratio": ratio,
        "engagement_24h": engagement_24h,
        "top_communities": top_communities,
    }


def _finalize_result(
    symbol: str,
    posts: list[dict[str, Any]],
    metrics: dict[str, Any],
    source_meta: dict[str, Any],
    fetched_at: datetime,
    limit: int,
    cached: bool,
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "posts": posts[:limit],
        "metrics": metrics,
        "meta": {
            "fetched_at": _iso_utc(fetched_at),
            "cached": cached,
            "sources": source_meta,
        },
    }


def fetch_social(symbol: str, *, refresh: bool = False, limit: int = 50) -> dict[str, Any]:
    settings = get_social_settings()
    clean_symbol = _normalize_symbol(symbol)
    clean_limit = _clamp_int(limit, 50, 1, 100)
    now = datetime.now(timezone.utc)
    cache_key = ("social", clean_symbol)
    if not refresh and clean_symbol:
        cached_result = _cache_get(cache_key)
        if cached_result is not None:
            result = deepcopy(cached_result)
            result["posts"] = result["posts"][:clean_limit]
            result["meta"]["cached"] = True
            return result

    source_meta: dict[str, Any] = {
        name: {
            "status": "not_implemented",
            "count": 0,
            "error": "后续支持（需官方 API 授权）",
        }
        for name in PLACEHOLDER_PROVIDERS
    }
    posts: list[dict[str, Any]] = []
    enabled = settings["sources"]
    if "reddit" in enabled:
        started = time.monotonic()
        try:
            posts = _fetch_reddit(clean_symbol, settings)
            source_meta["reddit"] = {
                "status": "ok",
                "count": len(posts),
                "error": "",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        except _SocialSkipped as exc:
            source_meta["reddit"] = {
                "status": "skipped",
                "count": 0,
                "error": str(exc),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        except _SocialUnavailable as exc:
            source_meta["reddit"] = {
                "status": "unavailable",
                "count": 0,
                "error": str(exc),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        except Exception as exc:
            source_meta["reddit"] = {
                "status": "error",
                "count": 0,
                "error": str(exc) or type(exc).__name__,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
    else:
        source_meta["reddit"] = {
            "status": "skipped",
            "count": 0,
            "error": "社交源已关闭（SOCIAL_SOURCES=off）",
        }

    short_name = _company_short_name(clean_symbol) if clean_symbol and posts else None
    filtered = _clean_posts(posts, clean_symbol, short_name, settings["min_score"])
    annotate_social(filtered)
    filtered.sort(
        key=lambda post: (
            int(post.get("likes") or 0) + 2 * int(post.get("comments") or 0),
            post.get("created_at", ""),
        ),
        reverse=True,
    )
    metrics = _build_metrics(filtered, now)
    result = _finalize_result(clean_symbol, filtered, metrics, source_meta, now, clean_limit, False)
    if clean_symbol:
        _cache_set(cache_key, deepcopy(result), settings["cache_ttl_seconds"])
    return result


def test_social_provider(provider: str = "reddit") -> dict[str, Any]:
    name = str(provider or "").strip().lower()
    if name not in SOCIAL_PROVIDERS:
        return {"ok": False, "message": f"未知社交源: {name}", "count": 0}
    if name != "reddit":
        return {"ok": False, "message": "后续支持（需官方 API 授权）", "count": 0}
    settings = get_social_settings()
    if not settings.get("client_id") or not settings.get("client_secret"):
        return {"ok": False, "message": "未配置 Reddit Client ID / Secret", "count": 0}
    result = fetch_social("AAPL", refresh=True, limit=5)
    meta = (result.get("meta", {}).get("sources") or {}).get("reddit") or {}
    status = meta.get("status", "error")
    if status == "ok":
        message = f"已获取 {meta.get('count', 0)} 条"
    else:
        message = meta.get("error") or "请求失败"
    return {"ok": status == "ok", "message": message, "count": int(meta.get("count") or 0)}


def format_social_markdown(result: dict[str, Any]) -> str:
    symbol = str((result or {}).get("symbol") or "").strip().upper()
    metrics = (result or {}).get("metrics") or {}
    posts = (result or {}).get("posts") or []
    ratio = metrics.get("mention_ratio")
    ratio_text = f"{ratio}x 7 日均值" if ratio is not None else "样本不足"
    lines = [
        f"## {symbol or '股票'} Reddit 舆情",
        "",
        f"- 24h 提及：{metrics.get('mentions_24h', 0)} · 7d 提及：{metrics.get('mentions_7d', 0)} · "
        f"热度：{ratio_text} · 24h 互动：{metrics.get('engagement_24h', 0)}",
    ]
    communities = metrics.get("top_communities") or []
    if communities:
        lines.append("- 热门板块：" + "、".join(f"r/{item['name']}({item['count']})" for item in communities))
    lines.append("")
    if not posts:
        lines.append("暂无匹配的热帖（或 Reddit 未配置）。")
        return "\n".join(lines)
    for post in posts:
        url = str(post.get("url") or "")
        if not url.startswith(("http://", "https://")):
            url = ""
        title = str(post.get("title") or "").replace("|", "\\|")
        title_text = f"[{title}]({url})" if url else title
        lines.append(
            f"- r/{post.get('community') or '-'} · 👍{int(post.get('likes') or 0)} · "
            f"💬{int(post.get('comments') or 0)} · {post.get('created_at')} · {title_text}"
        )
    return "\n".join(lines)
