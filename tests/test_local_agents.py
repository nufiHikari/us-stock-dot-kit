import asyncio
from contextlib import aclosing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from dotenv import dotenv_values
from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import pandas as pd

from tvdot import chat_store, local_agents

# Import the app without loading the workspace's real configuration.
with patch("dotenv.load_dotenv"):
    from tvdot import web_server


class DiscoveryTests(unittest.TestCase):
    def test_path_search_and_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            binaries = {}
            for provider, name in (("antigravity", "agy"), ("codex", "codex")):
                path = Path(directory, name)
                path.touch(mode=0o700)
                binaries[provider] = {"available": True, "path": str(path)}
            with patch.dict(os.environ, {"PATH": directory}):
                self.assertEqual(local_agents.detect_all_local_agents(), binaries)
                self.assertEqual(
                    local_agents.detect_agent_binary("antigravity", "/no/such/agy"),
                    binaries["antigravity"]["path"],
                )

    def test_antigravity_embedded_effort_detection(self):
        for model in ("claude-opus-5-5-medium", "gemini-4-neon-high", "  GPT-X-XHIGH "):
            self.assertTrue(local_agents.antigravity_model_has_embedded_effort(model), model)
        for model in ("", "gemini-pro-orchestrator-neon", "gpt-6.2-sol", "default"):
            self.assertFalse(local_agents.antigravity_model_has_embedded_effort(model), model)

    def test_custom_path_precedes_path_search_and_expands_home(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "my cli")
            path.touch(mode=0o700)
            with patch.dict(os.environ, {"HOME": directory}), patch.object(local_agents.shutil, "which") as which:
                self.assertEqual(local_agents.detect_agent_binary("codex", "~/my cli"), str(path))
                which.assert_not_called()

    def test_missing_or_non_executable_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "not-executable")
            path.touch(mode=0o600)
            self.assertEqual(local_agents._executable_path(path), "")
            with (
                patch.object(local_agents, "_executable_path", return_value=""),
                patch.object(local_agents.shutil, "which", return_value=None),
            ):
                self.assertEqual(local_agents.detect_agent_binary("antigravity", str(path)), "")
        self.assertEqual(local_agents.detect_agent_binary("unknown"), "")

    def test_codex_homebrew_versions_are_numeric_and_descending(self):
        versions = [Path("1.2.9"), Path("1.10.0"), Path("1.3.0")]
        expected = str(versions[1] / "libexec" / local_agents._CODEX_ACP_BIN)
        with (
            patch.object(local_agents.shutil, "which", return_value=None),
            patch.object(Path, "glob", return_value=versions),
            patch.object(local_agents, "_executable_path", side_effect=lambda path: str(path) if "libexec" in path else ""),
        ):
            self.assertEqual(local_agents.detect_agent_binary("codex"), expected)

    def test_parse_antigravity_models_output(self):
        raw = (
            "\r\x1b[2K⠋ Fetching available models...\n"
            "\n"
            "  \x1b[36mgemini-4-neon-high\x1b[0m   Gemini 4 Neon (High)\n"
            "gemini-4-neon-high   Gemini 4 Neon (High)\n"
            "gemini-pro-orchestrator-neon   Gemini Pro Orchestrator\n"
            "claude-opus-5-5-medium\n"
            "--- invalid line\n"
        )
        parsed = local_agents.parse_antigravity_models_output(raw)
        self.assertEqual(
            [m["id"] for m in parsed],
            ["gemini-4-neon-high", "gemini-pro-orchestrator-neon", "claude-opus-5-5-medium"],
        )
        self.assertEqual(parsed[0]["label"], "Gemini 4 Neon (High)")
        self.assertEqual(parsed[2]["label"], "claude-opus-5-5-medium")
        for model in parsed:
            with self.subTest(model=model["id"]):
                self.assertIs(model["supports_effort"], False)
                self.assertEqual(model["efforts"], [])

    def test_discover_codex_models_filters_hidden_and_keeps_config_default(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "config.toml").write_text('model = "gpt-6.2-custom"\n', encoding="utf-8")
            cache = {
                "models": [
                    {
                        "slug": "gpt-6.2-sol",
                        "display_name": "GPT-6.2-Sol",
                        "description": "Fast model",
                        "visibility": "list",
                        "supported_reasoning_levels": [
                            {"effort": "low"},
                            {"effort": "medium"},
                            {"effort": "xhigh"},
                        ],
                    },
                    {
                        "slug": "gpt-hidden",
                        "display_name": "Hidden Model",
                        "visibility": "hide",
                    },
                ]
            }
            (home / "models_cache.json").write_text(json.dumps(cache), encoding="utf-8")
            models, default_model, error = local_agents.discover_codex_models(codex_home=home)
            self.assertEqual(error, "")
            self.assertEqual(default_model, "gpt-6.2-custom")
            self.assertEqual([m["id"] for m in models], ["gpt-6.2-custom", "gpt-6.2-sol"])
            self.assertEqual(models[0]["description"], "来自 ~/.codex/config.toml")
            self.assertEqual(models[1]["efforts"], ["low", "medium", "xhigh"])
            self.assertTrue(models[0]["supports_effort"])
            self.assertTrue(models[1]["supports_effort"])

    def test_codex_cli_path_priority(self):
        custom_path = "/test/custom/codex"
        path_binary = "/test/path/codex"
        env_candidate = "~/configured/codex"
        env_binary = "/test/home/configured/codex"
        local_candidate = "~/.local/bin/codex"
        local_binary = "/test/home/.local/bin/codex"
        executables = {
            custom_path: custom_path,
            env_candidate: env_binary,
            local_candidate: local_binary,
        }

        with (
            patch.dict(os.environ, {"CODEX_CLI_PATH": f"  {env_candidate}  "}, clear=True),
            patch.object(local_agents.shutil, "which", return_value=path_binary) as which,
            patch.object(Path, "glob", return_value=[]),
            patch.object(
                local_agents, "_executable_path", side_effect=lambda path: executables.get(path, "")
            ),
        ):
            self.assertEqual(local_agents.detect_agent_binary("codex", custom_path), custom_path)
            which.assert_not_called()
            self.assertEqual(local_agents.detect_agent_binary("codex"), path_binary)

            which.return_value = None
            self.assertEqual(local_agents.detect_agent_binary("codex"), env_binary)

            del executables[env_candidate]
            self.assertEqual(local_agents.detect_agent_binary("codex"), local_binary)

    def test_codex_linux_desktop_zed_and_plugin_fallback_priority(self):
        desktop = "/usr/lib/chatgpt/resources/codex"
        zed = "~/.local/share/zed/external_agents/registry/npx/codex-acp/node_modules/.bin/codex"
        plugin = "~/.codex/plugins/.plugin-appserver/codex"
        zed_binary = zed.replace("~", "/test/home", 1)
        plugin_binary = plugin.replace("~", "/test/home", 1)

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(local_agents.shutil, "which", return_value=None),
            patch.object(Path, "glob", return_value=[]),
        ):
            for found, expected in (
                ({desktop: desktop, zed: zed_binary, plugin: plugin_binary}, desktop),
                ({zed: zed_binary, plugin: plugin_binary}, zed_binary),
                ({plugin: plugin_binary}, plugin_binary),
                ({}, ""),
            ):
                with (
                    self.subTest(expected=expected),
                    patch.object(
                        local_agents, "_executable_path", side_effect=lambda path: found.get(path, "")
                    ) as executable_path,
                ):
                    self.assertEqual(local_agents.detect_agent_binary("codex"), expected)
                    for call in executable_path.call_args_list:
                        self.assertIsInstance(call.args[0], str)


