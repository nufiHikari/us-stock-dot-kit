"""Local watchlist cache with Moomoo code normalization and atomic persistence.

The watchlist is stored in ``outputs/watchlists.json`` (see
``MOOMOO_WATCHLIST_PLAN.md``).  Writes follow the same lock + temporary file +
``os.fsync`` + ``replace`` pattern used by :mod:`tvdot.chat_store` so concurrent
readers never observe a partially written document.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any

DEFAULT_WATCHLIST_PATH = Path(__file__).resolve().parent.parent / "outputs" / "watchlists.json"
DEFAULT_MANUAL_GROUP = "手动自选"
STORE_VERSION = 1
ALL_GROUPS = "ALL"
_STORE_LOCK = Lock()
_EQUITY_STOCK_TYPES = {"STOCK", "ETF"}
_HEADER_ALIASES = {"symbol", "code", "ticker", "股票代码", "代码"}
_MARKET_PREFIXES = {
    "US", "HK", "SH", "SZ", "SG", "JP", "AU", "CA", "UK", "DE",
    "MY", "CN", "TW", "KR", "IN", "BR", "MX", "EU",
}
_OCC_OPTION_RE = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")
_US_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9-]{0,9}$")
_SKIP_REASONS = {"non_us", "non_equity", "invalid"}


def _empty_watchlist() -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "active_group": ALL_GROUPS,
        "last_sync": {},
        "groups": {},
    }


def _normalize_symbol_text(text: str) -> str:
    return text.strip().replace(".", "-").strip("-").upper()


def normalize_moomoo_code(
    raw_code: str,
    *,
    market: str | None = None,
    stock_type: str | None = None,
    us_only: bool = True,
    equities_only: bool = True,
) -> tuple[str | None, str | None, str | None]:
    """Normalize a Moomoo/OpenD code such as ``US.BRK.B`` to ``BRK-B``.

    Returns ``(symbol, market, skip_reason)`` where ``skip_reason`` is one of
    ``None``, ``"non_us"``, ``"non_equity"`` or ``"invalid"``.
    """

    raw = str(raw_code or "").strip()
    if not raw:
        return None, None, "invalid"

    code = raw.upper()
    prefix_market: str | None = None
    body = code

    head, separator, rest = code.partition(".")
    if separator and head in _MARKET_PREFIXES:
        prefix_market = head
        body = rest

    effective_market = (prefix_market or (str(market or "").strip().upper() or "US"))

    if not body.strip(".-") or body.startswith("."):
        return None, effective_market, "invalid"

    symbol = _normalize_symbol_text(body)
    if not symbol:
        return None, effective_market, "invalid"
    is_occ_option = bool(_OCC_OPTION_RE.fullmatch(symbol.replace("-", "")))
    if not is_occ_option and effective_market == "US" and not _US_SYMBOL_RE.fullmatch(symbol):
        return None, effective_market, "invalid"

    if us_only and effective_market != "US":
        return None, effective_market, "non_us"

    clean_stock_type = str(stock_type or "").strip().upper()
    if equities_only:
        if clean_stock_type == "IDX":
            return None, effective_market, "non_equity"
        if clean_stock_type and clean_stock_type not in _EQUITY_STOCK_TYPES:
            return None, effective_market, "non_equity"
        if is_occ_option:
            return None, effective_market, "non_equity"

    return symbol, effective_market, None


def _manual_item(raw_code: str) -> dict[str, str] | None:
    symbol, market, skip_reason = normalize_moomoo_code(raw_code, us_only=True, equities_only=True)
    if skip_reason is not None or not symbol:
        return None
    return {
        "symbol": symbol,
        "raw_code": str(raw_code or "").strip().upper(),
        "name": "",
        "market": market or "US",
        "stock_type": "UNKNOWN",
    }


def parse_manual_symbols(text: str) -> list[dict[str, str]]:
    """Parse manually pasted tickers / CSV text into normalized watchlist items."""

    items: list[dict[str, str]] = []
    seen: set[str] = set()
    header_index: int | None = None

    for line in str(text or "").splitlines():
        if not line.strip():
            continue
        try:
            row = next(csv.reader([line]))
        except (csv.Error, StopIteration):
            continue
        fields = [field.strip() for field in row]
        if not any(fields):
            continue

        lowered = [field.lower() for field in fields]
        if header_index is None and any(field in _HEADER_ALIASES for field in lowered):
            header_index = next(i for i, field in enumerate(lowered) if field in _HEADER_ALIASES)
            continue

        if header_index is not None:
            index = header_index if header_index < len(fields) else 0
            candidates = [fields[index]]
        elif len(fields) > 1:
            populated = [field for field in fields if field]
            if populated and all(
                _manual_item(field) is not None for field in populated
            ):
                candidates = populated
            else:
                candidates = [fields[0]]
        else:
            candidates = re.split(r"[\s,;]+", fields[0])

        for candidate in candidates:
            cleaned = candidate.strip()
            if not cleaned:
                continue
            item = _manual_item(cleaned)
            if item is None or item["symbol"] in seen:
                continue
            seen.add(item["symbol"])
            items.append(item)

    return items


def _sanitize_groups(groups: Any) -> dict[str, dict[str, Any]]:
    cleaned: dict[str, dict[str, Any]] = {}
    if not isinstance(groups, dict):
        return cleaned
    for name, group in groups.items():
        if not isinstance(name, str) or not isinstance(group, dict):
            continue
        raw_items = group.get("items")
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_items if isinstance(raw_items, list) else []:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            items.append(
                {
                    "symbol": symbol,
                    "raw_code": str(item.get("raw_code") or symbol),
                    "name": str(item.get("name") or ""),
                    "market": str(item.get("market") or "US"),
                    "stock_type": str(item.get("stock_type") or "UNKNOWN"),
                }
            )
        cleaned[name] = {
            "group_type": str(group.get("group_type") or ""),
            "source": str(group.get("source") or ""),
            "items": items,
        }
    return cleaned


def _load_unlocked(store_path: Path) -> dict[str, Any]:
    path = Path(store_path)
    if not path.is_file():
        return _empty_watchlist()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_watchlist()
    if not isinstance(payload, dict):
        return _empty_watchlist()

    payload["version"] = payload.get("version") if isinstance(payload.get("version"), int) else STORE_VERSION
    active_group = payload.get("active_group")
    payload["active_group"] = active_group if isinstance(active_group, str) and active_group else ALL_GROUPS
    last_sync = payload.get("last_sync")
    payload["last_sync"] = last_sync if isinstance(last_sync, dict) else {}
    payload["groups"] = _sanitize_groups(payload.get("groups"))
    if payload["active_group"] != ALL_GROUPS and payload["active_group"] not in payload["groups"]:
        payload["active_group"] = ALL_GROUPS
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


def load_watchlist(store_path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]:
    with _STORE_LOCK:
        return _load_unlocked(store_path)


def _resolve_group_name(groups: dict[str, Any], name: str) -> str:
    """Keep OpenD's exact key; accept trimmed input only for an unambiguous match."""
    if name in groups or name == ALL_GROUPS:
        return name
    trimmed = name.strip()
    if not trimmed or trimmed == ALL_GROUPS:
        return trimmed
    matches = [key for key in groups if key.strip() == trimmed]
    if len(matches) > 1:
        raise ValueError(f"自选股分组名称不唯一，请使用完整分组名: {name}")
    return matches[0] if matches else trimmed


