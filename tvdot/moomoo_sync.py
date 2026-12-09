"""Optional Moomoo OpenD client for pulling watchlist groups and securities.

The ``moomoo-api`` (or ``futu-api``) package is an optional dependency and is
only imported lazily inside :func:`load_quote_sdk`.  Every connection is
released in a ``finally`` block, and a fast TCP pre-check keeps the UI from
blocking for a long time when Moomoo OpenD is not running.
"""

from __future__ import annotations

from datetime import datetime, timezone
import importlib
import importlib.util
import os
import socket
import time
from typing import Any

from tvdot.watchlist import normalize_moomoo_code

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 11111
DEFAULT_SDK = "moomoo"
GROUP_CALL_INTERVAL_SECONDS = 0.25
_INSTALL_HINTS = {
    "moomoo": 'pip install "moomoo-api>=8.0.0"（或 uv pip install moomoo-api）',
    "futu": 'pip install "futu-api>=8.0.0"（或 uv pip install futu-api）',
}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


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
    return {
        "host": host,
        "port": port,
        "sdk": sdk,
        "groups": _parse_groups(groups_raw),
        "groups_text": groups_raw,
        "us_only": _env_bool("MOOMOO_US_ONLY", True),
        "equities_only": _env_bool("MOOMOO_EQUITIES_ONLY", True),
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
) -> dict[str, Any]:
    """Pull the selected Moomoo watchlist groups and normalize every security."""

    settings = get_moomoo_settings()
    effective_host = str(host or settings["host"]).strip() or DEFAULT_HOST
    try:
        effective_port = int(port if port is not None else settings["port"])
    except (TypeError, ValueError):
        effective_port = settings["port"]
    effective_sdk = str(sdk or settings["sdk"]).strip().lower() or DEFAULT_SDK
    requested_groups = [str(name).strip() for name in (groups or []) if str(name).strip()]

    check_opend_tcp(effective_host, effective_port)
    sdk_name, module = load_quote_sdk(effective_sdk)

    warnings: list[str] = []
    skipped = {"non_us": 0, "non_equity": 0, "invalid": 0}
    group_payload: dict[str, dict[str, Any]] = {}

    quote_ctx: Any = None
    try:
        quote_ctx = module.OpenQuoteContext(host=effective_host, port=effective_port)
        discovered = _group_rows(module, quote_ctx)
        discovered_names = {_text(row.get("group_name")) for row in discovered}
        discovered_names.discard("")

        if requested_groups:
            selected_names = []
            for name in requested_groups:
                if name in discovered_names:
                    selected_names.append(name)
                else:
                    warnings.append(f"未找到分组 {name}")
        else:
            selected_names = [_text(row.get("group_name")) for row in discovered]
            selected_names = [name for name in selected_names if name]

        for index, name in enumerate(selected_names):
            if index > 0:
                time.sleep(GROUP_CALL_INTERVAL_SECONDS)
            try:
                ret, data = quote_ctx.get_user_security(name)
                if not _ret_ok(module, ret):
                    warnings.append(f"分组 {name} 拉取失败: {data}")
                    continue
                records = _records(data)
            except Exception as exc:
                warnings.append(f"分组 {name} 拉取失败: {exc}")
                continue

            group_type = next(
                (
                    _text(row.get("group_type"))
                    for row in discovered
                    if _text(row.get("group_name")) == name
                ),
                "",
            )
            items: list[dict[str, str]] = []
            seen: set[str] = set()
            for row in records:
                raw_code = _text(row.get("code") or row.get("symbol") or "")
                stock_type = _text(row.get("stock_type") or "")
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
                        "name": _text(row.get("name") or ""),
                        "market": market or "US",
                        "stock_type": stock_type or "UNKNOWN",
                    }
                )

            if items or requested_groups:
                group_payload[name] = {
                    "group_type": group_type,
                    "source": sdk_name,
                    "items": items,
                }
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
