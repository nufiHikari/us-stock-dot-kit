"""Optional Moomoo OpenD client for pulling watchlist groups and securities.

The ``moomoo-api`` (or ``futu-api``) package is an optional dependency and is
only imported lazily inside :func:`load_quote_sdk`.  Every connection is
released in a ``finally`` block, and a fast TCP pre-check keeps the UI from
blocking for a long time when Moomoo OpenD is not running.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import importlib
import importlib.util
import os
import socket
import time
from typing import Any, Callable

from tvdot.watchlist import normalize_moomoo_code

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 11111
DEFAULT_SDK = "moomoo"
GROUP_CALL_INTERVAL_SECONDS = 0.25
RATE_LIMIT_MAX_CALLS = 9
RATE_LIMIT_WINDOW_SECONDS = 31.0
_RATE_LIMIT_ERROR_HINTS = ("频率太高", "每30秒", "frequency")
_US_FALLBACK_GROUP_NAMES = ("美股", "US", "全部")
_INSTALL_HINTS = {
    "moomoo": 'pip install "moomoo-api>=8.0.0"（或 uv pip install moomoo-api）',
    "futu": 'pip install "futu-api>=8.0.0"（或 uv pip install futu-api）',
}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _env_int_clamped(name: str, default: int, low: int, high: int) -> int:
    raw = os.getenv(name)
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else default
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _parse_groups(raw: str) -> list[str]:
    return [item.strip() for item in str(raw or "").split(",") if item.strip()]


def detect_moomoo_sdks() -> dict[str, bool]:
    """Detect optional SDK packages without importing them."""

    result: dict[str, bool] = {}
    for name in ("moomoo", "futu"):
        try:
            result[name] = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            result[name] = False
    return result


def get_moomoo_settings() -> dict[str, Any]:
    """Read Moomoo OpenD settings from environment variables."""

    host = os.getenv("MOOMOO_HOST", DEFAULT_HOST).strip() or DEFAULT_HOST
    port_raw = os.getenv("MOOMOO_PORT", str(DEFAULT_PORT)).strip() or str(DEFAULT_PORT)
    try:
        port = int(port_raw)
    except ValueError:
        port = DEFAULT_PORT
    if not 1 <= port <= 65535:
        port = DEFAULT_PORT
    sdk = os.getenv("MOOMOO_SDK", DEFAULT_SDK).strip().lower() or DEFAULT_SDK
    if sdk not in {"moomoo", "auto", "futu"}:
        sdk = DEFAULT_SDK
    groups_raw = os.getenv("MOOMOO_GROUPS", "").strip()
    opend_path = os.getenv("MOOMOO_OPEND_PATH", "").strip()
    opend_mode = os.getenv("MOOMOO_OPEND_MODE", "gui").strip().lower() or "gui"
    if opend_mode not in {"gui", "cli", "auto"}:
        opend_mode = "gui"
    return {
        "host": host,
        "port": port,
        "sdk": sdk,
        "groups": _parse_groups(groups_raw),
        "groups_text": groups_raw,
        "us_only": _env_bool("MOOMOO_US_ONLY", True),
        "equities_only": _env_bool("MOOMOO_EQUITIES_ONLY", True),
        "opend_path": opend_path,
        "opend_mode": opend_mode,
        "include_system_groups": _env_bool("MOOMOO_INCLUDE_SYSTEM_GROUPS", False),
        "auto_sync_enabled": _env_bool("MOOMOO_WATCHLIST_AUTO_SYNC", True),
        "auto_sync_interval_minutes": _env_int_clamped(
            "MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES", 15, 1, 1440
        ),
    }


def load_quote_sdk(sdk_pref: str = DEFAULT_SDK) -> tuple[str, Any]:
    """Lazily import the selected quote SDK, returning ``(sdk_name, module)``."""

    pref = str(sdk_pref or DEFAULT_SDK).strip().lower() or DEFAULT_SDK
    if pref not in {"moomoo", "auto", "futu"}:
        raise RuntimeError(f"未知的 MOOMOO_SDK 值: {sdk_pref!r}，可选 moomoo / auto / futu。")

    order = ["moomoo", "futu"] if pref == "auto" else [pref]
    errors: list[str] = []
    for name in order:
        try:
            module = importlib.import_module(name)
            return name, module
        except ImportError as exc:
            errors.append(f"{name}: {exc}")
            continue

    hint = _INSTALL_HINTS.get(pref, _INSTALL_HINTS["moomoo"])
    if pref == "auto":
        hint = f"{_INSTALL_HINTS['moomoo']} 或 {_INSTALL_HINTS['futu']}"
    raise RuntimeError(f"未找到可用的 Moomoo SDK，请安装可选依赖：{hint}。") from ImportError(
        "; ".join(errors)
    )


def check_opend_tcp(host: str, port: int, timeout: float = 2.0) -> None:
    """Fast fail when Moomoo OpenD is not reachable on the configured port."""

    try:
        port_int = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"OpenD 端口须为 1..65535 的整数: {port!r}") from exc
    if not 1 <= port_int <= 65535:
        raise ValueError(f"OpenD 端口须为 1..65535 的整数: {port_int}")
    clean_host = str(host or "").strip() or DEFAULT_HOST
    try:
        with socket.create_connection((clean_host, port_int), timeout=timeout):
            pass
    except OSError as exc:
        raise ConnectionError(
            f"无法连接 Moomoo OpenD ({clean_host}:{port_int})。"
            "请先启动 Moomoo OpenD 网关，并确认 Host / Port 配置正确。"
        ) from exc


def _text(value: Any) -> str:
    if value is None:
        return ""
    name = getattr(value, "name", None)
    if isinstance(name, str) and name:
        return name
    return str(value)


def _records(frame: Any) -> list[dict[str, Any]]:
    if frame is None:
        return []
    if hasattr(frame, "to_dict"):
        try:
            rows = frame.to_dict("records")
            return [row for row in rows if isinstance(row, dict)]
        except Exception:
            return []
    if isinstance(frame, list):
        return [row for row in frame if isinstance(row, dict)]
    return []


def _ret_ok(sdk: Any, ret: Any) -> bool:
    return ret == getattr(sdk, "RET_OK", 0)


def _group_type_argument(sdk: Any) -> Any:
    group_enum = getattr(sdk, "UserSecurityGroupType", None)
    return getattr(group_enum, "ALL", None)


def _group_rows(sdk: Any, quote_ctx: Any) -> list[dict[str, Any]]:
    ret, data = quote_ctx.get_user_security_group(group_type=_group_type_argument(sdk))
    if not _ret_ok(sdk, ret):
        raise RuntimeError(f"获取 Moomoo 自选分组失败: {data}")
    return _records(data)


def _emit_progress(
    progress_cb: Callable[[dict[str, Any]], None] | None,
    **payload: Any,
) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(payload)
    except Exception:
        # Progress reporting must never break the sync itself.
        pass


def _is_rate_limit_error(value: Any) -> bool:
    text = str(value or "").lower()
    return any(hint.lower() in text for hint in _RATE_LIMIT_ERROR_HINTS)


def _is_custom_group_type(group_type: Any) -> bool:
    text = _text(group_type).strip().lower()
    return "custom" in text or text == "1"


def _raw_group_name(row: dict[str, Any]) -> str:
    return _text(row.get("group_name"))


def _group_name(row: dict[str, Any]) -> str:
    return _raw_group_name(row).strip()


def _sort_group_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: 0 if _is_custom_group_type(row.get("group_type")) else 1)


def _select_default_group_rows(
    rows: list[dict[str, Any]],
    *,
    include_system_groups: bool,
) -> list[dict[str, Any]]:
    rows = [row for row in rows if _group_name(row)]
    custom = [row for row in rows if _is_custom_group_type(row.get("group_type"))]
    system = [row for row in rows if not _is_custom_group_type(row.get("group_type"))]
    if include_system_groups:
        return custom + system

    fallback: dict[str, Any] | None = None
    for wanted in _US_FALLBACK_GROUP_NAMES:
        fallback = next(
            (row for row in system if _group_name(row).lower() == wanted.lower()),
            None,
        )
        if fallback is not None:
            break
    return custom + ([fallback] if fallback is not None else [])


def _resolve_requested_group_rows(
    requested: list[str],
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    selected: list[dict[str, Any]] = []
    selected_names: set[str] = set()
    exact = {_raw_group_name(row): row for row in rows if _group_name(row)}
    fuzzy: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = _group_name(row)
        if name:
            fuzzy.setdefault(name.lower(), row)

    for raw in requested:
        name = str(raw or "").strip()
        if not name:
            continue
        matched = exact.get(name)
        if matched is None:
            matched = fuzzy.get(name.lower())
        if matched is None:
            warnings.append(f"未找到分组 {name}")
            continue
        original = _raw_group_name(matched)
        if original and original not in selected_names:
            selected_names.add(original)
            selected.append(matched)
    return selected, warnings


class _SlidingWindowRateLimiter:
    def __init__(
        self,
        *,
        max_calls: int = RATE_LIMIT_MAX_CALLS,
        window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Any] = time.sleep,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.max_calls = max(1, int(max_calls))
        self.window_seconds = max(0.0, float(window_seconds))
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._progress_cb = progress_cb
        self._timestamps: deque[float] = deque()

    def _prune(self, now: float) -> None:
        while self._timestamps and now - self._timestamps[0] >= self.window_seconds:
            self._timestamps.popleft()

    def wait(self, *, group_name: str = "") -> None:
        while True:
            now = self._clock()
            self._prune(now)
            if len(self._timestamps) < self.max_calls:
                break
            wait_seconds = self.window_seconds - (now - self._timestamps[0])
            wait_seconds = max(0.01, wait_seconds)
            rounded = max(1, int(round(wait_seconds)))
            _emit_progress(
                self._progress_cb,
                phase="rate_limit",
                current_group=group_name,
                wait_seconds=rounded,
                message=f"等待限频恢复 ({rounded}s)...",
            )
            self._sleep(wait_seconds)
        self._timestamps.append(self._clock())

    def cooldown(
        self,
        *,
        group_name: str = "",
        reason: str = "OpenD 频率限制",
    ) -> None:
        wait_seconds = max(1.0, self.window_seconds)
        rounded = max(1, int(round(wait_seconds)))
        _emit_progress(
            self._progress_cb,
            phase="rate_limit",
            current_group=group_name,
            wait_seconds=rounded,
            message=f"{reason}，冷却 {rounded}s 后重试...",
        )
        self._sleep(wait_seconds)
        self._timestamps.clear()


def _call_user_security(
    sdk: Any,
    quote_ctx: Any,
    group_name: str,
    limiter: _SlidingWindowRateLimiter,
    *,
    max_retries: int = 2,
) -> tuple[bool, Any]:
    last_data: Any = None
    for attempt in range(max_retries + 1):
        limiter.wait(group_name=group_name)
        try:
            ret, data = quote_ctx.get_user_security(group_name)
        except Exception as exc:
            if _is_rate_limit_error(exc) and attempt < max_retries:
                limiter.cooldown(
                    group_name=group_name,
                    reason="触发 OpenD 限频",
                )
                continue
            raise
        if _ret_ok(sdk, ret):
            return True, data
        last_data = data
        if _is_rate_limit_error(data) and attempt < max_retries:
            limiter.cooldown(
                group_name=group_name,
                reason="触发 OpenD 限频",
            )
            continue
        return False, data
    return False, last_data


def test_moomoo_connection(
    *,
    host: str | None = None,
    port: int | None = None,
    sdk: str | None = None,
) -> dict[str, Any]:
    """Probe OpenD and enumerate watchlist groups, swallowing errors into ``ok``."""

    settings = get_moomoo_settings()
    effective_host = str(host or settings["host"]).strip() or DEFAULT_HOST
    try:
        effective_port = int(port if port is not None else settings["port"])
    except (TypeError, ValueError):
        effective_port = settings["port"]
    effective_sdk = str(sdk or settings["sdk"]).strip().lower() or DEFAULT_SDK

    result: dict[str, Any] = {
        "ok": False,
        "sdk_used": "",
        "host": effective_host,
        "port": effective_port,
        "groups": [],
        "latency_ms": 0,
        "error": "",
    }
    start = time.monotonic()
    quote_ctx: Any = None
    try:
        check_opend_tcp(effective_host, effective_port)
        sdk_name, module = load_quote_sdk(effective_sdk)
        result["sdk_used"] = sdk_name
        quote_ctx = module.OpenQuoteContext(host=effective_host, port=effective_port)
        rows = _group_rows(module, quote_ctx)
        result["groups"] = [
            {
                "group_name": _text(row.get("group_name")),
                "group_type": _text(row.get("group_type")),
            }
            for row in rows
            if _text(row.get("group_name"))
        ]
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc) or type(exc).__name__
    finally:
        if quote_ctx is not None:
            try:
                quote_ctx.close()
            except Exception:
                pass
        result["latency_ms"] = round((time.monotonic() - start) * 1000)
    return result


def fetch_moomoo_watchlist(
    *,
    host: str | None = None,
    port: int | None = None,
    sdk: str | None = None,
    groups: list[str] | None = None,
    us_only: bool = True,
    equities_only: bool = True,
    include_system_groups: bool | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    sleep_fn: Callable[[float], Any] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    rate_limit_max_calls: int = RATE_LIMIT_MAX_CALLS,
    rate_limit_window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
) -> dict[str, Any]:
    """Pull the selected Moomoo watchlist groups and normalize every security."""

    settings = get_moomoo_settings()
    effective_host = str(host or settings["host"]).strip() or DEFAULT_HOST
    try:
        effective_port = int(port if port is not None else settings["port"])
    except (TypeError, ValueError):
        effective_port = settings["port"]
    effective_sdk = str(sdk or settings["sdk"]).strip().lower() or DEFAULT_SDK
    if include_system_groups is None:
        include_system_groups = bool(settings.get("include_system_groups", False))
    requested_groups: list[str] = []
    for name in groups or []:
        cleaned = str(name or "").strip()
        if cleaned and cleaned not in requested_groups:
            requested_groups.append(cleaned)

    _emit_progress(
        progress_cb,
        phase="connecting",
        current=0,
        total=0,
        current_group="",
        synced_groups=0,
        failed_groups=0,
        wait_seconds=0,
        message="正在连接 Moomoo OpenD...",
    )

    check_opend_tcp(effective_host, effective_port)
    sdk_name, module = load_quote_sdk(effective_sdk)
    limiter = _SlidingWindowRateLimiter(
        max_calls=rate_limit_max_calls,
        window_seconds=rate_limit_window_seconds,
        clock_fn=clock_fn,
        sleep_fn=sleep_fn,
        progress_cb=progress_cb,
    )

    warnings: list[str] = []
    skipped = {"non_us": 0, "non_equity": 0, "invalid": 0}
    group_payload: dict[str, dict[str, Any]] = {}
    synced_groups = 0
    failed_groups = 0
    total_groups = 0

    quote_ctx: Any = None
    try:
        quote_ctx = module.OpenQuoteContext(host=effective_host, port=effective_port)
        discovered = _sort_group_rows(_group_rows(module, quote_ctx))

        if requested_groups:
            selected_rows, match_warnings = _resolve_requested_group_rows(
                requested_groups, discovered
            )
            warnings.extend(match_warnings)
        else:
            selected_rows = _select_default_group_rows(
                discovered,
                include_system_groups=bool(include_system_groups),
            )

        total_groups = len(selected_rows)
        _emit_progress(
            progress_cb,
            phase="syncing",
            current=0,
            total=total_groups,
            current_group="",
            synced_groups=0,
            failed_groups=0,
            wait_seconds=0,
            message=f"准备同步 {total_groups} 个分组...",
        )

        for index, row in enumerate(selected_rows, start=1):
            name = _raw_group_name(row)
            display_name = name.strip()
            group_type = _text(row.get("group_type"))
            if index > 1:
                sleep_fn(GROUP_CALL_INTERVAL_SECONDS)
            _emit_progress(
                progress_cb,
                phase="syncing",
                current=index,
                total=total_groups,
                current_group=name,
                synced_groups=synced_groups,
                failed_groups=failed_groups,
                wait_seconds=0,
                message=f"同步分组 {index}/{total_groups} ({display_name})...",
            )
            try:
                ok, data = _call_user_security(module, quote_ctx, name, limiter)
            except Exception as exc:
                failed_groups += 1
                warnings.append(f"分组 {display_name} 拉取失败: {exc}")
                _emit_progress(
                    progress_cb,
                    phase="syncing",
                    current=index,
                    total=total_groups,
                    current_group=name,
                    synced_groups=synced_groups,
                    failed_groups=failed_groups,
                    wait_seconds=0,
                    message=f"分组 {display_name} 拉取失败: {exc}",
                )
                continue
            if not ok:
                failed_groups += 1
                warnings.append(f"分组 {display_name} 拉取失败: {data}")
                _emit_progress(
                    progress_cb,
                    phase="syncing",
                    current=index,
                    total=total_groups,
                    current_group=name,
                    synced_groups=synced_groups,
                    failed_groups=failed_groups,
                    wait_seconds=0,
                    message=f"分组 {display_name} 拉取失败: {data}",
                )
                continue

            records = _records(data)
            items: list[dict[str, str]] = []
            seen: set[str] = set()
            for record in records:
                raw_code = _text(record.get("code") or record.get("symbol") or "")
                stock_type = _text(record.get("stock_type") or "")
                symbol, market, skip_reason = normalize_moomoo_code(
                    raw_code,
                    stock_type=stock_type,
                    us_only=us_only,
                    equities_only=equities_only,
                )
                if skip_reason is not None:
                    if skip_reason in skipped:
                        skipped[skip_reason] += 1
                    else:
                        skipped["invalid"] += 1
                    continue
                if not symbol or symbol in seen:
                    continue
                seen.add(symbol)
                items.append(
                    {
                        "symbol": symbol,
                        "raw_code": raw_code,
                        "name": _text(record.get("name") or ""),
                        "market": market or "US",
                        "stock_type": stock_type or "UNKNOWN",
                    }
                )

            is_custom = _is_custom_group_type(group_type)
            if items or is_custom or requested_groups:
                group_payload[name] = {
                    "group_type": group_type,
                    "source": sdk_name,
                    "items": items,
                }
            synced_groups += 1
            _emit_progress(
                progress_cb,
                phase="syncing",
                current=index,
                total=total_groups,
                current_group=name,
                synced_groups=synced_groups,
                failed_groups=failed_groups,
                wait_seconds=0,
                message=f"已同步 {index}/{total_groups}: {display_name} ({len(items)} 只)",
            )

        _emit_progress(
            progress_cb,
            phase="done",
            current=total_groups,
            total=total_groups,
            current_group="",
            synced_groups=synced_groups,
            failed_groups=failed_groups,
            wait_seconds=0,
            message=(
                f"同步完成：成功 {synced_groups}/{total_groups} 个分组"
                f"；跳过非美股 {skipped['non_us']}、非正股 {skipped['non_equity']}、无效 {skipped['invalid']}"
                f"；警告 {len(warnings)} 条"
            ),
        )
    finally:
        if quote_ctx is not None:
            try:
                quote_ctx.close()
            except Exception:
                pass

    return {
        "source": sdk_name,
        "host": effective_host,
        "port": effective_port,
        "synced_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "groups": group_payload,
        "group_count": len(group_payload),
        "skipped": skipped,
        "warnings": warnings,
    }