def _symbols_from_groups(groups: dict[str, dict[str, Any]], group: str | None = None) -> list[str]:
    selected = groups.values()
    if group and group.strip() and group.strip().upper() != ALL_GROUPS:
        target = groups.get(_resolve_group_name(groups, group))
        selected = [target] if target else []
    symbols: list[str] = []
    seen: set[str] = set()
    for entry in selected:
        for item in entry.get("items", []):
            symbol = str(item.get("symbol") or "").strip().upper()
            if symbol and symbol not in seen:
                seen.add(symbol)
                symbols.append(symbol)
    return symbols


def get_watchlist_symbols(
    group: str | None = None,
    store_path: Path = DEFAULT_WATCHLIST_PATH,
) -> list[str]:
    """Return deduplicated symbols for a group (``None``/``ALL`` -> all groups)."""

    payload = load_watchlist(store_path)
    return _symbols_from_groups(payload["groups"], group)


def get_watchlist_snapshot(
    store_path: Path = DEFAULT_WATCHLIST_PATH,
    group: str | None = None,
) -> dict[str, Any]:
    """Return the full cache plus aggregated fields for API/UI consumers."""

    payload = load_watchlist(store_path)
    groups = payload["groups"]
    all_symbols = _symbols_from_groups(groups)
    target_group = group if group and group.strip() else payload["active_group"]
    active_symbols = _symbols_from_groups(groups, target_group)
    return {
        **payload,
        "group_names": list(groups.keys()),
        "all_symbols": all_symbols,
        "active_symbols": active_symbols,
        "counts": {
            "groups": len(groups),
            "symbols": len(all_symbols),
            "active": len(active_symbols),
        },
    }


