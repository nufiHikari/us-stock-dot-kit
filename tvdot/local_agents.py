"""Discover and stream headless local AI agent CLIs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, suppress
import json
import os
from pathlib import Path
import re
import shutil
import time
import tomllib

LOCAL_AGENT_PROVIDERS = ("antigravity", "codex")
_CLI_PATH_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin")
_CODEX_ACP_BIN = "lib/node_modules/@agentclientprotocol/codex-acp/node_modules/.bin/codex"
_TEST_PROMPT = "Reply with ONLY the word: OK. Do not run commands or read files."
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_LOGIN_ERROR_RE = re.compile(
    r"(?i)(?:"
    r"login|log\s*in|sign\s*in|not\s+logged\s+in|logged\s+out|unauthori[sz]ed|unauthenticated|"
    r"not\s+authenticated|authentication[\s_-]*(?:failed|required|error)|"
    r"auth(?:entication)?\s+(?:failed|required)|auth\s+required|"
    r"invalid[\s_-]+(?:api[\s_-]*key|token|credentials?)|incorrect\s+api\s+key|"
    r"api\s+key\s+(?:is\s+)?(?:invalid|incorrect|missing|required)|token\s+(?:expired|invalid)|"
    r"\b401\b|未登录|请(?:先)?登录|需要登录|登录(?:已)?(?:失效|过期)|认证失败"
    r")"
)
_MODEL_CACHE_TTL_SEC = 300.0
_MODEL_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_DEFAULT_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
_EMBEDDED_EFFORT_SUFFIX_RE = re.compile(r"-(?:low|medium|high|xhigh|max)$")
_CODEX_BIN_CANDIDATES = (
    "~/.local/bin/codex",
    "~/.npm-global/bin/codex",
    "/opt/homebrew/bin/codex",
    "/usr/local/bin/codex",
    "/usr/bin/codex",
)
_CODEX_DESKTOP_CANDIDATES = (
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "/usr/lib/chatgpt/resources/codex",
    "/opt/ChatGPT/resources/codex",
    "/opt/chatgpt/resources/codex",
)
_CODEX_EDITOR_CANDIDATES = (
    "~/.local/share/zed/external_agents/registry/npx/codex-acp/node_modules/.bin/codex",
    "~/Library/Application Support/Zed/external_agents/registry/npx/codex-acp/node_modules/.bin/codex",
    "~/.codex/plugins/.plugin-appserver/codex",
)


def is_login_error(error: object) -> bool:
    """Return True when CLI/API error text indicates missing or expired login."""

    return bool(_LOGIN_ERROR_RE.search(str(error or "")))


def antigravity_model_has_embedded_effort(model: str) -> bool:
    """Return True when an ``agy`` model ID ends with a thinking level."""

    return bool(_EMBEDDED_EFFORT_SUFFIX_RE.search((model or "").strip().lower()))


def _executable_path(path: str | Path) -> str:
    candidate = Path(path).expanduser()
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate.absolute())
    return ""


def _version_key(version: str) -> tuple[tuple[int, ...], bool, str]:
    release, _, suffix = version.partition("-")
    return tuple(map(int, re.findall(r"\d+", release))), not suffix, suffix


def detect_agent_binary(provider: str, custom_path: str = "") -> str:
    if provider not in LOCAL_AGENT_PROVIDERS:
        return ""
    if custom_path and (path := _executable_path(custom_path)):
        return path

    name = "agy" if provider == "antigravity" else "codex"
    if path := shutil.which(name):
        return str(Path(path).absolute())

    candidates = ["~/.local/bin/agy", "/opt/homebrew/bin/agy", "/usr/local/bin/agy"]
    if provider == "codex":
        env_path = os.environ.get("CODEX_CLI_PATH", "").strip()
        if env_path and (path := _executable_path(env_path)):
            return path

        for candidate in (
            *_CODEX_BIN_CANDIDATES,
            *_CODEX_DESKTOP_CANDIDATES,
            f"~/.npm-global/{_CODEX_ACP_BIN}",
        ):
            if path := _executable_path(candidate):
                return path

        cellar = Path("/opt/homebrew/Cellar/codex-acp")
        versions = sorted(cellar.glob("*"), key=lambda entry: _version_key(entry.name), reverse=True)
        candidates = [
            *(str(version / "libexec" / _CODEX_ACP_BIN) for version in versions),
            *_CODEX_EDITOR_CANDIDATES,
        ]
    for candidate in candidates:
        if path := _executable_path(candidate):
            return path
    return ""


def detect_all_local_agents(custom_provider: str = "", custom_path: str = "") -> dict:
    agents = {}
    for provider in LOCAL_AGENT_PROVIDERS:
        path = detect_agent_binary(provider, custom_path if provider == custom_provider else "")
        agents[provider] = {"available": bool(path), "path": path}
    return agents


def parse_antigravity_models_output(output: str) -> list[dict]:
    models: list[dict] = []
    seen: set[str] = set()
    for raw_line in output.splitlines():
        cleaned = _ANSI_RE.sub("", raw_line).strip()
        if not cleaned or "Fetching" in cleaned:
            continue
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._:/-]*)\s+(.+)$", cleaned)
        if match:
            model_id, label = match.group(1), match.group(2).strip()
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", cleaned):
            model_id, label = cleaned, cleaned
        else:
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        models.append(
            {
                "id": model_id,
                "label": label,
                "description": "",
                "efforts": [],
                "supports_effort": False,
            }
        )
    return models


async def discover_antigravity_models(binary: str, *, timeout: float = 30.0) -> tuple[list[dict], str]:
    # agy models startup and network fetch may exceed 10 seconds.
    if not binary:
        return [], "未检测到本机 agy CLI"

    proc: asyncio.subprocess.Process | None = None
    try:
        async with asyncio.timeout(timeout):
            proc = await asyncio.create_subprocess_exec(
                binary,
                "models",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_cli_env(),
                limit=2 * 1024 * 1024,
            )
            stdout, stderr = await proc.communicate()
    except TimeoutError:
        return [], f"读取 Antigravity 模型列表超时（{timeout:g} 秒）"
    except Exception as exc:
        return [], f"执行 agy models 失败：{exc}"
    finally:
        if proc is not None and proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    proc.kill()
                with suppress(Exception):
                    await proc.wait()

    if proc.returncode:
        err_text = _ANSI_RE.sub("", stderr.decode("utf-8", "replace")).strip()
        if not err_text:
            err_text = _ANSI_RE.sub("", stdout.decode("utf-8", "replace")).strip()
        concise = err_text.splitlines()[-1].strip()[:200] if err_text else ""
        return [], concise or f"agy models 退出码 {proc.returncode}"

    return parse_antigravity_models_output(stdout.decode("utf-8", "replace")), ""


def discover_codex_models(*, codex_home: str | Path | None = None) -> tuple[list[dict], str, str]:
    home = Path(codex_home or os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
    default_model = ""
    config_path = home / "config.toml"
    if config_path.is_file():
        with suppress(Exception):
            cfg = tomllib.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("model"), str):
                default_model = cfg["model"].strip()

    models: list[dict] = []
    seen: set[str] = set()
    error = ""
    cache_path = home / "models_cache.json"
    if cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            raw_models = data.get("models", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if isinstance(raw_models, list):
                for item in raw_models:
                    if not isinstance(item, dict):
                        continue
                    model_id = (_text(item.get("slug")) or _text(item.get("id"))).strip()
                    if not model_id or model_id in seen:
                        continue
                    visibility = item.get("visibility")
                    if visibility not in (None, "list") and model_id != default_model:
                        continue
                    label = (_text(item.get("display_name")) or _text(item.get("name")) or model_id).strip()
                    description = _text(item.get("description")).strip()
                    levels = item.get("supported_reasoning_levels")
                    efforts: list[str] = []
                    if isinstance(levels, list):
                        for lvl in levels:
                            eff = _text(lvl.get("effort") if isinstance(lvl, dict) else lvl).strip().lower()
                            if eff and eff not in efforts:
                                efforts.append(eff)
                    seen.add(model_id)
                    models.append(
                        {
                            "id": model_id,
                            "label": label,
                            "description": description,
                            "efforts": efforts or list(_DEFAULT_EFFORTS),
                            "supports_effort": True,
                        }
                    )
        except Exception as exc:
            error = f"读取 Codex 模型缓存失败：{exc}"

    if default_model and default_model not in seen:
        models.insert(
            0,
            {
                "id": default_model,
                "label": default_model,
                "description": "来自 ~/.codex/config.toml",
                "efforts": list(_DEFAULT_EFFORTS),
                "supports_effort": True,
            },
        )
    return models, default_model, error


async def list_local_agent_models(
    provider: str, custom_path: str = "", *, refresh: bool = False
) -> dict:
    if provider not in LOCAL_AGENT_PROVIDERS:
        return {
            "provider": provider,
            "available": False,
            "binary": "",
            "default_model": "",
            "models": [],
            "source": "",
            "cached": False,
            "error": "不支持的本地 Provider",
        }

    binary = detect_agent_binary(provider, custom_path)
    cache_key = (provider, binary)
    now = time.monotonic()
    if not refresh and (entry := _MODEL_CACHE.get(cache_key)):
        cached_at, cached_payload = entry
        if now - cached_at < _MODEL_CACHE_TTL_SEC:
            return {**cached_payload, "cached": True}

    if provider == "antigravity":
        models, error = await discover_antigravity_models(binary)
        default_model = ""
        source = "agy models"
    else:
        models, default_model, error = discover_codex_models()
        source = "codex models_cache.json"

    payload = {
        "provider": provider,
        "available": bool(binary),
        "binary": binary,
        "default_model": default_model,
        "models": models,
        "source": source,
        "cached": False,
        "error": error,
    }
    if models:
        _MODEL_CACHE[cache_key] = (time.monotonic(), dict(payload))
    return payload


def build_agent_prompt(system_prompt: str, messages: list[dict[str, str]]) -> str:
    sections = [
        system_prompt.strip(),
        "仅基于提供的行情与指标数据进行中文分析回答。禁止修改项目文件，不要执行无关本地命令。",
    ]
    if messages[:-1]:
        labels = {"user": "用户", "assistant": "助手"}
        history = "\n\n".join(
            f"{labels.get(message.get('role'), '消息')}：{message.get('content', '')}"
            for message in messages[:-1]
        )
        sections.append(f"历史对话\n{history}")
    if messages:
        sections.append(f"当前问题与数据\n{messages[-1].get('content', '')}")
    return "\n\n".join(sections)


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    paths = env.get("PATH", os.defpath).split(os.pathsep)
    for directory in _CLI_PATH_DIRS:
        path = os.path.expanduser(directory)
        if path not in paths:
            paths.append(path)
    env["PATH"] = os.pathsep.join(paths)
    return env


def _event(line: str | bytes) -> dict:
    try:
        data = json.loads(line)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _error_message(event: dict) -> str:
    error = event.get("error")
    return _text(error) or _text(_object(error).get("message")) or _text(event.get("message"))


def parse_antigravity_line(line: str | bytes, *, had_delta: bool = False) -> str:
    event = _event(line)
    if event.get("event") == "step_update":
        step = _object(event.get("step_update"))
        if step.get("step_type") == "agent_response":
            return _text(step.get("text_delta"))
    if event.get("event") == "result":
        result = _object(event.get("result"))
        if result.get("status") != "SUCCESS":
            detail = _error_message(result) or _text(result.get("response")) or "未返回错误详情"
            raise RuntimeError(f"Antigravity CLI {result.get('status') or '失败'}：{detail}")
        if not had_delta:
            return _text(result.get("response"))
    return ""


def parse_codex_line(line: str | bytes, *, streamed_text: dict[str, str] | None = None) -> str:
    event = _event(line)
    kind = event.get("type")
    if kind in ("error", "turn.failed"):
        raise RuntimeError(f"Codex CLI {kind}：{_error_message(event) or '未返回错误详情'}")

    item = _object(event.get("item"))
    if item.get("type") not in (None, "agent_message"):
        return ""
    if streamed_text is None:
        streamed_text = {}
    item_id = item.get("id") or event.get("item_id") or ""
    previous = streamed_text.get(item_id, streamed_text.get("", ""))
    if kind in ("item.delta", "item.updated", "agent_message.delta", "item.agent_message.delta", "response.output_text.delta"):
        delta = event.get("delta") or item.get("delta") or item.get("text_delta") or event.get("text_delta")
        if chunk := _text(delta) or _text(_object(delta).get("text")):
            streamed_text[item_id] = previous + chunk
            return chunk
        if kind == "item.updated" and item.get("type") == "agent_message":
            current = _text(item.get("text"))
            if current.startswith(previous):
                streamed_text[item_id] = current
                return current[len(previous):]
    if kind == "item.completed" and item.get("type") == "agent_message":
        current = _text(item.get("text"))
        streamed_text.pop(item_id, None)
        if item_id:
            streamed_text.pop("", None)
        if previous:
            return current[len(previous):] if current.startswith(previous) else ""
        return current
    return ""


async def _drain(reader: asyncio.StreamReader, keep: int = 0) -> bytes:
    tail = b""
    while chunk := await reader.read(8192):
        if keep:
            tail = (tail + chunk)[-keep:]
    return tail


async def _stop_process(proc: asyncio.subprocess.Process, stderr_task: asyncio.Task) -> None:
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            proc.terminate()
    # A full pipe can keep asyncio's process wait pending even after termination.
    stdout_task = asyncio.create_task(_drain(proc.stdout))
    tasks = (stdout_task, stderr_task)
    try:
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except TimeoutError:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
            await proc.wait()
        await asyncio.wait(tasks, timeout=2)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _stream_process(
    args: list[str], *, name: str, cwd: str | Path, timeout: float, stdin_prompt: str | None = None
) -> AsyncIterator[bytes]:
    deadline = asyncio.get_running_loop().time() + timeout
    try:
        async with asyncio.timeout_at(deadline):
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=cwd,
                env=_cli_env(),
                stdin=asyncio.subprocess.PIPE if stdin_prompt is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=4 * 1024 * 1024,
            )
        stderr_task = asyncio.create_task(_drain(proc.stderr, keep=4096))
        try:
            if stdin_prompt is not None:
                try:
                    async with asyncio.timeout_at(deadline):
                        proc.stdin.write(stdin_prompt.encode("utf-8"))
                        await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Read the CLI's own error event or stderr below.
                finally:
                    proc.stdin.close()

            while True:
                async with asyncio.timeout_at(deadline):
                    line = await proc.stdout.readline()
                if not line:
                    break
                yield line
            async with asyncio.timeout_at(deadline):
                code = await proc.wait()
                stderr = await asyncio.shield(stderr_task)
            if code:
                detail = stderr.decode("utf-8", "replace").strip()
                raise RuntimeError(f"{name} CLI 退出码 {code}" + (f"：{detail}" if detail else ""))
        finally:
            cleanup = asyncio.create_task(_stop_process(proc, stderr_task))
            await asyncio.shield(cleanup)
    except TimeoutError as exc:
        raise RuntimeError(f"{name} CLI 调用超时（{timeout:g} 秒）。") from exc


async def stream_antigravity(
    binary: str, prompt: str, *, cwd: str | Path, model: str = "", effort: str = "", timeout: float = 120
) -> AsyncIterator[str]:
    args = [binary, "-p", prompt, "--output-format", "stream-json", "--sandbox", "--disable-slash-commands"]
    if model and model.lower() not in {"default", "auto"}:
        args.extend(["--model", model])

    had_delta = False
    async with aclosing(_stream_process(args, name="Antigravity", cwd=cwd, timeout=timeout)) as lines:
        async for line in lines:
            if chunk := parse_antigravity_line(line, had_delta=had_delta):
                had_delta = True
                yield chunk
    if not had_delta:
        raise RuntimeError("Antigravity CLI 未返回分析内容。")


async def stream_codex(
    binary: str, prompt: str, *, cwd: str | Path, model: str = "", effort: str = "medium",
    image_path: str | Path | None = None, timeout: float = 120
) -> AsyncIterator[str]:
    args = [
        binary, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
        "-C", str(cwd), "-s", "read-only", "-c", 'approval_policy="never"',
    ]
    if model and model.lower() not in {"default", "auto"}:
        args.extend(["-m", model])
    if effort in {"low", "medium", "high", "xhigh", "max"}:
        args.extend(["-c", f'model_reasoning_effort="{effort}"'])
    if image_path and Path(image_path).is_file():
        args.extend(["-i", str(Path(image_path).absolute())])
    args.append("-")

    had_output = False
    streamed_text: dict[str, str] = {}
    async with aclosing(_stream_process(args, name="Codex", cwd=cwd, timeout=timeout, stdin_prompt=prompt)) as lines:
        async for line in lines:
            if chunk := parse_codex_line(line, streamed_text=streamed_text):
                had_output = True
                yield chunk
    if not had_output:
        raise RuntimeError("Codex CLI 未返回分析内容。")


async def test_local_agent(
    provider: str, binary: str, *, cwd: str | Path, model: str = ""
) -> dict:
    result = {"provider": provider, "binary": binary}
    start = time.monotonic()
    try:
        if not binary or provider not in LOCAL_AGENT_PROVIDERS:
            raise RuntimeError("未检测到本机 CLI，请检查安装或指定可执行文件路径。")
        stream = stream_antigravity if provider == "antigravity" else stream_codex
        effort = "low" if provider == "codex" else ""
        async with aclosing(stream(binary, _TEST_PROMPT, cwd=cwd, model=model, effort=effort, timeout=45)) as chunks:
            reply = "".join([chunk async for chunk in chunks]).strip()
        if not reply:
            raise RuntimeError("本机 CLI 返回空响应。")
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        return {
            **result,
            "ok": False,
            "error": detail,
            "failure_kind": "not_logged_in" if is_login_error(detail) else "failed",
        }
    return {**result, "ok": True, "model": model, "reply": reply, "latency_ms": round((time.monotonic() - start) * 1000)}
