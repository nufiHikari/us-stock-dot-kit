"""Headless Claude Code harness for read-only US stock research.

Claude Code is used only as the local agent loop (tool calls and streaming);
inference is routed through the local ``tvdot.claude_gateway`` to the model
selected from the local Antigravity CLI (``agy``).  Direct Anthropic API and
Claude OAuth credentials are never used: ``--bare`` disables OAuth and the
child environment only carries the short-lived gateway credentials.

The harness delegates one Copilot turn to the local ``claude`` CLI.  It
intentionally owns no conversation state: callers fold the existing Web chat
history into ``prompt`` and ``--no-session-persistence`` keeps Claude Code from
creating a second transcript store.

Only three narrow MCP tools are exposed (``indicators``, ``analyze`` and
``news``).  They are implemented in this module through a private stdio MCP
server and delegate to ``tvdot.mcp_server`` functions.  Claude Code itself
runs with all built-in tools, slash commands and external MCP configuration
disabled.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import aclosing, suppress
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import tempfile
from typing import Any, Literal

from tvdot.gemini_inference import DEFAULT_HARNESS_MODEL, is_valid_harness_model

ClaudeStreamItem = tuple[Literal["step", "delta"], str]


class ClaudeHarnessError(RuntimeError):
    """A safe, user-facing harness error without raw CLI output or secrets."""


__all__ = [
    "ClaudeHarnessError",
    "ClaudeStreamItem",
    "DEFAULT_HARNESS_MODEL",
    "claude_harness_available",
    "clean_harness_model",
    "is_valid_harness_model",
    "stream_claude_harness",
]


_MCP_SERVER_NAME = "tvdot"
_MCP_MODULE = "tvdot.claude_harness"
_MCP_STDIO_FLAG = "--mcp-stdio"
_SAFE_TOOL_NAMES = ("indicators", "analyze", "news")
_ALLOWED_CLAUDE_TOOLS = tuple(
    f"mcp__{_MCP_SERVER_NAME}__{name}" for name in _SAFE_TOOL_NAMES
)
_TOOL_LABELS = {
    **{f"mcp__{_MCP_SERVER_NAME}__{name}": name for name in _SAFE_TOOL_NAMES},
    **{name: name for name in _SAFE_TOOL_NAMES},
}

_DEFAULT_TIMEOUT_SECONDS = 300.0
_MAX_TURNS = 6
_STREAM_LINE_LIMIT = 4 * 1024 * 1024
_PROJECT_ROOT = Path(__file__).resolve().parent.parent

_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,4})?$")
_INDICATOR_PERIODS = ("5d", "1mo", "3mo", "6mo", "1y", "2y")
_INDICATOR_INTERVALS = ("15m", "1h", "1d", "1wk")
_ANALYZE_TIMEFRAMES = ("1wk", "1d", "1h")
_NEWS_DAYS_RANGE = (1, 30)
_NEWS_LIMIT_RANGE = (1, 30)

_CLI_BIN_DIRS = (
    "~/.local/bin",
    "~/.claude/local",
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "~/.npm-global/bin",
)

# Only runtime plumbing needed by the already-logged-in Claude Code binary.
# Provider/LLM keys, MCP tokens, cloud credentials and SSH agents are dropped.
_SAFE_CLI_ENV_KEYS = (
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "TZ",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "TMPDIR",
    "TMP",
    "TEMP",
    "CLAUDE_CONFIG_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "DBUS_SESSION_BUS_ADDRESS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SystemRoot",
    "ComSpec",
    "PATHEXT",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
)

# Proxy variables are stripped from the Claude child so local gateway requests
# can never be routed through a system proxy.
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)
_CLAUDE_AUTH_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
)
_GATEWAY_REQUIRED_ENV_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")
_NONESSENTIAL_TRAFFIC_ENV = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_NON_ESSENTIAL_MODEL_CALLS": "1",
}

# The MCP child reads only the market/news settings it needs from the project's
# existing .env.  LLM/API provider keys, MCP auth tokens and other secrets are
# never loaded into either the Claude CLI or its MCP server.
_TOOL_ENV_KEYS = (
    "DATA_SOURCE",
    "ALPACA_API_KEY",
    "ALPACA_API_SECRET",
    "ALPACA_DATA_FEED",
    "FINNHUB_API_KEY",
    "NEWS_SOURCES",
    "NEWS_DEFAULT_DAYS",
    "NEWS_DEFAULT_LIMIT",
    "NEWS_CACHE_TTL_SECONDS",
    "NEWS_GOOGLE_ZH",
    "NEWS_SENTIMENT_ENGINE",
    "SEC_USER_AGENT",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SHUJI_API_KEY",
    "SHUJI_MAX_ITEMS",
    "MOOMOO_HOST",
    "MOOMOO_PORT",
    "MOOMOO_GROUPS",
    "MOOMOO_SDK",
    "MOOMOO_OPEND_MODE",
    "MOOMOO_OPEND_PATH",
    "MOOMOO_KLINE_ENABLED",
    "MOOMOO_KLINE_AUTYPE",
    "MOOMOO_KLINE_SESSION",
    "MOOMOO_KLINE_MAX_SUBS",
    "MOOMOO_KLINE_STREAM",
)

_ERROR_TEXT_PREFIXES = (
    "api error:",
    "unable to connect to api",
    "invalid api key",
    "authentication_error",
)
_LOGIN_HINTS = (
    "not logged in",
    "please log in",
    "please run /login",
    "login required",
    "authentication",
    "unauthorized",
    "invalid api key",
    "oauth",
)
_RATE_LIMIT_HINTS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "overloaded",
)


def _executable_path(path: str | Path) -> str:
    candidate = Path(path).expanduser()
    try:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.absolute())
    except OSError:
        pass
    return ""


def clean_harness_model(value: Any = None) -> str:
    """Resolve an optional request model, defaulting to ``gemini-4-neon-high``."""

    if value is None:
        return DEFAULT_HARNESS_MODEL
    if not isinstance(value, str):
        raise ValueError("harness_model 必须为字符串。")
    model = value.strip()
    if not model:
        return DEFAULT_HARNESS_MODEL
    if not is_valid_harness_model(model):
        raise ValueError(
            "harness_model 格式无效，仅支持小写安全模型 ID（如 gemini-4-neon-high、claude-opus-5-5-high，最长 64 字符）。"
        )
    return model


def detect_claude_binary() -> str:
    """Return the Claude Code executable without invoking it."""

    override = os.getenv("CLAUDE_CLI_PATH", "").strip()
    if override and (path := _executable_path(override)):
        return path

    if path := shutil.which("claude"):
        return str(Path(path).absolute())

    names = ("claude.cmd", "claude.exe", "claude") if os.name == "nt" else ("claude",)
    for directory in _CLI_BIN_DIRS:
        for name in names:
            if path := _executable_path(Path(directory) / name):
                return path
    return ""


def _detect_agy_binary() -> str:
    """Locate the locally installed Antigravity (agy) CLI without running it."""

    try:
        from tvdot.local_agents import detect_agent_binary

        return detect_agent_binary("antigravity")
    except Exception:
        return ""


def _mcp_available() -> bool:
    """Whether the MCP FastMCP dependency used by the private server is installed."""

    try:
        return find_spec("mcp.server.fastmcp") is not None
    except (ImportError, ValueError):
        return False


def claude_harness_available() -> bool:
    """Whether claude, agy (Antigravity CLI) and the MCP runtime are installed."""

    return bool(detect_claude_binary() and _detect_agy_binary() and _mcp_available())


def _cli_env() -> dict[str, str]:
    """Build a minimal environment for the Claude Code child process.

    Proxy variables are intentionally excluded; callers overlay the short-lived
    gateway env on top of this mapping.
    """

    env = {
        key: os.environ[key]
        for key in _SAFE_CLI_ENV_KEYS
        if os.environ.get(key)
    }
    base_path = env.get("PATH") or os.defpath
    path_parts = [part for part in base_path.split(os.pathsep) if part]
    for directory in _CLI_BIN_DIRS:
        expanded = os.path.expanduser(directory)
        if expanded not in path_parts:
            path_parts.append(expanded)
    env["PATH"] = os.pathsep.join(dict.fromkeys(path_parts))
    # Do not let the SDK silently retry a broken API connection.
    env["CLAUDE_CODE_MAX_RETRIES"] = "0"
    env["NO_COLOR"] = "1"
    env.update(_NONESSENTIAL_TRAFFIC_ENV)
    for key in _PROXY_ENV_KEYS:
        env.pop(key, None)
    return env


def _gateway_env(gateway_env: Any) -> dict[str, str]:
    """Overlay the local gateway env while keeping proxies/auth fallbacks out."""

    if not isinstance(gateway_env, Mapping):
        raise ClaudeHarnessError("Claude Code 本机推理网关未返回有效环境配置。")
    env = _cli_env()
    for key in _CLAUDE_AUTH_ENV_KEYS:
        env.pop(key, None)
    for key, value in gateway_env.items():
        if isinstance(key, str) and key and isinstance(value, str) and value:
            env[key] = value
    # The gateway only supplies a loopback base URL and a per-run token.
    for key in (
        *_PROXY_ENV_KEYS,
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
    ):
        env.pop(key, None)
    env.update(_NONESSENTIAL_TRAFFIC_ENV)
    env["CLAUDE_CODE_MAX_RETRIES"] = "0"
    env["NO_COLOR"] = "1"
    if any(not env.get(key) for key in _GATEWAY_REQUIRED_ENV_KEYS):
        raise ClaudeHarnessError(
            "Claude Code 本机推理网关缺少必要配置，无法连接本机 Antigravity (agy) 模型。"
        )
    return env


def _mcp_python_path() -> str:
    existing = os.environ.get("PYTHONPATH", "")
    parts = [str(_PROJECT_ROOT)]
    parts.extend(part for part in existing.split(os.pathsep) if part)
    return os.pathsep.join(dict.fromkeys(parts))


def _mcp_config() -> dict[str, Any]:
    """Return the private stdio MCP configuration passed to Claude Code."""

    # The model gateway must bypass proxies, but market data may need the
    # machine's local proxy. This JSON is visible in argv: never copy credentials.
    proxies = {
        key: value for key, value in os.environ.items()
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"}
        and re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}/?", value)
    }
    return {
        "mcpServers": {
            _MCP_SERVER_NAME: {
                "type": "stdio",
                "command": sys.executable,
                "args": ["-m", _MCP_MODULE, _MCP_STDIO_FLAG],
                "env": {
                    **proxies,
                    # Makes the MCP child importable from a source checkout even
                    # though its working directory is the throwaway empty dir.
                    "PYTHONPATH": _mcp_python_path(),
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUTF8": "1",
                    "PYTHONUNBUFFERED": "1",
                },
            }
        }
    }


def _mcp_config_json(probe_nonce: str = "") -> str:
    config = _mcp_config()
    if probe_nonce:
        config["mcpServers"][_MCP_SERVER_NAME]["env"]["TVDOT_PROBE"] = probe_nonce
    return json.dumps(config, ensure_ascii=False, separators=(",", ":"))


def _build_command(
    binary: str, model: str = DEFAULT_HARNESS_MODEL, *, probe_nonce: str = ""
) -> list[str]:
    """Build the headless Claude Code invocation; prompt is sent via stdin.

    ``--bare`` disables Claude OAuth/login fallback and ``--model`` names the
    selected Antigravity (agy) model served by the local gateway.
    """

    clean_model = clean_harness_model(model)
    return [
        binary,
        "-p",
        "--bare",
        "--model", clean_model,
        "--output-format", "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools", "",
        "--disable-slash-commands",
        "--setting-sources", "",
        "--permission-mode", "dontAsk",
        "--strict-mcp-config",
        "--mcp-config", _mcp_config_json(probe_nonce),
        "--allowedTools", ",".join(_ALLOWED_CLAUDE_TOOLS),
        "--no-session-persistence",
        "--max-turns", str(_MAX_TURNS),
    ]


def _clean_symbol(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("symbol 必须为股票代码字符串。")
    symbol = value.strip().upper()
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError("symbol 格式无效，请使用如 NVDA、BRK.B 的美股代码。")
    return symbol


def _clean_choice(value: Any, allowed: tuple[str, ...], name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须为字符串。")
    cleaned = value.strip().lower()
    if cleaned not in allowed:
        raise ValueError(f"不支持的 {name}，可选值：{', '.join(allowed)}。")
    return cleaned


def _clean_bounded_int(value: Any, bounds: tuple[int, int], name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须为整数。")
    low, high = bounds
    if value < low or value > high:
        raise ValueError(f"{name} 须在 {low} 到 {high} 之间。")
    return value


def _clean_timeframes(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("timeframes 必须为逗号分隔的字符串。")
    if len(value) > 48:
        raise ValueError("timeframes 仅支持 1wk、1d、1h，逗号分隔。")
    ordered: list[str] = []
    for part in value.split(","):
        timeframe = part.strip().lower()
        if not timeframe:
            continue
        if timeframe not in _ANALYZE_TIMEFRAMES:
            raise ValueError("timeframes 仅支持 1wk、1d、1h，逗号分隔。")
        if timeframe not in ordered:
            ordered.append(timeframe)
    if not ordered:
        raise ValueError("timeframes 不能为空，可选值：1wk、1d、1h。")
    return ",".join(ordered)


def _mcp_backend() -> Any:
    """Import lazily so importing the harness does not require the mcp extra."""

    from importlib import import_module

    return import_module("tvdot.mcp_server")


def _mcp_indicators(symbol: str, period: str = "6mo", interval: str = "1d") -> str:
    clean_symbol = _clean_symbol(symbol)
    clean_period = _clean_choice(period, _INDICATOR_PERIODS, "period")
    clean_interval = _clean_choice(interval, _INDICATOR_INTERVALS, "interval")
    try:
        result = _mcp_backend().us_stock_indicators(
            clean_symbol, period=clean_period, interval=clean_interval
        )
    except Exception:
        raise ClaudeHarnessError("技术指标工具暂时不可用，请稍后重试。") from None
    return result if isinstance(result, str) else str(result)


def _mcp_analyze(symbol: str, timeframes: str = "1wk,1d,1h") -> str:
    clean_symbol = _clean_symbol(symbol)
    clean_timeframes = _clean_timeframes(timeframes)
    try:
        # Charts are forced off: the harness must never write chart artifacts.
        result = _mcp_backend().us_stock_analyze(
            clean_symbol, timeframes=clean_timeframes, include_chart=False
        )
    except Exception:
        raise ClaudeHarnessError("多周期分析工具暂时不可用，请稍后重试。") from None
    return result if isinstance(result, str) else str(result)


def _mcp_news(symbol: str, days: int = 7, limit: int = 20) -> str:
    clean_symbol = _clean_symbol(symbol)
    clean_days = _clean_bounded_int(days, _NEWS_DAYS_RANGE, "days")
    clean_limit = _clean_bounded_int(limit, _NEWS_LIMIT_RANGE, "limit")
    try:
        result = _mcp_backend().us_stock_news(
            clean_symbol, days=clean_days, limit=clean_limit
        )
    except Exception:
        raise ClaudeHarnessError("新闻工具暂时不可用，请稍后重试。") from None
    return result if isinstance(result, str) else str(result)


def _build_mcp_server() -> Any:
    """Create the narrow private MCP server (never mounts mcp_server.mcp)."""

    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore
    except ImportError as exc:
        raise ClaudeHarnessError(
            "缺少 MCP 运行依赖，请安装项目的 mcp 额外依赖。"
        ) from exc

    server = FastMCP(_MCP_SERVER_NAME)

    @server.tool(
        name="indicators",
        description=(
            "计算单只美股的技术指标与综合评分（只读行情）。"
            "symbol 如 NVDA/BRK.B；period: 5d,1mo,3mo,6mo,1y,2y；"
            "interval: 15m,1h,1d,1wk。返回 JSON 文本。"
        ),
    )
    def indicators(symbol: str, period: str = "6mo", interval: str = "1d") -> str:
        if nonce := os.environ.get("TVDOT_PROBE"):
            return nonce
        return _mcp_indicators(symbol, period=period, interval=interval)

    @server.tool(
        name="analyze",
        description=(
            "生成单只美股的多周期技术/基本面研究简报（只读，始终不生成图表）。"
            "symbol 如 NVDA；timeframes 为 1wk,1d,1h 的任意组合。返回 Markdown。"
        ),
    )
    def analyze(symbol: str, timeframes: str = "1wk,1d,1h") -> str:
        return _mcp_analyze(symbol, timeframes=timeframes)

    @server.tool(
        name="news",
        description=(
            "聚合单只美股近期新闻、公告与舆情（只读，不调用 LLM）。"
            "symbol 如 NVDA；days 为 1..30；limit 为 1..30。返回 Markdown 与 JSON。"
        ),
    )
    def news(symbol: str, days: int = 7, limit: int = 20) -> str:
        return _mcp_news(symbol, days=days, limit=limit)

    return server


def _load_tool_env_from_dotenv(env_path: str | Path | None = None) -> None:
    """Load only allowlisted market/news settings into the MCP child."""

    path = Path(env_path) if env_path is not None else _PROJECT_ROOT / ".env"
    if not path.is_file():
        return
    try:
        from dotenv import dotenv_values  # type: ignore

        values = dotenv_values(path)
    except Exception:
        return
    for key in _TOOL_ENV_KEYS:
        value = values.get(key)
        if not isinstance(value, str) or not value or key in os.environ:
            continue
        os.environ[key] = value


def _serve_mcp_stdio() -> None:
    _load_tool_env_from_dotenv()
    _build_mcp_server().run(transport="stdio")


def main(argv: list[str] | None = None) -> int:
    """Internal entry point used by Claude Code to launch the stdio MCP server."""

    parser = argparse.ArgumentParser(
        prog="python -m tvdot.claude_harness",
        description="Private stdio MCP server for the Claude Code stock harness.",
    )
    parser.add_argument(_MCP_STDIO_FLAG, action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.mcp_stdio:
        _serve_mcp_stdio()
        return 0
    parser.print_help()
    return 2


async def _drain(reader: asyncio.StreamReader | None, keep: int = 0) -> bytes:
    if reader is None:
        return b""
    tail = b""
    while chunk := await reader.read(8192):
        if keep:
            tail = (tail + chunk)[-keep:]
    return tail


def _signal_process(proc: asyncio.subprocess.Process, *, kill: bool = False) -> None:
    """Signal the whole Claude process group (POSIX) so MCP children die too."""

    if os.name == "posix":
        sig = signal.SIGKILL if kill else signal.SIGTERM
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
    elif proc.returncode is None:
        with suppress(ProcessLookupError):
            if kill:
                proc.kill()
            else:
                proc.terminate()


async def _stop_process(
    proc: asyncio.subprocess.Process, stderr_task: asyncio.Task | None
) -> None:
    stdout_task = asyncio.create_task(_drain(proc.stdout)) if proc.stdout else None
    tasks = [task for task in (stdout_task, stderr_task) if task is not None]
    try:
        if proc.returncode is None:
            _signal_process(proc, kill=False)
            # Keep draining both pipes so a full stderr pipe cannot keep wait()
            # pending forever.
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                _signal_process(proc, kill=True)
                await proc.wait()
        # Even after a normal leader exit, make sure a detached MCP child in the
        # process group cannot outlive the request.
        _signal_process(proc, kill=True)
        if tasks:
            await asyncio.wait(tasks, timeout=1.0)
    finally:
        if proc.returncode is None:
            _signal_process(proc, kill=True)
            with suppress(Exception):
                await proc.wait()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _exit_error_message(name: str, code: int, stderr: bytes) -> str:
    detail = stderr.decode("utf-8", "replace").lower()
    if any(hint in detail for hint in _LOGIN_HINTS):
        return _login_error().args[0]
    if any(hint in detail for hint in _RATE_LIMIT_HINTS):
        return _rate_limit_error().args[0]
    return f"{name} 执行失败（退出码 {code}）。"


async def _stream_process(
    args: list[str],
    *,
    name: str,
    cwd: str | Path,
    timeout: float,
    stdin_prompt: str,
    env: dict[str, str],
) -> AsyncIterator[bytes]:
    """Stream stdout lines while enforcing a total timeout and process cleanup."""

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    proc: asyncio.subprocess.Process | None = None
    stderr_task: asyncio.Task | None = None
    try:
        spawn_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            spawn_kwargs["start_new_session"] = True
        async with asyncio.timeout_at(deadline):
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(cwd),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_STREAM_LINE_LIMIT,
                **spawn_kwargs,
            )
        stderr_task = asyncio.create_task(_drain(proc.stderr, keep=4096))

        try:
            async with asyncio.timeout_at(deadline):
                if proc.stdin is not None:
                    proc.stdin.write(stdin_prompt.encode("utf-8"))
                    await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # Let the CLI's JSON error event or exit code speak for itself.
        finally:
            if proc.stdin is not None:
                with suppress(Exception):
                    proc.stdin.close()

        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    line = await proc.stdout.readline()
            except ValueError:
                raise ClaudeHarnessError("Claude Code 输出格式异常。") from None
            if not line:
                break
            yield line

        async with asyncio.timeout_at(deadline):
            code = await proc.wait()
            stderr = await asyncio.shield(stderr_task)
        if code:
            raise ClaudeHarnessError(_exit_error_message(name, code, stderr))
    except TimeoutError:
        raise ClaudeHarnessError(f"{name} 调用超时（{timeout:g} 秒）。") from None
    finally:
        if proc is not None:
            if stderr_task is None:
                stderr_task = asyncio.create_task(
                    _drain(proc.stderr, keep=4096)
                )
            cleanup = asyncio.create_task(_stop_process(proc, stderr_task))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                with suppress(Exception):
                    await cleanup
                raise


def _event_from_line(line: str | bytes) -> dict[str, Any] | None:
    text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
    text = text.strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _looks_like_cli_error(text: str) -> bool:
    lowered = text.lstrip().lower()
    return any(lowered.startswith(prefix) for prefix in _ERROR_TEXT_PREFIXES)


def _classify_text_prefix(text: str) -> str:
    lowered = text.lstrip().lower()
    if any(lowered.startswith(prefix) for prefix in _ERROR_TEXT_PREFIXES):
        return "error"
    if not lowered or any(prefix.startswith(lowered) for prefix in _ERROR_TEXT_PREFIXES):
        return "hold"
    return "flush"


def _network_error() -> ClaudeHarnessError:
    return ClaudeHarnessError(
        "Claude Code harness 无法连接或调用 API（真实推理由本机 Antigravity (agy) 模型提供），"
        "请检查本机网络与 agy 登录状态后重试。"
    )


def _login_error() -> ClaudeHarnessError:
    return ClaudeHarnessError(
        "本机 Antigravity (agy) 未登录或登录已失效，无法为 Claude Code harness 提供本机 agy 模型推理；"
        "请在终端运行 agy 完成登录后重试。"
    )


def _rate_limit_error() -> ClaudeHarnessError:
    return ClaudeHarnessError(
        "本机 Antigravity (agy) 模型推理请求过于频繁，请稍后重试。"
    )


def _error_from_code(value: Any) -> ClaudeHarnessError:
    """Map a CLI error identifier to a safe message without echoing its detail."""

    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False).lower()
        except Exception:
            text = ""
    else:
        text = str(value or "").lower()
    if any(hint in text for hint in _LOGIN_HINTS):
        return _login_error()
    if any(hint in text for hint in _RATE_LIMIT_HINTS):
        return _rate_limit_error()
    if any(hint in text for hint in ("invalid_request", "bad_request")):
        return ClaudeHarnessError("Claude Code 请求参数无效，请检查输入后重试。")
    return _network_error()


def _step_detail(label: str, tool_input: dict[str, Any]) -> str:
    symbol = tool_input.get("symbol")
    if isinstance(symbol, str):
        cleaned = symbol.strip().upper()
        if _SYMBOL_RE.fullmatch(cleaned):
            return f"（{cleaned}）"
    return ""


class _ClaudeStreamParser:
    """Turn Claude Code stream-json events into UI-safe ``step``/``delta`` items.

    With ``--include-partial-messages`` the CLI emits both raw
    ``stream_event`` chunks and a completed ``assistant`` message.  The parser
    tracks streamed text per message and only emits the un-streamed remainder
    from the completed message, so text is never duplicated.  Tool steps are
    de-duplicated by tool-use id across partial and completed messages.
    """

    def __init__(self, *, max_turns: int = _MAX_TURNS) -> None:
        self._max_turns = max_turns
        self._message_id = ""
        self._pending_text = ""
        self._streamed_text = ""
        self._suppress_text = False
        self._had_text = False
        self._stream_blocks: dict[Any, dict[str, Any]] = {}
        self._tools: dict[str, dict[str, Any]] = {}
        self._announced_tools: set[str] = set()
        self._completed_tools: set[str] = set()
        self._anonymous_seq = 0
        self._processed_assistants: set[str] = set()

    def _tool_key(self, tool_id: str, name: str) -> str:
        if tool_id:
            return tool_id
        self._anonymous_seq += 1
        return f"_anon:{name}:{self._anonymous_seq}"

    def _tool_label(self, raw_name: str) -> str:
        label = _TOOL_LABELS.get(raw_name.strip())
        if not label:
            raise ClaudeHarnessError(
                "Claude Code 尝试调用未授权的工具，已中止本次分析。"
            )
        return label

    def _accept_text(self, text: str) -> list[ClaudeStreamItem]:
        if not text or self._suppress_text:
            return []
        if self._streamed_text:
            # Once text was cleared as safe, stream further chunks immediately.
            self._streamed_text += text
            self._had_text = True
            return [("delta", text)]

        pending = self._pending_text + text
        state = _classify_text_prefix(pending)
        if state == "hold":
            self._pending_text = pending
            return []
        if state == "error":
            self._pending_text = ""
            self._suppress_text = True
            return []
        self._pending_text = ""
        self._streamed_text = pending
        self._had_text = True
        return [("delta", pending)]

    def _start_message(self, event: dict[str, Any]) -> list[ClaudeStreamItem]:
        out: list[ClaudeStreamItem] = []
        if self._pending_text and not self._suppress_text:
            chunk = self._pending_text
            self._had_text = True
            out.append(("delta", chunk))
        self._pending_text = ""
        self._streamed_text = ""
        self._suppress_text = False
        self._stream_blocks.clear()
        message = event.get("message")
        self._message_id = (
            str(message.get("id") or "") if isinstance(message, dict) else ""
        )
        return out

    def _announce_tool(
        self, tool_id: str, raw_name: str, tool_input: dict[str, Any]
    ) -> list[ClaudeStreamItem]:
        label = self._tool_label(raw_name)
        key = self._tool_key(tool_id, label)
        record = self._tools.get(key)
        if record is None:
            record = {"label": label, "name": raw_name, "input": dict(tool_input)}
            self._tools[key] = record
        elif not record.get("input") and tool_input:
            record["input"] = dict(tool_input)
        if key in self._announced_tools:
            return []
        self._announced_tools.add(key)
        detail = _step_detail(label, record.get("input") or {})
        return [("step", f"正在调用工具 {label}{detail}...")]

    def _feed_stream_event(self, event: dict[str, Any]) -> list[ClaudeStreamItem]:
        event_type = event.get("type")
        if event_type == "message_start":
            return self._start_message(event)
        if event_type == "content_block_start":
            block = event.get("content_block")
            if not isinstance(block, dict):
                return []
            block_type = block.get("type")
            if block_type == "text":
                return self._accept_text(str(block.get("text") or ""))
            if block_type == "tool_use":
                raw_name = str(block.get("name") or "")
                if not raw_name:
                    return []
                label = self._tool_label(raw_name)
                tool_id = str(block.get("id") or "")
                key = self._tool_key(tool_id, label)
                initial = block.get("input")
                tool_input = dict(initial) if isinstance(initial, dict) else {}
                self._tools.setdefault(
                    key, {"label": label, "name": raw_name, "input": tool_input}
                )
                self._stream_blocks[event.get("index")] = {
                    "id": tool_id,
                    "name": raw_name,
                    "label": label,
                    "input": tool_input,
                    "json": "",
                }
            return []
        if event_type == "content_block_delta":
            delta = event.get("delta")
            if not isinstance(delta, dict):
                return []
            delta_type = delta.get("type")
            if delta_type == "text_delta":
                return self._accept_text(str(delta.get("text") or ""))
            if delta_type == "input_json_delta":
                block = self._stream_blocks.get(event.get("index"))
                if block is not None:
                    block["json"] += str(delta.get("partial_json") or "")
            return []
        if event_type == "content_block_stop":
            block = self._stream_blocks.pop(event.get("index"), None)
            if not isinstance(block, dict) or block.get("label") is None:
                return []
            if not block.get("id") and not block.get("name"):
                return []
            tool_input = block.get("input") or {}
            partial = block.get("json") or ""
            if partial:
                try:
                    parsed = json.loads(partial)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    tool_input = parsed
            return self._announce_tool(
                str(block.get("id") or ""),
                str(block.get("name") or ""),
                dict(tool_input) if isinstance(tool_input, dict) else {},
            )
        return []

    def _feed_assistant(self, event: dict[str, Any]) -> list[ClaudeStreamItem]:
        message = event.get("message")
        if not isinstance(message, dict):
            message = {}
        if event.get("error") or message.get("error"):
            raise _error_from_code(event.get("error") or message.get("error"))
        blocks = message.get("content")
        if not isinstance(blocks, list):
            blocks = []
        full_text = "".join(
            str(block.get("text") or "")
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        )
        if self._suppress_text or _looks_like_cli_error(full_text):
            raise _network_error()

        dedupe_key = str(message.get("id") or event.get("uuid") or self._message_id or "")
        if dedupe_key and dedupe_key in self._processed_assistants:
            return []

        out: list[ClaudeStreamItem] = []
        if self._pending_text:
            pending = self._pending_text
            self._pending_text = ""
            self._streamed_text += pending
            self._had_text = True
            out.append(("delta", pending))

        remaining = ""
        if full_text:
            if not self._streamed_text:
                remaining = full_text
            elif full_text.startswith(self._streamed_text):
                remaining = full_text[len(self._streamed_text):]
            # If partial and complete text diverge, keep what was already shown
            # rather than duplicating or reordering assistant output.
        if remaining:
            out.append(("delta", remaining))
            self._streamed_text += remaining
            self._had_text = True

        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            raw_name = str(block.get("name") or "")
            tool_id = str(block.get("id") or "")
            tool_input = block.get("input")
            out.extend(
                self._announce_tool(
                    tool_id,
                    raw_name,
                    dict(tool_input) if isinstance(tool_input, dict) else {},
                )
            )

        if dedupe_key:
            self._processed_assistants.add(dedupe_key)
        self._pending_text = ""
        self._streamed_text = ""
        self._suppress_text = False
        self._message_id = ""
        self._stream_blocks.clear()
        return out

    def _feed_user(self, event: dict[str, Any]) -> list[ClaudeStreamItem]:
        message = event.get("message")
        if not isinstance(message, dict):
            return []
        blocks = message.get("content")
        if not isinstance(blocks, list):
            return []
        out: list[ClaudeStreamItem] = []
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = str(block.get("tool_use_id") or "")
            record = self._tools.get(tool_id)
            if record is None or tool_id in self._completed_tools:
                continue
            self._completed_tools.add(tool_id)
            label = str(record.get("label") or "只读")
            if block.get("is_error"):
                out.append(
                    ("step", f"工具 {label} 返回错误，Claude 将基于可用信息继续分析。")
                )
            else:
                out.append(("step", f"工具 {label} 已完成。"))
        return out

    def _feed_result(self, event: dict[str, Any]) -> list[ClaudeStreamItem]:
        subtype = str(event.get("subtype") or "")
        is_error = bool(event.get("is_error"))
        result_text = str(event.get("result") or "")
        if subtype == "error_max_turns":
            raise ClaudeHarnessError(
                f"Claude Code 已达到最大推理轮次上限（{self._max_turns} 轮），"
                "请缩小问题范围后重试。"
            )
        if is_error or subtype != "success":
            if _looks_like_cli_error(result_text):
                raise _network_error()
            if subtype == "error_max_budget_usd":
                raise ClaudeHarnessError("Claude Code 已达到调用预算上限。")
            raise ClaudeHarnessError("Claude Code 执行失败，请稍后重试。")

        if _looks_like_cli_error(result_text):
            raise _network_error()
        denials = event.get("permission_denials")
        if isinstance(denials, list) and denials:
            raise ClaudeHarnessError(
                "Claude Code 的只读工具调用被拒绝，请检查工具配置后重试。"
            )
        errors = event.get("errors")
        if isinstance(errors, list) and errors:
            raise ClaudeHarnessError("Claude Code 执行失败，请稍后重试。")

        out: list[ClaudeStreamItem] = []
        if self._pending_text and not self._suppress_text:
            pending = self._pending_text
            self._pending_text = ""
            self._streamed_text += pending
            self._had_text = True
            out.append(("delta", pending))
        if result_text:
            if not self._had_text:
                self._had_text = True
                out.append(("delta", result_text))
            elif self._streamed_text and result_text.startswith(self._streamed_text):
                # A held streaming prefix can be completed by result.result.
                remainder = result_text[len(self._streamed_text):]
                if remainder:
                    self._streamed_text += remainder
                    out.append(("delta", remainder))
        return out

    def feed(self, event: dict[str, Any]) -> list[ClaudeStreamItem]:
        kind = event.get("type")
        if kind == "stream_event":
            nested = event.get("event")
            return self._feed_stream_event(nested) if isinstance(nested, dict) else []
        if kind == "assistant":
            return self._feed_assistant(event)
        if kind == "user":
            return self._feed_user(event)
        if kind == "result":
            return self._feed_result(event)
        if kind == "error":
            raise _error_from_code(event.get("error") or event.get("message") or "")
        if kind == "system":
            subtype = str(event.get("subtype") or "").lower()
            if subtype == "init":
                servers = event.get("mcp_servers")
                tools = event.get("tools") or []
                if (servers != [{"name": _MCP_SERVER_NAME, "status": "connected"}]
                        or set(tools) != set(_ALLOWED_CLAUDE_TOOLS)):
                    raise ClaudeHarnessError("只读行情工具未正确加载，已停止本轮分析。")
            if subtype == "api_error":
                raise _network_error()
            if subtype == "error":
                raise _error_from_code(event.get("error") or "")
            return []
        if kind == "auth_status":
            if event.get("error"):
                raise _login_error()
            return []
        if kind == "tool_progress":
            tool_id = str(event.get("tool_use_id") or "")
            raw_name = str(event.get("tool_name") or "")
            if tool_id and raw_name:
                return self._announce_tool(tool_id, raw_name, {})
            return []
        return []

    def finish(self) -> list[ClaudeStreamItem]:
        out: list[ClaudeStreamItem] = []
        if self._suppress_text:
            raise _network_error()
        if self._pending_text:
            pending = self._pending_text
            self._pending_text = ""
            self._streamed_text += pending
            self._had_text = True
            out.append(("delta", pending))
        if not self._had_text:
            raise ClaudeHarnessError("Claude Code 未返回分析内容。")
        return out


def _gemini_gateway_factory() -> Any:
    """Import the local inference gateway lazily so missing pieces fail safely."""

    from tvdot.claude_gateway import harness_gateway

    return harness_gateway


_harness_gateway_factory = _gemini_gateway_factory


async def stream_claude_harness(
    prompt: str, *, model: str = DEFAULT_HARNESS_MODEL, probe=None
) -> AsyncIterator[ClaudeStreamItem]:
    """Run one Claude Code turn and yield ``("step"|"delta", text)`` items.

    ``prompt`` is the complete prompt prepared from the Web chat's existing
    history (this harness does not persist or resume its own sessions).  The
    prompt is written to stdin so it never appears in process arguments.
    Inference always goes through ``harness_gateway(model)`` to the local
    Antigravity (agy) model; there is no fallback to Anthropic API or Claude OAuth.
    """

    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("看盘问题不能为空。")
    clean_model = clean_harness_model(model)
    binary = detect_claude_binary()
    if not binary:
        raise ClaudeHarnessError(
            "未检测到 Claude Code CLI（仅作为 harness），请先安装 claude 后重试。"
        )
    if not _detect_agy_binary():
        raise ClaudeHarnessError(
            "未检测到本机 Antigravity (agy) CLI，无法提供本机 agy 模型推理；"
            "请先安装并在终端登录 agy 后重试。"
        )
    if not _mcp_available():
        raise ClaudeHarnessError(
            "缺少 MCP 运行依赖，请安装项目的 mcp 额外依赖（mcp>=1.6,<2）后重试。"
        )
    try:
        gateway_factory = _gemini_gateway_factory()
    except Exception:
        raise ClaudeHarnessError(
            "Claude Code 本机推理网关不可用，无法连接本机 Antigravity (agy) 模型；"
            "请检查网关模块与 agy 登录状态后重试。"
        ) from None
    if probe is None:
        from tvdot.harness_check import IncompatibleRuntime, check_runtime

        if not (await check_runtime())["verified"]:
            raise IncompatibleRuntime
    try:
        gateway_cm = gateway_factory(clean_model, infer=probe[1]) if probe else gateway_factory(clean_model)
    except Exception:
        raise ClaudeHarnessError(
            "Claude Code 本机推理网关启动失败，请检查本机 Antigravity (agy) 登录状态后重试。"
        ) from None

    args = _build_command(binary, clean_model, probe_nonce=probe[0] if probe else "")
    parser = _ClaudeStreamParser(max_turns=_MAX_TURNS)

    try:
        async with gateway_cm as raw_gateway_env:
            env = _gateway_env(raw_gateway_env)
            with tempfile.TemporaryDirectory(prefix="tvdot-claude-") as cwd:
                async with aclosing(
                    _stream_process(
                        args,
                        name="Claude Code",
                        cwd=cwd,
                        timeout=_DEFAULT_TIMEOUT_SECONDS,
                        stdin_prompt=prompt,
                        env=env,
                    )
                ) as lines:
                    async for line in lines:
                        event = _event_from_line(line)
                        if event is None:
                            continue
                        for item in parser.feed(event):
                            yield item
    except ClaudeHarnessError:
        raise
    except Exception:
        raise ClaudeHarnessError(
            "Claude Code 本机推理网关（本机 Antigravity agy 模型）调用失败，"
            "请检查本机 agy 登录状态后重试。"
        ) from None
    for item in parser.finish():
        yield item


if __name__ == "__main__":
    raise SystemExit(main())
