"""Multi-model Chinese summarization for news items with an on-disk JSON cache."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any

CompleteFn = Callable[[str, list[dict[str, str]]], Awaitable[str]]

CACHE_VERSION = 1
CACHE_MAX_ENTRIES = 3000
CACHE_TTL_DAYS = 14
_CACHE_LOCK = threading.Lock()
_VALID_LABELS = {"利好", "中性", "利空"}

SYSTEM_PROMPT = (
    "你是美股新闻编辑。把英文财经新闻翻译成简洁准确的中文标题（≤40 字）和一句话摘要（≤60 字），"
    "并判断对该股票是利好、中性还是利空。不得编造原文没有的信息。只输出 JSON 数组，"
    '格式为 [{"i":1,"zh_headline":"...","zh_summary":"...","label":"利好|中性|利空"}]。'
)


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(lo, min(hi, parsed))


def get_news_llm_settings() -> dict[str, Any]:
    return {
        "provider": os.getenv("NEWS_LLM_PROVIDER", "").strip().lower(),
        "model": os.getenv("NEWS_LLM_MODEL", "").strip(),
        "api_key": os.getenv("NEWS_LLM_API_KEY", "").strip(),
        "base_url": os.getenv("NEWS_LLM_BASE_URL", "").strip(),
        "max_items": _clamp_int(os.getenv("NEWS_LLM_MAX_ITEMS"), 20, 1, 100),
        "summary_enabled": os.getenv("NEWS_LLM_SUMMARY", "").strip().lower() in {"1", "true", "yes", "on"},
        "sentiment_engine": os.getenv("NEWS_SENTIMENT_ENGINE", "lexicon").strip().lower() or "lexicon",
    }


def _now():
    return datetime.now(timezone.utc)


def _parse_created(value: Any) -> datetime | None:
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


def _empty_cache() -> dict[str, Any]:
    return {"version": CACHE_VERSION, "entries": {}}


def _prune_entries(entries: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    current = now or _now()
    kept: dict[str, Any] = {}
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        created = _parse_created(entry.get("created_at"))
        if created is None or current - created > timedelta(days=CACHE_TTL_DAYS):
            continue
        kept[key] = entry
    if len(kept) > CACHE_MAX_ENTRIES:
        ordered = sorted(kept.items(), key=lambda pair: str(pair[1].get("created_at") or ""))
        kept = dict(ordered[-CACHE_MAX_ENTRIES:])
    return kept


def _read_cache_locked(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        payload = json.loads(raw)
    except (OSError, ValueError):
        return _empty_cache()
    if not isinstance(payload, dict):
        return _empty_cache()
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        entries = {}
    return {"version": CACHE_VERSION, "entries": _prune_entries(entries)}


def _write_cache_locked(path: Path, entries: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": CACHE_VERSION, "entries": entries}
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _parse_json_array(text: Any) -> list[Any] | None:
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("[")
    end = raw.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(raw[start : end + 1])
    except ValueError:
        return None
    return payload if isinstance(payload, list) else None


def _is_rag_item(item: dict[str, Any]) -> bool:
    """RAG 检索条目读写 news_llm 磁盘缓存都必须隔离。"""
    return item.get("retrieval") == "rag"


def _apply_entry(item: dict[str, Any], entry: dict[str, Any]) -> None:
    is_zh = str(item.get("lang") or "en").lower() == "zh"
    if not is_zh:
        item["zh_headline"] = entry.get("zh_headline")
        item["zh_summary"] = entry.get("zh_summary")
    label = entry.get("llm_label")
    item["llm_label"] = label if label in _VALID_LABELS else None


def apply_cached_summaries(items: list[dict], *, model_key: str, cache_path: Path) -> int:
    targets = [
        item for item in items if isinstance(item, dict) and not _is_rag_item(item)
    ]
    if not targets:
        return 0
    path = Path(cache_path)
    with _CACHE_LOCK:
        cache = _read_cache_locked(path)
    entries = cache["entries"]
    applied = 0
    for item in targets:
        key = f"{model_key}|{item.get('id') or ''}"
        entry = entries.get(key)
        if isinstance(entry, dict):
            _apply_entry(item, entry)
            applied += 1
    return applied


async def summarize_news(
    items: list[dict],
    complete: CompleteFn,
    *,
    model_key: str,
    max_items: int = 20,
    cache_path: Path,
) -> dict[str, Any]:
    path = Path(cache_path)
    limit = _clamp_int(max_items, 20, 1, 100)
    selected = [item for item in items[:limit] if isinstance(item, dict)]
    rag_flags = [_is_rag_item(item) for item in selected]
    cacheable = [item for item, is_rag in zip(selected, rag_flags) if not is_rag]
    entries: dict[str, Any] = {}
    cached_indices: set[int] = set()
    cached_count = 0
    if cacheable:
        with _CACHE_LOCK:
            cache = _read_cache_locked(path)
        entries = cache["entries"]
        for index, item in enumerate(selected):
            if rag_flags[index]:
                continue
            key = f"{model_key}|{item.get('id') or ''}"
            entry = entries.get(key)
            if isinstance(entry, dict):
                _apply_entry(item, entry)
                cached_indices.add(index)
                cached_count += 1
    batch = [item for index, item in enumerate(selected) if index not in cached_indices]
    if not batch:
        return {"updated": 0, "cached": cached_count, "failed": 0, "error": ""}

    payload = [
        {
            "i": index,
            "headline": str(item.get("headline") or "")[:400],
            "summary": str(item.get("summary") or "")[:500],
            "source": str(item.get("source") or "")[:120],
            "lang": str(item.get("lang") or "en"),
        }
        for index, item in enumerate(batch, start=1)
    ]
    messages = [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    try:
        raw = await complete(SYSTEM_PROMPT, messages)
    except Exception as exc:
        return {
            "updated": 0,
            "cached": cached_count,
            "failed": len(batch),
            "error": str(exc) or type(exc).__name__,
        }
    parsed = _parse_json_array(raw)
    if parsed is None:
        return {"updated": 0, "cached": cached_count, "failed": len(batch), "error": "模型返回内容无法解析为 JSON 数组"}

    by_index = {index: item for index, item in enumerate(batch, start=1)}
    applied_indices: set[int] = set()
    updated_cache = False
    created_at = _now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for record in parsed:
        if not isinstance(record, dict):
            continue
        try:
            index = int(record.get("i"))
        except (TypeError, ValueError):
            continue
        item = by_index.get(index)
        if item is None or index in applied_indices:
            continue
        label = record.get("label")
        if label not in _VALID_LABELS:
            label = None
        zh_headline = str(record.get("zh_headline") or "").strip() or None
        zh_summary = str(record.get("zh_summary") or "").strip() or None
        if str(item.get("lang") or "en").lower() == "zh":
            zh_headline = None
            zh_summary = None
        item["zh_headline"] = zh_headline
        item["zh_summary"] = zh_summary
        item["llm_label"] = label
        if not _is_rag_item(item):
            entries[f"{model_key}|{item.get('id') or ''}"] = {
                "zh_headline": zh_headline,
                "zh_summary": zh_summary,
                "llm_label": label,
                "created_at": created_at,
            }
            updated_cache = True
        applied_indices.add(index)

    if updated_cache:
        with _CACHE_LOCK:
            cache = _read_cache_locked(path)
            cache["entries"].update(entries)
            cache["entries"] = _prune_entries(cache["entries"])
            _write_cache_locked(path, cache["entries"])
    return {
        "updated": len(applied_indices),
        "cached": cached_count,
        "failed": len(batch) - len(applied_indices),
        "error": "",
    }