def save_synced_watchlist(
    groups_payload: dict[str, dict[str, Any]],
    *,
    sync_meta: dict[str, Any],
    replace: bool = True,
    store_path: Path = DEFAULT_WATCHLIST_PATH,
) -> dict[str, Any]:
    """Atomically persist a sync result and record the added/removed diff."""

    incoming = _sanitize_groups(groups_payload)
    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
        before_symbols = _symbols_from_groups(payload["groups"])

        if replace:
            merged = incoming
        else:
            merged = {name: group for name, group in payload["groups"].items()}
            for name, group in incoming.items():
                existing = merged.get(name)
                if existing is None:
                    merged[name] = group
                    continue
                seen = {item["symbol"] for item in existing.get("items", [])}
                existing_items = list(existing.get("items", []))
                for item in group.get("items", []):
                    if item["symbol"] not in seen:
                        seen.add(item["symbol"])
                        existing_items.append(item)
                merged[name] = {**existing, "items": existing_items}

        payload["groups"] = merged
        if payload["active_group"] != ALL_GROUPS and payload["active_group"] not in merged:
            payload["active_group"] = ALL_GROUPS

        after_symbols = _symbols_from_groups(merged)
        after_set = set(after_symbols)
        before_set = set(before_symbols)
        added = [symbol for symbol in after_symbols if symbol not in before_set]
        removed = [symbol for symbol in before_symbols if symbol not in after_set]

        skipped = sync_meta.get("skipped") if isinstance(sync_meta.get("skipped"), dict) else {}
        warnings = sync_meta.get("warnings") if isinstance(sync_meta.get("warnings"), list) else []
        payload["last_sync"] = {
            **sync_meta,
            "skipped": {
                "non_us": int(skipped.get("non_us", 0) or 0),
                "non_equity": int(skipped.get("non_equity", 0) or 0),
                "invalid": int(skipped.get("invalid", 0) or 0),
            },
            "warnings": [str(warning) for warning in warnings],
            "added": added,
            "removed": removed,
        }
        _save_unlocked(store_path, payload)
        return payload