class ParserTests(unittest.TestCase):
    def test_antigravity_deltas_and_result_fallback(self):
        delta = '{"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"你好","state":"ACTIVE"}}'
        result = '{"event":"result","result":{"status":"SUCCESS","response":"你好"}}'
        self.assertEqual(local_agents.parse_antigravity_line(delta), "你好")
        self.assertEqual(local_agents.parse_antigravity_line(result), "你好")
        self.assertEqual(local_agents.parse_antigravity_line(result, had_delta=True), "")

    def test_antigravity_failed_result_and_noise(self):
        with self.assertRaisesRegex(RuntimeError, "FAILURE.*login required"):
            local_agents.parse_antigravity_line(
                '{"event":"result","result":{"status":"FAILURE","error":{"message":"login required"}}}'
            )
        for line in ("warning: ignoring plugin", "null", '{"event":"init"}'):
            self.assertEqual(local_agents.parse_antigravity_line(line), "")

    def test_codex_completion_and_deltas_without_duplication(self):
        completed = '{"type":"item.completed","item":{"type":"agent_message","id":"m","text":"你好"}}'
        self.assertEqual(local_agents.parse_codex_line(completed), "你好")
        state = {}
        delta = '{"type":"item.delta","item":{"type":"agent_message","id":"m"},"delta":{"text":"你"}}'
        updated = '{"type":"item.updated","item":{"type":"agent_message","id":"m","text":"你好"}}'
        self.assertEqual(local_agents.parse_codex_line(delta, streamed_text=state), "你")
        self.assertEqual(local_agents.parse_codex_line(updated, streamed_text=state), "好")
        self.assertEqual(local_agents.parse_codex_line(completed, streamed_text=state), "")
        self.assertEqual(local_agents.parse_codex_line(delta, streamed_text=state), "你")
        self.assertEqual(local_agents.parse_codex_line(completed, streamed_text=state), "好")

    def test_codex_error_and_noise(self):
        for line in (
            '{"type":"error","message":"login needed"}',
            '{"type":"turn.failed","error":{"message":"login needed"}}',
        ):
            with self.subTest(line=line), self.assertRaisesRegex(RuntimeError, "login needed"):
                local_agents.parse_codex_line(line)
        for line in ("warning from codex", "[]", '{"type":"item.updated","item":{"type":"reasoning","text":"skip"}}'):
            self.assertEqual(local_agents.parse_codex_line(line), "")

    def test_login_error_classification(self):
        for message in (
            "login required", "Not logged in. Run codex login.", "Please log in first", "401 Unauthorized",
            "authentication failed", "invalid_api_key", "未登录", "请先登录", "登录已失效",
        ):
            with self.subTest(message=message):
                self.assertTrue(local_agents.is_login_error(message))
        for message in ("rate limit exceeded", "process exited 1", "connection reset", ""):
            with self.subTest(message=message):
                self.assertFalse(local_agents.is_login_error(message))

    def test_prompt_includes_history_question_and_restrictions(self):
        prompt = local_agents.build_agent_prompt("系统内容", [
            {"role": "user", "content": "早先的问题"},
            {"role": "assistant", "content": "早先的回答"},
            {"role": "user", "content": "当前问题"},
        ])
        for text in ("系统内容", "中文分析", "禁止修改项目文件", "不要执行无关本地命令", "助手：早先的回答"):
            self.assertIn(text, prompt)
        self.assertTrue(prompt.endswith("当前问题"))


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_lines_and_codex_image(self):
        calls = []

        async def process(args, **kwargs):
            calls.append((args, kwargs))
            if args[0] == "agy":
                yield b'{"event":"result","result":{"status":"SUCCESS","response":"OK"}}'
            else:
                yield b'{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}'

        with tempfile.TemporaryDirectory() as directory, patch.object(local_agents, "_stream_process", process):
            image = Path(directory, "chart.png")
            image.touch()
            self.assertEqual([chunk async for chunk in local_agents.stream_antigravity(
                "agy", "行情", cwd=directory, model="auto", effort="xhigh"
            )], ["OK"])
            self.assertEqual([chunk async for chunk in local_agents.stream_codex(
                "codex", "行情", cwd=directory, model="my-model", effort="xhigh", image_path=image
            )], ["OK"])
        self.assertEqual(calls[0][0], [
            "agy", "-p", "行情", "--output-format", "stream-json", "--sandbox", "--disable-slash-commands",
        ])
        self.assertEqual(calls[1][0], [
            "codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
            "-C", directory, "-s", "read-only", "-c", 'approval_policy="never"', "-m", "my-model",
            "-c", 'model_reasoning_effort="xhigh"', "-i", str(image), "-",
        ])
        self.assertEqual(calls[1][1]["stdin_prompt"], "行情")

    async def test_antigravity_omits_effort_for_all_models(self):
        calls = []

        async def process(args, **kwargs):
            calls.append(args)
            yield b'{"event":"result","result":{"status":"SUCCESS","response":"OK"}}'

        with tempfile.TemporaryDirectory() as directory, patch.object(local_agents, "_stream_process", process):
            for model in ("", "claude-opus-5-5-medium", "gemini-pro-orchestrator-neon"):
                for effort in ("", "low", "medium", "high", "xhigh", "max", "unsupported"):
                    with self.subTest(model=model, effort=effort):
                        self.assertEqual([chunk async for chunk in local_agents.stream_antigravity(
                            "agy", "行情", cwd=directory, model=model, effort=effort
                        )], ["OK"])
                        args = calls[-1]
                        self.assertNotIn("--effort", args)
                        if model:
                            self.assertEqual(args[-2:], ["--model", model])
                        else:
                            self.assertNotIn("--model", args)

    async def test_local_antigravity_connection_omits_effort(self):
        async def process(args, **kwargs):
            self.assertNotIn("--effort", args)
            yield b'{"event":"result","result":{"status":"SUCCESS","response":"OK"}}'

        with (
            patch.object(local_agents, "_stream_process", process),
            patch.object(local_agents, "stream_antigravity", wraps=local_agents.stream_antigravity) as stream,
        ):
            for model in ("", "claude-opus-5-5-medium", "gemini-pro-orchestrator-neon"):
                with self.subTest(model=model):
                    result = await local_agents.test_local_agent("antigravity", "/fake/agy", cwd="/tmp", model=model)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(stream.call_args.kwargs.get("effort", ""), "")

    async def test_subprocess_handles_large_lines_stderr_and_utf8_stdin(self):
        script = (
            "import os, sys\n"
            "sys.stderr.write('e' * 100000)\n"
            "print('i' * 130000)\n"
            "print(sys.stdin.read())\n"
            "print(os.environ['PATH'])\n"
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"PATH": "/bin"}):
            chunks = [line async for line in local_agents._stream_process(
                [sys.executable, "-c", script], name="Fake", cwd=directory, timeout=5, stdin_prompt="中文"
            )]
        self.assertEqual(len(chunks[0]), 130001)
        self.assertEqual(chunks[1].decode().strip(), "中文")
        for directory in ("/bin", *local_agents._CLI_PATH_DIRS):
            self.assertIn(os.path.expanduser(directory), chunks[2].decode().strip().split(os.pathsep))

    async def test_subprocess_reaped_on_close_and_timeout(self):
        script = "import os, time; print(os.getpid(), flush=True); time.sleep(30)"
        with tempfile.TemporaryDirectory() as directory:
            for timeout in (5, 0.5):
                with self.subTest(timeout=timeout):
                    async with aclosing(local_agents._stream_process(
                        [sys.executable, "-c", script], name="Fake", cwd=directory, timeout=timeout
                    )) as chunks:
                        pid = int(await anext(chunks))
                        if timeout < 1:
                            with self.assertRaisesRegex(RuntimeError, "调用超时"):
                                await anext(chunks)
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)

    async def test_local_connection_uses_short_prompt_and_low_effort(self):
        async def reply(binary, prompt, **options):
            self.assertEqual(binary, "/fake/codex")
            self.assertIn("ONLY the word: OK", prompt)
            self.assertEqual(options, {"cwd": "/tmp", "model": "", "effort": "low", "timeout": 45})
            yield "OK"

        with patch.object(local_agents, "stream_codex", reply):
            result = await local_agents.test_local_agent("codex", "/fake/codex", cwd="/tmp")
        self.assertTrue(result["ok"])
        self.assertEqual(result["reply"], "OK")
        self.assertIn("latency_ms", result)
        self.assertFalse((await local_agents.test_local_agent("codex", "", cwd="/tmp"))["ok"])

    async def test_local_connection_login_failure_is_classified(self):
        for error, kind in (("login required", "not_logged_in"), ("rate limit exceeded", "failed")):
            with self.subTest(error=error):
                async def failing_stream(binary, prompt, *, failure=error, **options):
                    raise RuntimeError(failure)
                    yield ""

                with patch.object(local_agents, "stream_codex", failing_stream):
                    result = await local_agents.test_local_agent("codex", "/fake/codex", cwd="/tmp")
                self.assertFalse(result["ok"])
                self.assertEqual(result["failure_kind"], kind)
                self.assertIn(error, result["error"])

    async def test_claude_harness_disconnect_closes_native_stream_without_fallback(self):
        closed = False
        started = False

        async def stream(prompt, **kwargs):
            nonlocal closed, started
            started = True
            try:
                yield ("step", "native step")
                yield ("delta", "first")
                await asyncio.sleep(30)
            finally:
                closed = True

        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: True
        fake.stream_claude_harness = stream

        async def send(message):
            if message["type"] == "http.response.body" and b"first" in message.get("body", b""):
                raise OSError("client disconnected")

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {}, clear=True),
            patch.dict(sys.modules, {"tvdot.claude_harness": fake}),
            patch.object(web_server, "CHAT_SESSIONS_PATH", Path(directory) / "sessions.json"),
            patch.object(web_server, "analyze_symbol") as analyze,
        ):
            response = await web_server.api_agent_chat(web_server.AgentChatRequest(
                message="分析", symbol="NVDA", trading_date="2026-12-07", provider="claude-code",
            ))
            with self.assertRaisesRegex(OSError, "client disconnected"):
                await response.stream_response(send)
        self.assertTrue(started)
        self.assertTrue(closed)
        analyze.assert_not_called()

    async def test_client_disconnect_closes_stream_and_reaps_subprocess(self):
        script = "import os, time; print(os.getpid(), flush=True); time.sleep(30)"
        with tempfile.TemporaryDirectory() as directory:
            pids = []

            async def body():
                async with aclosing(local_agents._stream_process(
                    [sys.executable, "-c", script], name="Fake", cwd=directory, timeout=5
                )) as chunks:
                    async for line in chunks:
                        pids.append(int(line))
                        yield line

            async def send(message):
                if message["type"] == "http.response.body":
                    raise OSError("client disconnected")

            response = web_server._AgentStreamingResponse(body())
            with self.assertRaisesRegex(OSError, "client disconnected"):
                await response.stream_response(send)
            self.assertEqual(len(pids), 1)
            with self.assertRaises(ProcessLookupError):
                os.kill(pids[0], 0)

    async def test_list_local_agent_models_cache_and_refresh(self):
        local_agents._MODEL_CACHE.clear()
        self.addCleanup(local_agents._MODEL_CACHE.clear)
        sample = [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "description": "", "efforts": ["high"]}]
        discover = AsyncMock(return_value=(sample, ""))
        with (
            patch.object(local_agents, "detect_agent_binary", return_value="/fake/agy"),
            patch.object(local_agents, "discover_antigravity_models", discover),
        ):
            first = await local_agents.list_local_agent_models("antigravity")
            second = await local_agents.list_local_agent_models("antigravity")
            third = await local_agents.list_local_agent_models("antigravity", refresh=True)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertFalse(third["cached"])
        self.assertEqual(first["models"], sample)
        self.assertEqual(discover.await_count, 2)

    async def test_discover_antigravity_models_timeout_terminates_subprocess(self):
        class FakeProcess:
            def __init__(self):
                self.returncode = None
                self.terminated = False
                self.waited = False

            async def communicate(self):
                await asyncio.Future()

            def terminate(self):
                self.terminated = True
                self.returncode = -15

            async def wait(self):
                self.waited = True
                return self.returncode

        self.assertEqual(local_agents.discover_antigravity_models.__kwdefaults__["timeout"], 30.0)
        proc = FakeProcess()
        with patch.object(
            local_agents.asyncio,
            "create_subprocess_exec",
            AsyncMock(return_value=proc),
        ) as create_proc:
            models, error = await local_agents.discover_antigravity_models("/fake/agy", timeout=0.05)

        self.assertEqual(models, [])
        self.assertIn("超时", error)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.waited)
        create_proc.assert_awaited_once()


