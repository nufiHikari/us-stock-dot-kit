"""One structured Antigravity (agy) decision. Only Claude Code executes the selected tool."""

from contextlib import aclosing
import json
import re
import tempfile

from tvdot.local_agents import detect_agent_binary

DEFAULT_HARNESS_MODEL = "gemini-4-neon-high"
HARNESS_MODEL_MAX_LEN = 64
HARNESS_MODEL_RE = re.compile(
    r"^[a-z][a-z0-9]*(?:\.[a-z0-9]+)*-[a-z0-9]+(?:[._-][a-z0-9]+)*$"
)

__all__ = [
    "DEFAULT_HARNESS_MODEL",
    "HARNESS_MODEL_MAX_LEN",
    "HARNESS_MODEL_RE",
    "infer_antigravity",
    "infer_gemini",
    "is_valid_harness_model",
]


def is_valid_harness_model(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= HARNESS_MODEL_MAX_LEN
        and bool(HARNESS_MODEL_RE.fullmatch(value))
    )


_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "tool": {"type": "string"},
        "arguments": {"type": "string", "description": "JSON-encoded object"},
    },
    "required": ["text", "tool", "arguments"],
}
_DENY = [
    f"{action}(*)" for action in (
        "read_file", "write_file", "command", "unsandboxed", "mcp",
        "read_url", "execute_url", "download_url",
    )
]


async def infer_antigravity(model: str, prompt: str) -> dict:
    # Import lazily: the harness also owns the gateway that calls this adapter.
    from tvdot.claude_harness import _cli_env, _stream_process

    if not is_valid_harness_model(model):
        raise ValueError("Invalid Antigravity model")
    binary = detect_agent_binary("antigravity")
    if not binary:
        raise RuntimeError("Antigravity CLI unavailable")
    args = [
        binary, "--sandbox", "--disable-slash-commands", "--model", model,
        "--settings", json.dumps({"permissions": {"deny": _DENY}}),
        "--input-format", "stream-json", "--output-format", "stream-json",
        "--json-schema", json.dumps(_SCHEMA),
    ]
    # A single user event avoids exposing chat history via argv. Closing stdin
    # ends this session; the next decision uses Claude Code's updated transcript.
    content = (
        "不要调用任何本机工具。仅返回下一步决策 JSON。需要工具时，tool 填完整工具名，"
        "arguments 填 JSON 对象字符串，text 留空。最终回答时 tool 留空，arguments 填 '{}'。\n"
        + prompt
    )
    data = json.dumps({"event": "user", "message": {"content": content}}, ensure_ascii=False)
    result = None
    with tempfile.TemporaryDirectory(prefix="tvdot-inference-") as cwd:
        async with aclosing(_stream_process(
            args, name="Antigravity", cwd=cwd, timeout=90,
            stdin_prompt=data + "\n", env=_cli_env(),
        )) as lines:
            async for line in lines:
                event = json.loads(line)
                if event.get("event") == "result":
                    result = event["result"]

    if not result or result.get("status") != "SUCCESS":
        raise RuntimeError("Antigravity inference failed")
    decision = result.get("structured_output") or json.loads(result["response"])
    if not isinstance(decision, dict) or not all(
        isinstance(decision.get(key), str) for key in _SCHEMA["required"]
    ):
        raise ValueError("Invalid Antigravity decision")
    return decision


infer_gemini = infer_antigravity