def import_manual_watchlist(
    group_name: str,
    text: str,
    *,
    replace: bool = False,
    store_path: Path = DEFAULT_WATCHLIST_PATH,
) -> dict[str, Any]:
    """Import manually pasted tickers into a local group (merge by default)."""

    target = str(group_name or "").strip() or DEFAULT_MANUAL_GROUP
    items = parse_manual_symbols(text)
    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
        existing = payload["groups"].get(target)
        if replace or existing is None:
            merged_items = items
        else:
            merged_items = list(existing.get("items", []))
            seen = {item["symbol"] for item in merged_items}
            for item in items:
                if item["symbol"] not in seen:
                    seen.add(item["symbol"])
                    merged_items.append(item)
        payload["groups"][target] = {
            "group_type": "MANUAL",
            "source": "manual",
            "items": merged_items,
        }
        _save_unlocked(store_path, payload)
        return payload


def format_watchlist_markdown(
    snapshot: dict[str, Any],
    group: str | None = None,
) -> str:
    """Render a watchlist snapshot as a concise Markdown report for CLI/MCP."""

    groups = snapshot.get("groups") if isinstance(snapshot.get("groups"), dict) else {}
    all_symbols = snapshot.get("all_symbols") if isinstance(snapshot.get("all_symbols"), list) else []
    target = _resolve_group_name(groups, group) if group and group.strip() else str(
        snapshot.get("active_group") or ALL_GROUPS
    )

    lines = [
        "## Moomoo 自选股",
        f"- 视图: `{target}` | 分组: {len(groups)} | 标的: {len(all_symbols)}",
    ]
    last = snapshot.get("last_sync") if isinstance(snapshot.get("last_sync"), dict) else {}
    if last.get("synced_at_utc"):
        skipped = last.get("skipped") if isinstance(last.get("skipped"), dict) else {}
        skipped_total = sum(int(skipped.get(key, 0) or 0) for key in ("non_us", "non_equity", "invalid"))
        added = last.get("added") if isinstance(last.get("added"), list) else []
        removed = last.get("removed") if isinstance(last.get("removed"), list) else []
        lines.extend(
            [
                f"- 最近同步: {last.get('source') or 'moomoo'} "
                f"{last.get('host') or '-'}:{last.get('port') or '-'} @ {last.get('synced_at_utc')}",
                f"- 新增: {', '.join(str(item) for item in added) or '-'} | "
                f"移除: {', '.join(str(item) for item in removed) or '-'} | 跳过: {skipped_total}",
            ]
        )
        warnings = last.get("warnings") if isinstance(last.get("warnings"), list) else []
        if warnings:
            lines.append(f"- 警告: {'; '.join(str(item) for item in warnings)}")
    lines.append("")

    rows: list[dict[str, Any]] = []
    selected_names = list(groups.keys()) if target == ALL_GROUPS else [target]
    for name in selected_names:
        group_entry = groups.get(name)
        if not isinstance(group_entry, dict):
            continue
        for item in group_entry.get("items", []):
            if isinstance(item, dict):
                rows.append({**item, "group_name": name})

    if not rows:
        lines.append(
            "本地自选股为空，请先运行 `tvdot watchlist sync` 同步 Moomoo，"
            "或使用 `tvdot watchlist import` 手动导入代码。"
            if not all_symbols
            else "该分组暂无标的。"
        )
        return "\n".join(lines)

    lines.append("| 代码 | 名称 | 分组 | 市场 | 类型 |")
    lines.append("| :--- | :--- | :--- | :--- | :--- |")
    for item in rows:
        lines.append(
            f"| {item.get('symbol', '')} | {item.get('name', '')} | {item.get('group_name', '')} | "
            f"{item.get('market', '')} | {item.get('stock_type', '')} |"
        )
    return "\n".join(lines)


def set_active_group(group_name: str, store_path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]:
    """Switch the active group; ``ALL`` or an existing group name is required."""

    with _STORE_LOCK:
        payload = _load_unlocked(store_path)
        target = _resolve_group_name(payload["groups"], group_name or "")
        if target != ALL_GROUPS and target not in payload["groups"]:
            raise ValueError(f"未知自选股分组: {target or '(空)'}")
        payload["active_group"] = target
        _save_unlocked(store_path, payload)
        return payload
