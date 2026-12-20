from __future__ import annotations

import asyncio
import http.client
import json
import socket
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from tvdot import claude_gateway


async def _unused_infer(model, prompt):
    raise AssertionError("inference should not be called")


def _body(messages=None, **extra):
    return {
        "model": "claude-test",
        "max_tokens": 256,
        "messages": messages if messages is not None else [{"role": "user", "content": "NVDA 怎么样？"}],
        **extra,
    }


def _request(port, path, body=None, token=None, method="POST", raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        payload = raw if raw is not None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        return response.status, response.getheader("Content-Type", ""), response.read()
    finally:
        conn.close()


async def _call(env, path, body=None, *, token=None, method="POST", raw=None):
    port = urlsplit(env["ANTHROPIC_BASE_URL"]).port
    return await asyncio.to_thread(_request, port, path, body, token, method, raw)


def _oversized_request(port, token):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest("POST", "/v1/messages")
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(claude_gateway._MAX_BODY + 1))
        conn.endheaders()
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _sse_events(raw):
    events = []
    for block in raw.decode("utf-8").split("\n\n"):
        if not block.strip():
            continue
        event, data = "", []
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data.append(line[6:])
        events.append((event, json.loads("\n".join(data))))
    return events


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def test_harness_gateway_and_gemini_gateway_alias(self):
        self.assertIs(claude_gateway.gemini_gateway, claude_gateway.harness_gateway)
        self.assertIn("harness_gateway", claude_gateway.__all__)
        self.assertIn("gemini_gateway", claude_gateway.__all__)

    async def test_env_is_loopback_only_with_rotating_token_and_cleans_up(self):
        tokens, ports = [], []
        async with claude_gateway.gemini_gateway("gemini-test", infer=_unused_infer) as env:
            self.assertEqual(
                set(env),
                {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_MAX_RETRIES"},
            )
            parsed = urlsplit(env["ANTHROPIC_BASE_URL"])
            self.assertEqual((parsed.scheme, parsed.hostname, parsed.path), ("http", "127.0.0.1", ""))
            self.assertGreater(parsed.port, 0)
            self.assertGreaterEqual(len(env["ANTHROPIC_AUTH_TOKEN"]), 32)
            self.assertEqual(env["CLAUDE_CODE_MAX_RETRIES"], "0")
            tokens.append(env["ANTHROPIC_AUTH_TOKEN"])
            ports.append(parsed.port)
            status, _, _ = await _call(env, "/v1/messages", _body(), token="wrong")
            self.assertEqual(status, 401)
        async with claude_gateway.gemini_gateway("gemini-test", infer=_unused_infer) as env:
            tokens.append(env["ANTHROPIC_AUTH_TOKEN"])
        self.assertNotEqual(tokens[0], tokens[1])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", ports[0]), timeout=0.5).close()

    async def test_invalid_model_and_callback_are_rejected_before_serving(self):
        for bad in ("", "   ", "x" * 201, "a\nb", None, 123):
            with self.assertRaises(ValueError):
                async with claude_gateway.gemini_gateway(bad, infer=_unused_infer):
                    pass
        with self.assertRaises(ValueError):
            async with claude_gateway.gemini_gateway("gemini-test", infer="not-callable"):
                pass

    async def test_close_cancels_inflight_inference_and_releases_port(self):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def slow(model, prompt):
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return {"text": "late", "tool": "", "arguments": "{}"}

        async with claude_gateway.gemini_gateway("gemini-slow", infer=slow) as env:
            port = urlsplit(env["ANTHROPIC_BASE_URL"]).port
            task = asyncio.create_task(
                _call(env, "/v1/messages", _body(), token=env["ANTHROPIC_AUTH_TOKEN"])
            )
            await asyncio.wait_for(started.wait(), 2)
        self.assertTrue(cancelled.is_set())
        results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
        self.assertEqual(len(results), 1)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()


class PromptAndAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_conversion_redaction_and_anthropic_response(self):
        calls = []

        async def fake(model, prompt):
            calls.append((model, prompt))
            return {"text": "NVDA 趋势偏多。", "tool": "", "arguments": "{}"}

        secret_texts = (
            "TOP-SECRET-SYSTEM",
            "/Users/private",
            "sk-live-secret",
            "secret-meta",
            "system-role-secret",
            "rm -rf /",
            "evil-tool-schema",
        )
        body = _body(
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "看看 NVDA 指标"},
                        {"type": "text", "text": "再评一下"},
                    ],
                },
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "先查指标"},
                        {
                            "type": "tool_use",
                            "id": "toolu_prior",
                            "name": "mcp__tvdot__indicators",
                            "input": {"symbol": "NVDA", "interval": "1d"},
                        },
                        {"type": "tool_use", "id": "toolu_bad", "name": "Bash", "input": {"command": "rm -rf /"}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_prior",
                            "is_error": False,
                            "content": [
                                {"type": "text", "text": "RSI 55"},
                                {"type": "image", "source": {"data": "ignored"}},
                            ],
                        }
                    ],
                },
                {"role": "system", "content": "system-role-secret"},
            ],
            system=[{"type": "text", "text": "TOP-SECRET-SYSTEM cwd=/Users/private sk-live-secret"}],
            metadata={"user_id": "secret-meta"},
            tools=[{"name": "Bash", "description": "evil-tool-schema", "input_schema": {"type": "object"}}],
            stream=False,
        )
        async with claude_gateway.gemini_gateway("gemini-pro", infer=fake) as env:
            token = env["ANTHROPIC_AUTH_TOKEN"]
            status, content_type, raw = await _call(env, "/v1/messages?beta=true", body, token=token)
            self.assertEqual(status, 200)
            self.assertTrue(content_type.startswith("application/json"))
            response = json.loads(raw)
            self.assertEqual(response["type"], "message")
            self.assertEqual(response["role"], "assistant")
            self.assertEqual(response["model"], "claude-test")
            self.assertTrue(response["id"].startswith("msg_"))
            self.assertEqual(response["content"], [{"type": "text", "text": "NVDA 趋势偏多。"}])
            self.assertEqual(response["stop_reason"], "end_turn")
            self.assertIsNone(response["stop_sequence"])
            self.assertGreater(response["usage"]["input_tokens"], 0)
            self.assertGreater(response["usage"]["output_tokens"], 0)
            for secret in secret_texts:
                self.assertNotIn(secret, raw.decode("utf-8"))

            for bad_token in (None, "", "wrong", token + "x"):
                status, _, raw = await _call(env, "/v1/messages", _body(), token=bad_token)
                self.assertEqual(status, 401)
                error = json.loads(raw)
                self.assertEqual(error["type"], "error")
                self.assertEqual(error["error"]["type"], "authentication_error")
                self.assertNotIn(token, raw.decode("utf-8"))

        self.assertEqual(len(calls), 1)
        model, prompt_text = calls[0]
        self.assertEqual(model, "gemini-pro")
        prompt = json.loads(prompt_text)
        names = [tool["name"] for tool in prompt["tools"]]
        self.assertEqual(names, ["mcp__tvdot__analyze", "mcp__tvdot__indicators", "mcp__tvdot__news"])
        schemas = {tool["name"]: tool["input_schema"] for tool in prompt["tools"]}
        self.assertEqual(schemas["mcp__tvdot__analyze"]["required"], ["symbol"])
        self.assertEqual(
            schemas["mcp__tvdot__indicators"]["properties"]["period"]["enum"],
            ["5d", "1mo", "3mo", "6mo", "1y", "2y"],
        )
        self.assertEqual(schemas["mcp__tvdot__news"]["properties"]["days"]["maximum"], 30)
        messages = prompt["messages"]
        self.assertEqual(
            messages[0],
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "看看 NVDA 指标"},
                    {"type": "text", "text": "再评一下"},
                ],
            },
        )
        assistant_blocks = messages[1]["content"]
        self.assertIn(
            {
                "type": "tool_use",
                "id": "toolu_prior",
                "name": "mcp__tvdot__indicators",
                "input": {"symbol": "NVDA", "interval": "1d"},
            },
            assistant_blocks,
        )
        self.assertEqual([block["type"] for block in assistant_blocks], ["text", "tool_use"])
        self.assertEqual(
            messages[2]["content"],
            [{"type": "tool_result", "tool_use_id": "toolu_prior", "is_error": False, "content": "RSI 55"}],
        )
        self.assertTrue(all(message["role"] in ("user", "assistant") for message in messages))
        for secret in secret_texts:
            self.assertNotIn(secret, prompt_text)

    async def test_http_errors_and_resource_limits_are_safe(self):
        async with claude_gateway.gemini_gateway("gemini-test", infer=_unused_infer) as env:
            token = env["ANTHROPIC_AUTH_TOKEN"]
            status, _, _ = await _call(env, "/v1/unknown", _body(), token=token)
            self.assertEqual(status, 404)
            status, _, _ = await _call(env, "/v1/messages", _body(), token=token, method="GET")
            self.assertEqual(status, 405)
            status, _, raw = await _call(env, "/v1/messages", raw=b"{not json", token=token)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw)["type"], "error")
            status, _, _ = await _call(env, "/v1/messages", _body(messages=[]), token=token)
            self.assertEqual(status, 400)
            many = [{"role": "user", "content": "x"}] * (claude_gateway._MAX_MESSAGES + 1)
            status, _, _ = await _call(env, "/v1/messages", _body(messages=many), token=token)
            self.assertEqual(status, 413)
            port = urlsplit(env["ANTHROPIC_BASE_URL"]).port
            status, raw = await asyncio.to_thread(_oversized_request, port, token)
            self.assertEqual(status, 413)
            error = json.loads(raw)
            self.assertEqual(error["error"]["type"], "request_too_large")


class InferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_tool_use_has_generated_ids_and_allows_text(self):
        calls = 0

        async def fake(model, prompt):
            nonlocal calls
            calls += 1
            return {
                "text": "先看指标",
                "tool": "mcp__tvdot__indicators",
                "arguments": ' { "symbol": "NVDA", "interval": "1d" } ',
            }

        ids = []
        async with claude_gateway.gemini_gateway("gemini-test", infer=fake) as env:
            for _ in range(2):
                status, _, raw = await _call(
                    env, "/v1/messages", _body(), token=env["ANTHROPIC_AUTH_TOKEN"]
                )
                self.assertEqual(status, 200)
                data = json.loads(raw)
                self.assertEqual(data["stop_reason"], "tool_use")
                self.assertEqual(data["content"][0], {"type": "text", "text": "先看指标"})
                tool = data["content"][1]
                self.assertEqual(tool["type"], "tool_use")
                self.assertEqual(tool["name"], "mcp__tvdot__indicators")
                self.assertEqual(tool["input"], {"symbol": "NVDA", "interval": "1d"})
                self.assertTrue(tool["id"].startswith("toolu_"))
                self.assertGreater(len(tool["id"]), len("toolu_"))
                ids.append(tool["id"])
        self.assertEqual(calls, 2)
        self.assertNotEqual(ids[0], ids[1])

    async def test_invalid_inference_outputs_and_failures_are_safe_without_retry(self):
        outcomes = [
            {"text": "", "tool": "Bash", "arguments": "{}"},
            {"text": "", "tool": "mcp__tvdot__analyze", "arguments": "{bad"},
            {"text": "", "tool": "mcp__tvdot__news", "arguments": "[1, 2]"},
            {"text": "", "tool": "", "arguments": "{}"},
            {"text": 123, "tool": "", "arguments": "{}"},
            None,
            RuntimeError("secret-backend-detail sk-live-secret"),
        ]
        calls = 0

        async def fake(model, prompt):
            nonlocal calls
            calls += 1
            outcome = outcomes[calls - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async with claude_gateway.gemini_gateway("gemini-test", infer=fake) as env:
            for index in range(len(outcomes)):
                status, _, raw = await _call(
                    env, "/v1/messages", _body(), token=env["ANTHROPIC_AUTH_TOKEN"]
                )
                self.assertEqual(status, 502, f"outcome {index}")
                error = json.loads(raw)
                self.assertEqual(error["type"], "error")
                self.assertEqual(error["error"]["type"], "api_error")
                self.assertTrue(error["error"]["message"])
                text = raw.decode("utf-8")
                self.assertNotIn("secret-backend-detail", text)
                self.assertNotIn("sk-live-secret", text)
                self.assertNotIn("Bash", text)
        self.assertEqual(calls, len(outcomes))

    async def test_stream_sse_text_only_and_tool_use(self):
        long_text = "第一段" * 500
        calls = 0

        async def fake(model, prompt):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"text": long_text, "tool": "", "arguments": "{}"}
            return {
                "text": "先查新闻",
                "tool": "mcp__tvdot__news",
                "arguments": json.dumps({"symbol": "NVDA", "days": 3}),
            }

        async with claude_gateway.gemini_gateway("gemini-test", infer=fake) as env:
            token = env["ANTHROPIC_AUTH_TOKEN"]
            status, content_type, raw = await _call(
                env, "/v1/messages", _body(stream=True), token=token
            )
            self.assertEqual(status, 200)
            self.assertTrue(content_type.startswith("text/event-stream"))
            events = _sse_events(raw)
            names = [name for name, _ in events]
            self.assertEqual(names[0], "message_start")
            self.assertEqual(names[-1], "message_stop")
            start = events[0][1]["message"]
            self.assertTrue(start["id"].startswith("msg_"))
            self.assertEqual(start["model"], "claude-test")
            self.assertGreater(start["usage"]["input_tokens"], 0)
            deltas = [
                payload["delta"]["text"]
                for name, payload in events
                if name == "content_block_delta" and payload["delta"]["type"] == "text_delta"
            ]
            self.assertGreater(len(deltas), 1)
            self.assertEqual("".join(deltas), long_text)
            self.assertEqual(events[-2][1]["delta"]["stop_reason"], "end_turn")

            status, _, raw = await _call(env, "/v1/messages", _body(stream=True), token=token)
            self.assertEqual(status, 200)
            events = _sse_events(raw)
            block_starts = [
                payload["content_block"]
                for name, payload in events
                if name == "content_block_start"
            ]
            self.assertEqual([block["type"] for block in block_starts], ["text", "tool_use"])
            tool_block = block_starts[1]
            self.assertEqual(tool_block["name"], "mcp__tvdot__news")
            self.assertTrue(tool_block["id"].startswith("toolu_"))
            partial = "".join(
                payload["delta"]["partial_json"]
                for name, payload in events
                if name == "content_block_delta" and payload["delta"]["type"] == "input_json_delta"
            )
            self.assertEqual(json.loads(partial), {"symbol": "NVDA", "days": 3})
            text = "".join(
                payload["delta"]["text"]
                for name, payload in events
                if name == "content_block_delta" and payload["delta"]["type"] == "text_delta"
            )
            self.assertEqual(text, "先查新闻")
            self.assertEqual(events[-2][1]["delta"]["stop_reason"], "tool_use")

    async def test_missing_body_model_falls_back_to_gateway_model(self):
        calls = []

        async def fake(model, prompt):
            calls.append(model)
            return {"text": "收到", "tool": "", "arguments": "{}"}

        async with claude_gateway.harness_gateway("claude-opus-5-5-high", infer=fake) as env:
            token = env["ANTHROPIC_AUTH_TOKEN"]
            body_no_model = {"max_tokens": 64, "messages": [{"role": "user", "content": "NVDA"}]}
            status, _, raw = await _call(env, "/v1/messages", body_no_model, token=token)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["model"], "claude-opus-5-5-high")

            body_blank_stream = {
                "model": "   ",
                "max_tokens": 64,
                "stream": True,
                "messages": [{"role": "user", "content": "NVDA"}],
            }
            status, _, raw = await _call(env, "/v1/messages", body_blank_stream, token=token)
            self.assertEqual(status, 200)
            events = _sse_events(raw)
            self.assertEqual(events[0][1]["message"]["model"], "claude-opus-5-5-high")

        self.assertEqual(calls, ["claude-opus-5-5-high", "claude-opus-5-5-high"])

    async def test_count_tokens_never_calls_inference(self):
        calls = []

        async def fake(model, prompt):
            calls.append((model, prompt))
            return {"text": "x", "tool": "", "arguments": "{}"}

        async with claude_gateway.gemini_gateway("gemini-test", infer=fake) as env:
            token = env["ANTHROPIC_AUTH_TOKEN"]
            status, _, raw = await _call(
                env,
                "/v1/messages/count_tokens?beta=true",
                _body(messages=[{"role": "user", "content": "NVDA 怎么样"}]),
                token=token,
            )
            self.assertEqual(status, 200)
            data = json.loads(raw)
            self.assertEqual(set(data), {"input_tokens"})
            self.assertIsInstance(data["input_tokens"], int)
            self.assertGreater(data["input_tokens"], 0)
            status, _, _ = await _call(env, "/v1/messages/count_tokens", _body(messages=[]), token=token)
            self.assertEqual(status, 400)
        self.assertEqual(calls, [])


class DefaultInferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_callback_prefers_infer_antigravity_and_falls_back_to_infer_gemini(self):
        calls = []
        module = types.ModuleType("tvdot.gemini_inference")

        async def fake_antigravity(model, prompt):
            calls.append(("antigravity", model, prompt))
            return {"text": "新主名回调", "tool": "", "arguments": "{}"}

        async def fake_legacy(model, prompt):
            calls.append(("legacy", model, prompt))
            return {"text": "旧别名回调", "tool": "", "arguments": "{}"}

        module.infer_antigravity = fake_antigravity
        module.infer_gemini = fake_legacy
        with patch.dict(sys.modules, {"tvdot.gemini_inference": module}):
            async with claude_gateway.harness_gateway("claude-sonnet-5-5-medium") as env:
                status, _, raw = await _call(
                    env, "/v1/messages", _body(), token=env["ANTHROPIC_AUTH_TOKEN"]
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["content"][0]["text"], "新主名回调")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "antigravity")
        self.assertEqual(calls[0][1], "claude-sonnet-5-5-medium")
        self.assertIn("NVDA 怎么样？", calls[0][2])

        # Fallback when only legacy infer_gemini is provided on the module.
        calls.clear()
        legacy_module = types.ModuleType("tvdot.gemini_inference")
        legacy_module.infer_gemini = fake_legacy
        with patch.dict(sys.modules, {"tvdot.gemini_inference": legacy_module}):
            async with claude_gateway.gemini_gateway("gemini-default") as env:
                status, _, raw = await _call(
                    env, "/v1/messages", _body(), token=env["ANTHROPIC_AUTH_TOKEN"]
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["content"][0]["text"], "旧别名回调")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "legacy")
        self.assertEqual(calls[0][1], "gemini-default")

        with patch.dict(sys.modules, {"tvdot.gemini_inference": None}):
            async with claude_gateway.harness_gateway("gemini-default") as env:
                status, _, raw = await _call(
                    env, "/v1/messages", _body(), token=env["ANTHROPIC_AUTH_TOKEN"]
                )
                self.assertEqual(status, 503)
                error = json.loads(raw)
                self.assertEqual(error["type"], "error")
                self.assertEqual(error["error"]["type"], "api_error")


if __name__ == "__main__":
    unittest.main()