class ChatStoreTests(unittest.TestCase):
    def test_us_trading_date_weekday_and_weekend_fallback(self):
        weekday = chat_store.get_current_us_trading_date(
            datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(weekday["trading_date"], "2026-12-09")
        self.assertEqual(weekday["et_time"], "2026-12-09 10:00 ET")
        self.assertEqual(weekday["weekday_zh"], "周三")
        self.assertFalse(weekday["is_weekend_fallback"])

        saturday = chat_store.get_current_us_trading_date(
            datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(saturday["trading_date"], "2026-12-11")
        self.assertEqual(saturday["et_time"], "2026-12-12 10:00 ET")
        self.assertEqual(saturday["weekday_zh"], "周五")
        self.assertTrue(saturday["is_weekend_fallback"])

        sunday = chat_store.get_current_us_trading_date(
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(sunday["trading_date"], "2026-12-11")
        self.assertTrue(sunday["is_weekend_fallback"])

        # Beijing early morning next day is still the prior US afternoon.
        beijing = chat_store.get_current_us_trading_date(
            datetime(2026, 12, 8, 1, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        )
        self.assertEqual(beijing["trading_date"], "2026-12-07")
        self.assertEqual(beijing["et_time"], "2026-12-07 12:00 ET")
        self.assertFalse(beijing["is_weekend_fallback"])

    def test_normalize_trading_date_validation(self):
        self.assertEqual(chat_store.normalize_trading_date("2026-12-07"), "2026-12-07")
        self.assertEqual(
            chat_store.normalize_trading_date(""),
            chat_store.get_current_us_trading_date()["trading_date"],
        )
        for bad in ("2026-13-01", "2026-12-32", "2026/12/07", "not-a-date", "2026-1-1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                chat_store.normalize_trading_date(bad)

    def test_multi_date_persistence_listing_and_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            store_path = Path(directory, "copilot_sessions.json")
            chat_store.append_turn(
                store_path,
                "2026-12-07",
                user_content="AAPL 问题",
                assistant_content="AAPL 回答",
                steps=["拉取行情"],
                symbol="nvda",
                interval="1D",
            )
            chat_store.append_turn(
                store_path,
                "2026-12-04",
                user_content="TSLA 问题",
                assistant_content="TSLA 回答",
                symbol="TSLA",
            )

            day1 = chat_store.get_session(store_path, "2026-12-07")
            day2 = chat_store.get_session(store_path, "2026-12-04")
            self.assertEqual([m["role"] for m in day1["messages"]], ["user", "assistant"])
            self.assertEqual(day1["messages"][0]["content"], "AAPL 问题")
            self.assertEqual(day1["messages"][1]["content"], "AAPL 回答")
            self.assertEqual(day1["messages"][1]["steps"], ["拉取行情"])
            self.assertEqual(day1["symbols"], ["NVDA"])
            self.assertEqual(day1["messages"][0]["interval"], "1d")
            self.assertEqual(len(day2["messages"]), 2)
            self.assertEqual(day2["symbols"], ["TSLA"])
            self.assertEqual(chat_store.get_session(store_path, "2026-12-01")["messages"], [])

            listing = chat_store.list_sessions(store_path)
            dates = [s["trading_date"] for s in listing["sessions"]]
            self.assertEqual(dates[0], listing["current_trading_date"])
            self.assertIn("2026-12-07", dates)
            self.assertIn("2026-12-04", dates)
            summary = next(s for s in listing["sessions"] if s["trading_date"] == "2026-12-07")
            self.assertEqual(summary["message_count"], 2)
            self.assertEqual(summary["symbols"], ["NVDA"])
            self.assertEqual(summary["preview"], "AAPL 回答")
            self.assertEqual(summary["is_current"], "2026-12-07" == listing["current_trading_date"])

            self.assertTrue(chat_store.clear_session(store_path, "2026-12-07"))
            self.assertFalse(chat_store.clear_session(store_path, "2026-12-07"))
            self.assertEqual(chat_store.get_session(store_path, "2026-12-07")["messages"], [])


class WebTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Sandbox blocks writing any file literally named .env; ENV_PATH is patched below.
        self.env_path = directory / "test-config.txt"
        self.data_config = (
            b"# Market config\r\nDATA_SOURCE=alpaca\r\n"
            b"ALPACA_API_KEY=example\r\nALPACA_API_SECRET=example-secret # keep\r\nALPACA_DATA_FEED=iex\r\n"
        )
        self.env_path.write_bytes(self.data_config)
        self.binary = directory / "local cli # one"
        self.binary.touch(mode=0o700)
        self.chat_sessions_path = directory / "copilot_sessions.json"
        self.enterContext(patch.object(web_server, "ENV_PATH", self.env_path))
        self.enterContext(patch.object(web_server, "CHAT_SESSIONS_PATH", self.chat_sessions_path))
        self.enterContext(patch.dict(os.environ, clear=True))
        self.enterContext(patch.object(local_agents.shutil, "which", side_effect=self._which))
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def _which(self, name):
        return str(self.binary) if name in {"agy", "codex"} else None

    def test_web_ui_cache_headers_and_asset_versions(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn("no-store", index.headers["cache-control"])
        for filename in ("app.js", "styles.css"):
            with self.subTest(filename=filename):
                version = (web_server.WEB_UI_DIR / filename).stat().st_mtime_ns
                url = f"/static/{filename}?v={version}"
                self.assertIn(f'"{url}"', index.text)
                asset = self.client.get(url)
                self.assertEqual(asset.status_code, 200)
                self.assertEqual(asset.headers["cache-control"], "no-cache")
        self.assertNotIn("cache-control", self.client.get("/api/health").headers)

    def test_restart_requires_local_current_page(self):
        server = types.SimpleNamespace(config=types.SimpleNamespace(port=7860), should_exit=False)
        state = types.SimpleNamespace(local_server=server)
        scope = {
            "type": "http", "app": types.SimpleNamespace(state=state),
            "client": ("127.0.0.1", 1234),
            "headers": [(b"host", b"localhost:7860"), (b"origin", b"http://localhost:7860")],
        }
        request = web_server.Request(scope)
        instance = web_server.health(request)["instance"]
        self.assertTrue(web_server.health(request)["can_restart"])
        with self.assertRaises(HTTPException):
            asyncio.run(web_server.restart_web(request))
        scope["headers"].append((b"x-restart-instance", instance.encode()))
        for overrides in (
            {"client": ("192.0.2.1", 1234)},
            {"headers": [scope["headers"][0], (b"origin", b"https://example.org"), scope["headers"][2]]},
        ):
            with self.assertRaises(HTTPException):
                asyncio.run(web_server.restart_web(web_server.Request(scope | overrides)))
        self.assertFalse(server.should_exit)
        asyncio.run(web_server.restart_web(web_server.Request(scope)))
        self.assertTrue(server.should_exit)
        self.assertTrue(state.restart_requested)

    def test_get_post_switch_local_providers_and_clear(self):
        initial = self.client.get("/api/llm/config").json()
        self.assertFalse(initial["ready"])
        self.assertEqual(initial["display_label"], "deterministic (离线)")
        self.assertEqual(initial["effort"], "medium")
        self.assertFalse(initial["attach_chart"])
        for provider, model, label in (
            ("antigravity", "", "Antigravity (CLI)"),
            ("codex", "", "Codex (CLI · high)"),
            ("codex", "my-model", "Codex · my-model (high)"),
        ):
            with self.subTest(provider=provider, model=model):
                response = self.client.post("/api/llm/config", json={
                    "provider": provider, "cli_path": str(self.binary), "model": model,
                    "effort": "high", "attach_chart": provider == "codex",
                })
                self.assertEqual(response.status_code, 200)
                cfg = response.json()
                self.assertEqual(cfg, self.client.get("/api/llm/config").json())
                self.assertTrue(cfg["ready"])
                self.assertTrue(cfg["cli_available"])
                self.assertTrue(cfg["is_local_agent"])
                self.assertFalse(cfg["api_key_configured"])
                self.assertNotIn("api_key", cfg)
                self.assertEqual(cfg["display_label"], label)
                self.assertEqual(cfg["model"], model)
                self.assertEqual(cfg["cli_path"], str(self.binary))
                self.assertEqual(cfg["resolved_cli_path"], str(self.binary))
                self.assertEqual(cfg["detected_agents"][provider], {"available": True, "path": str(self.binary)})
                expected_effort = "high" if provider == "codex" else ""
                self.assertEqual(cfg["effort"], expected_effort)
                self.assertEqual(dotenv_values(self.env_path)["LLM_EFFORT"], expected_effort)
                self.assertEqual(os.environ["LLM_EFFORT"], expected_effort)
                self.assertEqual(cfg["attach_chart"], provider == "codex")
                self.assertEqual(dotenv_values(self.env_path)["LLM_CLI_PATH"], str(self.binary))
                self.assertEqual(os.environ["LLM_ATTACH_CHART"], str(provider == "codex").lower())
        os.environ["LLM_API_KEY"] = "previous-key"
        cfg = self.client.post("/api/llm/config", json={"provider": "codex", "clear_api_key": True}).json()
        self.assertEqual(cfg["provider"], "openai")
        self.assertFalse(cfg["ready"])
        self.assertFalse(cfg["api_key_configured"])
        self.assertEqual(dotenv_values(self.env_path)["LLM_API_KEY"], "")
        self.assertTrue(self.env_path.read_bytes().startswith(self.data_config))

    def test_codex_badge_without_effort(self):
        cfg = {"provider": "codex", "cli_available": True}
        self.assertEqual(web_server._format_model_badge({**cfg, "model": ""}), "Codex (CLI)")
        self.assertEqual(
            web_server._format_model_badge({**cfg, "model": "my-model", "effort": ""}),
            "Codex · my-model",
        )

    def test_readiness_requires_binary_even_with_saved_key(self):
        with (
            patch.object(web_server, "detect_agent_binary", return_value=""),
            patch.dict(os.environ, {"LLM_PROVIDER": "codex", "LLM_API_KEY": "previous-key"}),
        ):
            cfg = self.client.get("/api/llm/config").json()
        self.assertTrue(cfg["api_key_configured"])
        self.assertFalse(cfg["ready"])
        self.assertFalse(cfg["cli_available"])

    def test_multiline_llm_config_cannot_overwrite_data_settings(self):
        response = self.client.post("/api/llm/config", json={"model": "custom\nDATA_SOURCE=yfinance"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.env_path.read_bytes(), self.data_config)

    def test_unsaved_local_form_connection_test(self):
        result = {"ok": True, "provider": "codex", "binary": str(self.binary),
                  "model": "unsaved", "reply": "OK", "latency_ms": 123}
        with patch.object(web_server, "test_local_agent", AsyncMock(return_value=result)) as cli_test:
            response = self.client.post("/api/llm/test", json={"provider": "codex", "model": "unsaved"})
        self.assertEqual(response.json(), {**result, "error": ""})
        cli_test.assert_awaited_once_with("codex", str(self.binary), cwd=web_server.PROJECT_ROOT, model="unsaved")
        self.assertEqual(self.env_path.read_bytes(), self.data_config)
        self.assertNotIn("LLM_PROVIDER", os.environ)

    def test_http_connection_uses_unsaved_model_and_requires_key(self):
        self.assertFalse(self.client.post("/api/llm/test", json={"provider": "gemini"}).json()["ok"])
        real_client = httpx.AsyncClient
        requests = []

        def respond(request):
            requests.append(request)
            if request.url.path == "/v1/messages":
                return httpx.Response(200, json={"content": [{"type": "text", "text": "OK"}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

        def client(*args, **kwargs):
            return real_client(*args, **kwargs, transport=httpx.MockTransport(respond))

        with patch.object(web_server.httpx, "AsyncClient", side_effect=client):
            for provider in ("openai", "anthropic"):
                with self.subTest(provider=provider):
                    response = self.client.post("/api/llm/test", json={
                        "provider": provider, "model": "unsaved", "api_key": "test-key",
                    })
                    self.assertTrue(response.json()["ok"])
                    self.assertEqual(response.json()["reply"], "OK")
        for request in requests:
            body = json.loads(request.content)
            self.assertEqual(body["model"], "unsaved")
            self.assertEqual(body["max_tokens"], 16)
            self.assertFalse(body["stream"])
        self.assertEqual(requests[0].headers["authorization"], "Bearer test-key")
        self.assertEqual(requests[1].headers["x-api-key"], "test-key")
        self.assertEqual(self.env_path.read_bytes(), self.data_config)

    def test_chat_provider_override_resolution_whitelist_and_isolation(self):
        with patch.dict(os.environ, {
            "LLM_PROVIDER": "openai",
            "LLM_API_KEY": "global-secret",
            "LLM_BASE_URL": "https://global.example/v1",
            "LLM_MODEL": "global-model",
            "LLM_CLI_PATH": "/global/openai",
            "LLM_EFFORT": "high",
            "LLM_ATTACH_CHART": "true",
        }):
            same, same_active, _ = web_server._chat_llm_settings("openai")
            cross, cross_active, _ = web_server._chat_llm_settings("gemini")
            local, local_active, _ = web_server._chat_llm_settings("codex")
            with patch.object(web_server, "_load_claude_harness") as harness_import:
                harness, harness_active, _ = web_server._chat_llm_settings("claude-code")
                harness_import.assert_not_called()
        self.assertFalse(same_active)
        self.assertEqual(same["api_key"], "global-secret")
        self.assertEqual(same["base_url"], "https://global.example/v1")
        self.assertEqual(same["model"], "global-model")
        self.assertEqual(same["cli_path"], "/global/openai")
        self.assertEqual(same["effort"], "high")
        self.assertTrue(same["attach_chart"])

        self.assertTrue(cross_active)
        self.assertEqual(cross["provider"], "gemini")
        self.assertEqual(cross["api_key"], "")
        self.assertNotEqual(cross["base_url"], "https://global.example/v1")
        self.assertEqual(cross["model"], "gemini-2.5-flash")
        self.assertEqual(cross["cli_path"], "")
        self.assertFalse(cross["attach_chart"])

        self.assertTrue(local_active)
        self.assertEqual(local["provider"], "codex")
        self.assertEqual(local["api_key"], "")
        self.assertEqual(local["base_url"], "")
        self.assertEqual(local["model"], "")
        self.assertEqual(local["cli_path"], "")
        self.assertEqual(local["resolved_cli_path"], str(self.binary))
        self.assertNotEqual(local["effort"], "high")
        self.assertFalse(local["attach_chart"])

        self.assertTrue(harness_active)
        self.assertEqual(harness, {
            "provider": "claude-code",
            "api_key": "",
            "base_url": "",
            "model": "",
            "cli_path": "",
            "resolved_cli_path": "",
            "cli_available": False,
            "effort": "",
            "attach_chart": False,
            "is_local_agent": False,
        })
        with self.assertRaises(HTTPException) as raised:
            web_server._chat_llm_settings("unknown")
        self.assertEqual(raised.exception.status_code, 400)

    def test_chat_provider_override_same_provider_reuses_global_config(self):
        calls = []

        async def stream(binary, prompt, **options):
            calls.append((binary, prompt, options))
            yield "复用"

        chart_path = str(self.binary.parent / "chart.png")
        before = self.env_path.read_bytes()
        with (
            patch.dict(os.environ, {
                "LLM_PROVIDER": "codex",
                "LLM_MODEL": "saved-model",
                "LLM_EFFORT": "high",
                "LLM_ATTACH_CHART": "1",
                "LLM_CLI_PATH": str(self.binary),
            }),
            patch.object(web_server, "analyze_symbol", side_effect=[{}, {"chart_path": chart_path}]),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "_agent_price_context", return_value={}),
            patch.object(web_server, "stream_codex", stream),
        ):
            response = self.client.post("/api/agent/chat", json={
                "message": "当前怎么看？", "symbol": "NVDA", "period": "30d", "interval": "15m",
                "provider": "codex",
            })
            cfg = self.client.get("/api/llm/config").json()
        self.assertEqual(response.status_code, 200)
        self.assertIn("复用", response.text)
        binary, _, options = calls[0]
        self.assertEqual(binary, str(self.binary))
        self.assertEqual(options["model"], "saved-model")
        self.assertEqual(options["effort"], "high")
        self.assertEqual(options["image_path"], chart_path)
        self.assertEqual(cfg["provider"], "codex")
        self.assertEqual(cfg["model"], "saved-model")
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_chat_provider_override_cross_provider_drops_global_config(self):
        calls = []

        async def stream(binary, prompt, **options):
            calls.append((binary, prompt, options))
            yield "切换"

        custom_path = self.binary.parent / "custom-codex"
        before = self.env_path.read_bytes()
        with (
            patch.dict(os.environ, {
                "LLM_PROVIDER": "codex",
                "LLM_API_KEY": "global-secret",
                "LLM_BASE_URL": "https://global.example/v1",
                "LLM_MODEL": "codex-saved",
                "LLM_CLI_PATH": str(custom_path),
                "LLM_EFFORT": "high",
                "LLM_ATTACH_CHART": "1",
            }),
            patch.object(web_server, "analyze_symbol", return_value={}) as analyze,
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "_agent_price_context", return_value={"price_action": {"close": 123}}),
            patch.object(web_server, "stream_antigravity", stream),
        ):
            response = self.client.post("/api/agent/chat", json={
                "message": "继续分析", "symbol": "NVDA", "period": "30d", "interval": "15m",
                "provider": "antigravity",
                "history": [{"role": "assistant", "content": "前次分析"}],
            })
            cfg = self.client.get("/api/llm/config").json()
        self.assertEqual(response.status_code, 200)
        self.assertIn("切换", response.text)
        binary, prompt, options = calls[0]
        self.assertEqual(binary, str(self.binary))
        self.assertEqual(options, {"cwd": web_server.PROJECT_ROOT, "model": "", "effort": ""})
        self.assertEqual(analyze.call_count, 1)
        for expected in ("前次分析", "继续分析", "当前看板标的: NVDA (30d, 15m)", '"price_action"'):
            self.assertIn(expected, prompt)
        self.assertNotIn("global-secret", prompt)
        self.assertEqual(cfg["provider"], "codex")
        self.assertEqual(cfg["model"], "codex-saved")
        self.assertEqual(cfg["cli_path"], str(custom_path))
        self.assertEqual(cfg["effort"], "high")
        self.assertTrue(cfg["attach_chart"])
        self.assertTrue(cfg["api_key_configured"])
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_chat_provider_override_rejects_non_whitelisted_provider(self):
        async def unreachable(*args, **kwargs):
            raise AssertionError("stream must not be called")
            yield ""

        with (
            patch.object(web_server, "stream_codex", unreachable),
            patch.object(web_server, "stream_antigravity", unreachable),
        ):
            for provider in ("unknown", "codex --yolo", "deepseek", "../openai"):
                with self.subTest(provider=provider):
                    response = self.client.post("/api/agent/chat", json={
                        "message": "分析", "provider": provider,
                    })
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("仅支持", response.json()["detail"])
        self.assertEqual(self.env_path.read_bytes(), self.data_config)

    def test_chat_provider_override_http_does_not_borrow_global_key(self):
        before = self.env_path.read_bytes()
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "openai", "LLM_API_KEY": "global-secret"}),
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(httpx, "AsyncClient") as client,
        ):
            response = self.client.post("/api/agent/chat", json={
                "message": "分析", "symbol": "NVDA", "provider": "gemini",
            })
            cfg = self.client.get("/api/llm/config").json()
        self.assertEqual(response.status_code, 200)
        self.assertIn('"code": "not_configured"', response.text)
        self.assertIn("gemini · gemini-2.5-flash", response.text)
        self.assertIn("不会复用其他 provider 的密钥", response.text)
        self.assertIn("本次模型选择仅对当前请求生效", response.text)
        self.assertIn("规则报告", response.text)
        client.assert_not_called()
        self.assertEqual(cfg["provider"], "openai")
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_chat_provider_override_auth_failure_keeps_market_context(self):
        calls = []

        async def stream(binary, prompt, **options):
            calls.append((binary, prompt, options))
            raise RuntimeError("login required")
            yield ""

        before = self.env_path.read_bytes()
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "antigravity"}),
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "_agent_price_context", return_value={"scenario": {"target": 120}}),
            patch.object(web_server, "stream_codex", stream),
        ):
            response = self.client.post("/api/agent/chat", json={
                "message": "继续分析", "symbol": "NVDA", "period": "30d", "interval": "15m",
                "provider": "codex",
                "history": [{"role": "assistant", "content": "前次分析"}],
            })
            cfg = self.client.get("/api/llm/config").json()
        self.assertEqual(response.status_code, 200)
        self.assertIn("event: provider_error", response.text)
        self.assertIn('"code": "not_logged_in"', response.text)
        self.assertIn("未登录或登录已失效", response.text)
        self.assertIn("已自动降级", response.text)
        self.assertIn("login required", response.text)
        self.assertIn("规则报告", response.text)
        for expected in ("前次分析", "继续分析", "30d, 15m", '"scenario"'):
            self.assertIn(expected, calls[0][1])
        self.assertEqual(cfg["provider"], "antigravity")
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_chat_claude_harness_native_mode_skips_precompute_and_persists(self):
        prompts = []
        models = []

        async def stream(prompt, **kwargs):
            prompts.append(prompt)
            models.append(kwargs.get("model"))
            yield ("step", "读取 NVDA 指标")
            yield ("delta", "原生")
            yield ("delta", "结论")

        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: True
        fake.stream_claude_harness = stream
        before = self.env_path.read_bytes()
        with (
            patch.dict(sys.modules, {"tvdot.claude_harness": fake}),
            patch.object(web_server, "_extract_tickers") as extract,
            patch.object(web_server, "analyze_symbol") as analyze,
            patch.object(web_server, "format_analysis_markdown") as rule_md,
            patch.object(web_server, "_agent_price_context") as price_context,
            patch.object(web_server, "_detect_screen_intent") as screen_intent,
            patch.object(web_server, "_detect_backtest_intent") as backtest_intent,
            patch.object(web_server, "_detect_alert_intent") as alert_intent,
            patch.object(web_server, "_detect_news_intent") as news_intent,
            patch.object(web_server, "_detect_opend_intent") as opend_intent,
        ):
            response = self.client.post("/api/agent/chat", json={
                "message": "继续分析", "symbol": "NVDA", "period": "30d", "interval": "15m",
                "trading_date": "2026-12-07", "provider": "claude-code",
                "history": [{"role": "assistant", "content": "前次分析"}],
            })
            session = self.client.get("/api/agent/sessions/2026-12-07").json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(models, ["gemini-4-neon-high"])
        self.assertIn("Claude Code 原生自主工具模式", response.text)
        self.assertIn("本机 Antigravity (agy)", response.text)
        self.assertIn("gemini-4-neon-high", response.text)
        self.assertIn('event: step\ndata: {"text": "读取 NVDA 指标"}', response.text)
        self.assertIn('event: delta\ndata: {"text": "原生"}', response.text)
        self.assertIn('event: delta\ndata: {"text": "结论"}', response.text)
        self.assertIn('event: done\ndata: {"trading_date": "2026-12-07"}', response.text)
        for mock in (
            extract, analyze, rule_md, price_context, screen_intent, backtest_intent,
            alert_intent, news_intent, opend_intent,
        ):
            mock.assert_not_called()
        prompt = prompts[0]
        for expected in (
            "当前看板标的: NVDA (30d, 15m)", "美股交易日: 2026-12-07",
            "前次分析", "当前问题: 继续分析", "不要使用内置工具", "仅进行基于量化指标与新闻的分析研究",
            "本机 Antigravity (agy) 模型", "gemini-4-neon-high", "Claude Code 仅作为工具循环 harness",
            "不直连 Anthropic API 或 Claude OAuth", "运行 agy 登录",
        ):
            self.assertIn(expected, prompt)
        for forbidden in ("price_action", "规则报告", "自选股扫描", "K 线图", "global-secret"):
            self.assertNotIn(forbidden, prompt)
        self.assertEqual([m["role"] for m in session["messages"]], ["user", "assistant"])
        self.assertEqual([m["content"] for m in session["messages"]], ["继续分析", "原生结论"])
        assistant_steps = session["messages"][1]["steps"]
        self.assertTrue(any("原生自主工具模式" in step for step in assistant_steps))
        self.assertIn("读取 NVDA 指标", assistant_steps)
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_chat_claude_harness_uses_only_same_day_history(self):
        prompts = []

        async def stream(prompt, **kwargs):
            prompts.append(prompt)
            yield ("delta", "回答")

        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: True
        fake.stream_claude_harness = stream
        with patch.dict(sys.modules, {"tvdot.claude_harness": fake}):
            first = self.client.post("/api/agent/chat", json={
                "message": "第一问", "symbol": "NVDA", "trading_date": "2026-12-07",
                "provider": "claude-code", "period": "30d", "interval": "15m",
            })
            other = self.client.post("/api/agent/chat", json={
                "message": "另一天的问题", "symbol": "NVDA", "trading_date": "2026-12-04",
                "provider": "claude-code", "period": "30d", "interval": "15m",
            })
            second = self.client.post("/api/agent/chat", json={
                "message": "第二问", "symbol": "NVDA", "trading_date": "2026-12-07",
                "provider": "claude-code", "period": "30d", "interval": "15m",
            })
        for response in (first, other, second):
            self.assertEqual(response.status_code, 200)
        self.assertNotIn("另一天的问题", prompts[0])
        self.assertNotIn("第一问", prompts[1])
        self.assertIn("第一问", prompts[2])
        self.assertIn("助手：回答", prompts[2])
        self.assertIn("当前问题: 第二问", prompts[2])
        self.assertNotIn("另一天的问题", prompts[2])

    def test_chat_claude_harness_unavailable_reports_safe_error_without_fallback(self):
        async def stream(prompt, **kwargs):
            raise AssertionError("unavailable harness must not run")
            yield ""

        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: False
        fake.stream_claude_harness = stream
        before = self.env_path.read_bytes()
        with (
            patch.object(web_server, "analyze_symbol") as analyze,
            patch.object(web_server, "format_analysis_markdown") as rule_md,
            patch.object(web_server, "_agent_price_context") as price_context,
        ):
            with patch.dict(sys.modules, {"tvdot.claude_harness": fake}):
                unavailable = self.client.post("/api/agent/chat", json={
                    "message": "分析", "symbol": "NVDA", "trading_date": "2026-12-07",
                    "provider": "claude-code",
                })
            with patch.object(web_server, "_load_claude_harness", side_effect=ImportError("SECRET-IMPORT")):
                missing = self.client.post("/api/agent/chat", json={
                    "message": "分析", "symbol": "NVDA", "trading_date": "2026-12-08",
                    "provider": "claude-code",
                })
        for response in (unavailable, missing):
            self.assertEqual(response.status_code, 200)
            self.assertIn('"code": "unavailable"', response.text)
            self.assertIn("mcp>=1.6,<2", response.text)
            self.assertIn("agy", response.text)
            self.assertIn("本机 agy 模型", response.text)
            self.assertIn("不会回退到原规则或预计算流程", response.text)
            self.assertIn("event: done", response.text)
            self.assertNotIn("规则报告", response.text)
            self.assertNotIn("已自动降级", response.text)
            self.assertNotIn("SECRET-IMPORT", response.text)
        analyze.assert_not_called()
        rule_md.assert_not_called()
        price_context.assert_not_called()
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_chat_claude_harness_error_does_not_leak_or_fallback(self):
        async def stream(prompt, **kwargs):
            yield ("step", "查看指标")
            yield ("delta", "部分")
            raise RuntimeError("SECRET-TOKEN-123")

        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: True
        fake.stream_claude_harness = stream
        with (
            patch.dict(sys.modules, {"tvdot.claude_harness": fake}),
            patch.object(web_server, "analyze_symbol") as analyze,
            patch.object(web_server, "format_analysis_markdown") as rule_md,
            patch.object(web_server, "_agent_price_context") as price_context,
        ):
            response = self.client.post("/api/agent/chat", json={
                "message": "分析", "symbol": "NVDA", "trading_date": "2026-12-07",
                "provider": "claude-code",
            })
            session = self.client.get("/api/agent/sessions/2026-12-07").json()
        self.assertEqual(response.status_code, 200)
        self.assertIn('"code": "failed"', response.text)
        self.assertIn("调用失败", response.text)
        self.assertIn("agy", response.text)
        self.assertIn("Antigravity (agy) 模型", response.text)
        self.assertIn("不直连 Anthropic API/OAuth", response.text)
        self.assertIn("不会回退到原规则或预计算流程", response.text)
        self.assertIn("部分", response.text)
        self.assertIn("event: done", response.text)
        self.assertNotIn("SECRET-TOKEN-123", response.text)
        self.assertNotIn("规则报告", response.text)
        self.assertNotIn("已自动降级", response.text)
        analyze.assert_not_called()
        rule_md.assert_not_called()
        price_context.assert_not_called()
        assistant = session["messages"][1]["content"]
        self.assertIn("部分", assistant)
        self.assertIn("调用失败", assistant)
        self.assertNotIn("SECRET-TOKEN-123", assistant)

    def test_chat_claude_harness_model_selection_and_validation(self):
        prompts = []
        models = []

        async def stream(prompt, **kwargs):
            prompts.append(prompt)
            models.append(kwargs.get("model"))
            yield ("delta", "模型回答")

        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: True
        fake.stream_claude_harness = stream
        before = self.env_path.read_bytes()
        with patch.dict(sys.modules, {"tvdot.claude_harness": fake}):
            custom_gemini = self.client.post("/api/agent/chat", json={
                "message": "分析", "symbol": "NVDA", "trading_date": "2026-12-07",
                "provider": "claude-code", "harness_model": "gemini-pro-orchestrator-neon",
            })
            custom_claude = self.client.post("/api/agent/chat", json={
                "message": "分析", "symbol": "NVDA", "trading_date": "2026-12-07",
                "provider": "claude-code", "harness_model": "claude-opus-5-5-high",
            })
            default = self.client.post("/api/agent/chat", json={
                "message": "默认模型", "symbol": "NVDA", "trading_date": "2026-12-07",
                "provider": "claude-code",
            })
            for bad_model in (
                "claude", "opus", "sonnet", "default", "auto",
                "-claude-opus", "gemini-", "claude-opus-", "gemini-4 neon",
                "Gemini-4-Neon-High", "claude-opus..5", "claude-opus;rm",
                "gemini-" + "a" * 60, "../gemini-4", "gemini-x\n--evil",
            ):
                with self.subTest(bad_model=bad_model):
                    bad = self.client.post("/api/agent/chat", json={
                        "message": "分析", "symbol": "NVDA", "trading_date": "2026-12-07",
                        "provider": "claude-code", "harness_model": bad_model,
                    })
                    self.assertEqual(bad.status_code, 400)
                    self.assertIn("harness_model", bad.json()["detail"])
        self.assertEqual(custom_gemini.status_code, 200)
        self.assertEqual(custom_claude.status_code, 200)
        self.assertEqual(default.status_code, 200)
        self.assertEqual(
            models,
            ["gemini-pro-orchestrator-neon", "claude-opus-5-5-high", "gemini-4-neon-high"],
        )
        self.assertIn("gemini-pro-orchestrator-neon", custom_gemini.text)
        self.assertIn("gemini-pro-orchestrator-neon", prompts[0])
        self.assertIn("claude-opus-5-5-high", custom_claude.text)
        self.assertIn("claude-opus-5-5-high", prompts[1])
        self.assertIn("gemini-4-neon-high", default.text)
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_claude_harness_status_is_optional_and_graceful(self):
        fake = types.ModuleType("tvdot.claude_harness")
        fake.claude_harness_available = lambda: True
        with patch.dict(sys.modules, {"tvdot.claude_harness": fake}):
            available = self.client.get("/api/llm/config").json()
        self.assertEqual(available["claude_harness"], {"available": True})
        with patch.object(web_server, "_load_claude_harness", side_effect=ImportError("SECRET-IMPORT")):
            missing = self.client.get("/api/llm/config").json()
        self.assertEqual(missing["claude_harness"], {"available": False})
        self.assertNotIn("SECRET-IMPORT", json.dumps(missing))

    def test_agent_ui_has_compact_local_provider_switch_without_login_claim(self):
        html = self.client.get("/").text
        script = self.client.get("/static/app.js").text
        readme = (web_server.PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for expected in (
            'id="chat-provider"', 'id="chat-provider-status"', "跟随全局",
            'value="antigravity"', 'value="codex"', 'value="claude-code"',
            "Claude Code (原生工具)", "仅对本次对话请求覆盖模型",
            'id="chat-harness-model"', 'id="chat-harness-model-wrap"',
            ">agy 模型</label>",
            'value="gemini-4-neon-high"', "Claude Code 仅作为 harness",
            "本机 Antigravity (agy) 模型提供",
            "不直连 Anthropic API 或 Claude OAuth",
            "跨日随问题发给本机 agy 模型",
        ):
            self.assertIn(expected, html)
        for expected in (
            "payload.provider = providerOverride", "payload.harness_model = harnessModel",
            "登录未验证", "未登录或登录已失效",
            'currentEvent === "provider_error"', 'selected === CLAUDE_HARNESS_PROVIDER',
            '"claude-code": "Claude Code + agy"',
            "原生工具 · 本机 agy 模型 · 登录未验证", "不做原预计算或关键词流程",
            "原生工具不可用 · 需 claude + agy + MCP",
            "本机 Antigravity (agy) 模型", "运行 agy 登录",
            "provider: CLAUDE_HARNESS_PROVIDER", "isSafeHarnessModel",
            "const HARNESS_MODEL_MAX_LEN = 64;",
            r"/^[a-z][a-z0-9]*(?:\.[a-z0-9]+)*-[a-z0-9]+(?:[._-][a-z0-9]+)*$/",
            "未测试 agy 登录",
        ):
            self.assertIn(expected, script)
        for expected in (
            "**agy 模型**",
            "claude-opus-5-5-*",
            "claude-sonnet-5-5-*",
            "tvdot.claude_gateway.harness_gateway(model)",
            "不直连 Anthropic API",
        ):
            self.assertIn(expected, readme)

    def test_chat_sse_for_both_local_agents_and_codex_chart(self):
        for provider, cli_label in (("antigravity", "Antigravity CLI (agy)"), ("codex", "Codex CLI (codex)")):
            with self.subTest(provider=provider):
                calls = []

                async def stream(binary, prompt, **options):
                    calls.append((binary, prompt, options))
                    yield "第一段"
                    yield "第二段"

                chart_path = str(self.binary.parent / "chart.png")
                context = {"price_action": {"pdh": 100, "vrvp": {"poc": 98}}, "scenario": {"target": 105}}
                with (
                    patch.dict(os.environ, {"LLM_PROVIDER": provider, "LLM_ATTACH_CHART": "1", "LLM_EFFORT": "high"}),
                    patch.object(web_server, "analyze_symbol", side_effect=[{}, {"chart_path": chart_path}]) as analyze,
                    patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
                    patch.object(web_server, "_agent_price_context", return_value=context) as price_context,
                    patch.object(web_server, f"stream_{provider}", stream),
                ):
                    response = self.client.post("/api/agent/chat", json={
                        "message": "当前怎么看？", "symbol": "NVDA", "period": "30d", "interval": "15m",
                        "history": [{"role": "assistant", "content": "前次分析"}],
                    })
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/event-stream", response.headers["content-type"])
                self.assertIn(cli_label, response.text)
                self.assertIn('event: delta\ndata: {"text": "第一段"}', response.text)
                self.assertIn('event: delta\ndata: {"text": "第二段"}', response.text)
                self.assertIn("event: done", response.text)
                self.assertIn('"trading_date":', response.text)
                price_context.assert_called_once_with("NVDA", "30d", "15m")
                binary, prompt, options = calls[0]
                self.assertEqual(binary, str(self.binary))
                for item in ("前次分析", '"price_action"', '"vrvp"', '"scenario"', "30d, 15m"):
                    self.assertIn(item, prompt)
                self.assertEqual(options["effort"], "high" if provider == "codex" else "")
                if provider == "codex":
                    self.assertEqual(options["image_path"], chart_path)
                    self.assertEqual(analyze.call_args.kwargs, {"render_chart": True, "output_dir": web_server.OUTPUTS_DIR})
                else:
                    analyze.assert_called_once()
                    self.assertNotIn("image_path", options)

    def test_chart_and_context_errors_do_not_prevent_cli_or_rule_fallback(self):
        calls = []

        async def failing_stream(binary, prompt, **options):
            calls.append(options)
            if binary:
                raise RuntimeError("login required")
            yield ""

        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "codex", "LLM_ATTACH_CHART": "true"}),
            patch.object(web_server, "analyze_symbol", side_effect=[{}, ValueError("chart unavailable")]),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "_agent_price_context", side_effect=ValueError("no data")),
            patch.object(web_server, "stream_codex", failing_stream),
        ):
            response = self.client.post("/api/agent/chat", json={"message": "怎么看？"})
        self.assertIn("K 线图生成失败", response.text)
        self.assertIn("已自动降级", response.text)
        self.assertIn("规则报告", response.text)
        self.assertIn("login required", response.text)
        self.assertIn('"code": "not_logged_in"', response.text)
        self.assertIn("未登录或登录已失效", response.text)
        self.assertIsNone(calls[0]["image_path"])

    def test_chat_cli_generic_failure_reports_failed_and_falls_back(self):
        async def failing_stream(binary, prompt, **options):
            raise RuntimeError("rate limit exceeded")
            yield ""

        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "codex"}),
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "_agent_price_context", return_value={}),
            patch.object(web_server, "stream_codex", failing_stream),
        ):
            response = self.client.post("/api/agent/chat", json={"message": "怎么看？", "symbol": "NVDA"})
        self.assertEqual(response.status_code, 200)
        self.assertIn('"code": "failed"', response.text)
        self.assertIn("大模型调用失败", response.text)
        self.assertIn("调用失败", response.text)
        self.assertIn("rate limit exceeded", response.text)
        self.assertIn("规则报告", response.text)

    def test_price_context_has_vrvp_supply_demand_and_scenario(self):
        df = pd.DataFrame({
            "Open": [100 + i / 10 for i in range(60)],
            "High": [101 + i / 10 for i in range(60)],
            "Low": [99 + i / 10 for i in range(60)],
            "Close": [100.5 + i / 10 for i in range(60)],
            "Volume": [1000 + i for i in range(60)],
        }, index=pd.date_range("2025-01-01", periods=60, freq="15min"))
        with patch.object(web_server, "fetch_ohlcv", return_value=df) as fetch:
            context = web_server._agent_price_context("NVDA", "30d", "15m")
        fetch.assert_called_once_with("NVDA", period="30d", interval="15m")
        pa = context["price_action"]
        self.assertAlmostEqual(pa["pdh"], df.iloc[-2]["High"])
        self.assertAlmostEqual(pa["pdl"], df.iloc[-2]["Low"])
        self.assertIn("supply_zone", pa)
        self.assertIn("demand_zone", pa)
        self.assertEqual(sum(pa["vrvp"]["volume_by_price_bin"]), df["Volume"].sum())
        self.assertIn("target", context["scenario"])

    def test_api_llm_models_endpoint(self):
        agy_payload = {
            "provider": "antigravity",
            "available": True,
            "binary": str(self.binary),
            "default_model": "",
            "models": [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "description": "", "efforts": ["high"]}],
            "source": "agy models",
            "cached": False,
            "error": "",
        }
        codex_payload = {
            "provider": "codex",
            "available": True,
            "binary": str(self.binary),
            "default_model": "gpt-6.2-sol",
            "models": [{"id": "gpt-6.2-sol", "label": "GPT-6.2-Sol", "description": "", "efforts": ["low", "medium", "xhigh"]}],
            "source": "codex models_cache.json",
            "cached": False,
            "error": "",
        }
        with patch.object(web_server, "list_local_agent_models", AsyncMock(side_effect=[agy_payload, codex_payload])) as mock_list:
            agy_resp = self.client.get("/api/llm/models", params={"provider": "antigravity"})
            codex_resp = self.client.get("/api/llm/models", params={"provider": "codex", "refresh": "true"})
        self.assertEqual(agy_resp.status_code, 200)
        self.assertEqual(agy_resp.json(), agy_payload)
        self.assertEqual(codex_resp.status_code, 200)
        self.assertEqual(codex_resp.json(), codex_payload)
        mock_list.assert_any_await("antigravity", "", refresh=False)
        mock_list.assert_any_await("codex", "", refresh=True)

        openai_resp = self.client.get("/api/llm/models", params={"provider": "openai"})
        self.assertEqual(openai_resp.status_code, 200)
        self.assertEqual(openai_resp.json()["source"], "static")
        self.assertEqual(openai_resp.json()["default_model"], "gpt-4o-mini")
        self.assertEqual(openai_resp.json()["models"], [])

    def test_api_llm_models_for_claude_harness_reuses_all_safe_agy_models(self):
        agy_payload = {
            "provider": "antigravity",
            "available": True,
            "binary": "/fake/agy",
            "default_model": "",
            "models": [
                {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "description": "", "efforts": []},
                {"id": "gemini-pro-orchestrator-neon", "label": "Gemini Pro", "description": "", "efforts": []},
                {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)", "description": "", "efforts": []},
                {"id": "claude-sonnet-5-5-medium", "label": "Claude Sonnet 5.5 (Medium)", "description": "", "efforts": []},
                {"id": "claude", "label": "Bare alias", "description": "", "efforts": []},
                {"id": "default", "label": "Bare default", "description": "", "efforts": []},
                {"id": "gemini-bad;rm", "label": "Bad", "description": "", "efforts": []},
                {"id": "gemini-", "label": "Empty", "description": "", "efforts": []},
                {"id": "Gemini-Upper-1", "label": "Upper", "description": "", "efforts": []},
                {"id": "claude-opus..5", "label": "Double dot", "description": "", "efforts": []},
                {"id": "a-" + "b" * 63, "label": "Too long", "description": "", "efforts": []},
            ],
            "source": "agy models",
            "cached": False,
            "error": "",
        }
        with patch.object(web_server, "list_local_agent_models", AsyncMock(return_value=agy_payload)) as mock_list:
            resp = self.client.get("/api/llm/models", params={"provider": "claude-code"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["provider"], "claude-code")
        self.assertEqual(body["default_model"], "gemini-4-neon-high")
        self.assertEqual(
            [model["id"] for model in body["models"]],
            [
                "gemini-4-neon-high",
                "gemini-pro-orchestrator-neon",
                "claude-opus-5-5-high",
                "claude-sonnet-5-5-medium",
            ],
        )
        mock_list.assert_awaited_once_with("antigravity", "", refresh=False)

    def test_agent_sessions_endpoints_and_date_validation(self):
        listed = self.client.get("/api/agent/sessions")
        self.assertEqual(listed.status_code, 200)
        body = listed.json()
        self.assertIn("current_trading_date", body)
        self.assertIn("et_time", body)
        self.assertIsInstance(body["sessions"], list)
        self.assertEqual(body["sessions"][0]["trading_date"], body["current_trading_date"])
        self.assertTrue(body["sessions"][0]["is_current"])

        detail = self.client.get("/api/agent/sessions/2026-12-07")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["trading_date"], "2026-12-07")
        self.assertEqual(detail.json()["messages"], [])

        for bad in ("2026-13-40", "not-a-date", "2026-1-1"):
            with self.subTest(bad=bad):
                self.assertEqual(self.client.get(f"/api/agent/sessions/{bad}").status_code, 400)
                self.assertEqual(self.client.delete(f"/api/agent/sessions/{bad}").status_code, 400)

        deleted = self.client.delete("/api/agent/sessions/2026-12-07")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json(), {"cleared": True, "trading_date": "2026-12-07"})

    def test_chat_persists_per_trading_date_and_keeps_context_isolated(self):
        prompts = []

        async def stream(binary, prompt, **options):
            prompts.append(prompt)
            yield "ANSWER"

        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "codex", "LLM_MODEL": "", "LLM_EFFORT": "medium"}),
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "_agent_price_context", return_value={}),
            patch.object(web_server, "stream_codex", stream),
        ):
            first = self.client.post("/api/agent/chat", json={
                "message": "AAPL 今日怎么看", "trading_date": "2026-12-07", "symbol": "AAPL",
            })
            second = self.client.post("/api/agent/chat", json={
                "message": "TSLA 今日怎么看", "trading_date": "2026-12-04", "symbol": "TSLA",
            })
            third = self.client.post("/api/agent/chat", json={
                "message": "继续分析 AAPL", "trading_date": "2026-12-07", "symbol": "AAPL",
            })

        for response, expected_date in ((first, "2026-12-07"), (second, "2026-12-04"), (third, "2026-12-07")):
            self.assertEqual(response.status_code, 200)
            self.assertIn(f'event: done\ndata: {{"trading_date": "{expected_date}"}}', response.text)

        day1 = self.client.get("/api/agent/sessions/2026-12-07").json()
        day2 = self.client.get("/api/agent/sessions/2026-12-04").json()
        self.assertEqual(len(day1["messages"]), 4)
        self.assertEqual(len(day2["messages"]), 2)
        self.assertEqual(day1["messages"][0]["content"], "AAPL 今日怎么看")
        self.assertEqual(day1["messages"][1]["content"], "ANSWER")
        self.assertEqual(day2["messages"][0]["content"], "TSLA 今日怎么看")
        self.assertIn("AAPL", day1["symbols"])
        self.assertIn("TSLA", day2["symbols"])
        self.assertNotIn("TSLA", day1["symbols"])

        # Third turn sent no history: the API restored only the 2026-12-07 window.
        self.assertIn("AAPL 今日怎么看", prompts[2])
        self.assertNotIn("TSLA 今日怎么看", prompts[2])
        self.assertIn("继续分析 AAPL", prompts[2])

        listing = self.client.get("/api/agent/sessions").json()
        summaries = {s["trading_date"]: s for s in listing["sessions"]}
        self.assertEqual(summaries["2026-12-07"]["message_count"], 4)
        self.assertEqual(summaries["2026-12-04"]["message_count"], 2)
        self.assertEqual(summaries["2026-12-07"]["preview"], "ANSWER")


if __name__ == "__main__":
    unittest.main()
