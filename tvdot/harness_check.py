"""Verify the installed runtime against a local model double before first use."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
import secrets

from tvdot.local_agents import detect_agent_binary


@dataclass(frozen=True)
class Runtime:
    claude: str
    fingerprint: tuple


_verified: tuple[Runtime, str] | None = None
_lock = asyncio.Lock()


class IncompatibleRuntime(RuntimeError):
    """Local check failed before the user's question was sent."""


def _runtime() -> Runtime:
    from tvdot.claude_harness import detect_claude_binary

    paths = (detect_claude_binary(), detect_agent_binary("antigravity"))
    if not all(paths):
        raise RuntimeError("需要安装 Claude Code 和 Antigravity CLI。")
    fingerprint = []
    for path in paths:
        stat = Path(path).stat()
        fingerprint.append((path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return Runtime(paths[0], tuple(fingerprint))


async def _version(binary: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        binary, "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), 8)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or not stdout.strip():
        raise RuntimeError("无法读取 Claude Code 版本。")
    return stdout.decode(errors="replace").strip()[:80]


async def _probe() -> None:
    from tvdot.claude_harness import stream_claude_harness

    # The nonce is supplied only to the private MCP child, not in the prompt.
    # Receiving it in the next model request proves the full tool round trip.
    nonce = secrets.token_hex(16)
    calls = 0

    async def predict(model: str, prompt: str) -> dict:
        nonlocal calls
        calls += 1
        if calls == 1 and nonce not in prompt:
            return {"text": "", "tool": "mcp__tvdot__indicators", "arguments": '{"symbol":"TEST"}'}
        if calls == 2 and nonce in prompt:
            return {"text": "PROBE_OK", "tool": "", "arguments": "{}"}
        raise RuntimeError("未收到隔离工具结果。")

    async with asyncio.timeout(35):
        output = [
            text async for kind, text in stream_claude_harness(
                "Local tool compatibility check.", probe=(nonce, predict),
            ) if kind == "delta"
        ]
    if calls != 2 or "".join(output).strip() != "PROBE_OK":
        raise RuntimeError("工具调用兼容性测试失败。")


async def check_runtime(*, force: bool = False) -> dict:
    global _verified
    async with _lock:
        runtime = _runtime()
        version = await _version(runtime.claude)
        if force or (runtime, version) != _verified:
            _verified = None
            try:
                await _probe()
            except Exception:
                return {"version": version, "verified": False}
            if runtime != _runtime():
                return {"version": version, "verified": False}
            _verified = runtime, version
        return {"version": version, "verified": True}
