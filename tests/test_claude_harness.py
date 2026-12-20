from contextlib import aclosing, asynccontextmanager
from importlib.util import find_spec
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

from tvdot import claude_harness


PROMPT = "用户：NVDA 最近怎么样？\n助手：先看周线。\n用户：今天呢？"


def _stream(event):
    return {"type": "stream_event", "event": event}


def _assistant(msg_id, blocks, **extra):
    return {
        "type": "assistant",
        "message": {
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "content": blocks,
        },
        **extra,
    }


def _user_result(tool_id, *, is_error=False, content="tool output"):
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": content,
                    "is_error": is_error,
                }
            ],
        },
    }


def _success_result(text="", **extra):
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": text,
        "num_turns": 1,
        "permission_denials": [],
        **extra,
    }


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(
            patch.dict(
                os.environ,
                {"HOME": str(self.home), "CLAUDE_CLI_PATH": "", "PATH": ""},
                clear=True,
            )
        )
        self.agy = self._touch(self.tmp / "bin" / "agy")
        self.enterContext(
            patch.object(claude_harness, "_detect_agy_binary", return_value=str(self.agy))
        )
        self.enterContext(
            patch.object(claude_harness, "_mcp_available", return_value=True)
        )

    def _touch(self, path, executable=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755 if executable else 0o644)
        return path

    def test_missing_cli_is_not_available(self):
        with patch.object(claude_harness.shutil, "which", return_value=None):
            self.assertEqual(claude_harness.detect_claude_binary(), "")
            self.assertFalse(claude_harness.claude_harness_available())

    def test_path_search_finds_claude_without_running_it(self):
        path = self._touch(self.tmp / "bin" / "claude")
        with patch.dict(os.environ, {"PATH": str(path.parent)}):
            with patch.object(claude_harness.shutil, "which", return_value=str(path)) as which:
                self.assertEqual(claude_harness.detect_claude_binary(), str(path))
                self.assertTrue(claude_harness.claude_harness_available())
        which.assert_called_with("claude")

    def test_cli_path_override_precedes_path_and_expands_home(self):
        override = self._touch(self.home / "my claude")
        path_binary = self._touch(self.tmp / "bin" / "claude")
        with (
            patch.dict(os.environ, {"CLAUDE_CLI_PATH": "~/my claude"}),
            patch.object(claude_harness.shutil, "which", return_value=str(path_binary)) as which,
        ):
            self.assertEqual(claude_harness.detect_claude_binary(), str(override))
        which.assert_not_called()

        # An invalid override falls back to the normal search order.
        with (
            patch.dict(os.environ, {"CLAUDE_CLI_PATH": "~/missing"}),
            patch.object(claude_harness.shutil, "which", return_value=str(path_binary)),
        ):
            self.assertEqual(claude_harness.detect_claude_binary(), str(path_binary))

    def test_known_install_dirs_are_checked_and_non_executables_ignored(self):
        local = self._touch(self.home / ".local" / "bin" / "claude", executable=False)
        native = self._touch(self.home / ".claude" / "local" / "claude")
        with patch.object(claude_harness.shutil, "which", return_value=None):
            self.assertEqual(claude_harness.detect_claude_binary(), str(native))
        self.assertNotEqual(str(local), str(native))
        native.chmod(0o644)
        with patch.object(claude_harness.shutil, "which", return_value=None):
            self.assertFalse(claude_harness.claude_harness_available())

    def test_requires_claude_agy_and_mcp_together(self):
        claude = self._touch(self.tmp / "bin" / "claude")
        with patch.object(claude_harness.shutil, "which", return_value=str(claude)):
            self.assertTrue(claude_harness.claude_harness_available())
            with patch.object(claude_harness, "_detect_agy_binary", return_value=""):
                self.assertFalse(claude_harness.claude_harness_available())
            with patch.object(claude_harness, "_mcp_available", return_value=False):
                self.assertFalse(claude_harness.claude_harness_available())



class AgyDiscoveryTests(unittest.TestCase):
    def test_agy_detection_reuses_local_agents_discovery(self):
        with patch("tvdot.local_agents.detect_agent_binary", return_value="/x/agy") as detect:
            self.assertEqual(claude_harness._detect_agy_binary(), "/x/agy")
        detect.assert_called_once_with("antigravity")


class CommandConfigTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(self.home),
                    "PATH": "/usr/bin:/bin",
                    "LANG": "zh_CN.UTF-8",
                    "CLAUDE_CONFIG_DIR": "/custom/claude",
                    "HTTPS_PROXY": "http://127.0.0.1:2080",
                    "NO_PROXY": "localhost,127.0.0.1",
                    "PYTHONPATH": "/custom/pythonpath",
                    "CLAUDE_CODE_MAX_RETRIES": "9",
                    "OPENAI_API_KEY": "openai-secret",
                    "ANTHROPIC_API_KEY": "anthropic-secret",
                    "ANTHROPIC_AUTH_TOKEN": "anthropic-token",
                    "LLM_API_KEY": "llm-secret",
                    "ALPACA_API_KEY": "alpaca-secret",
                    "FINNHUB_API_KEY": "finnhub-secret",
                    "MCP_AUTH_TOKEN": "mcp-secret",
                    "GITHUB_TOKEN": "github-secret",
                    "AWS_SECRET_ACCESS_KEY": "aws-secret",
                    "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
                    "CLAUDECODE": "1",
                    "NODE_OPTIONS": "--require /tmp/hook.js",
                },
                clear=True,
            )
        )

    @staticmethod
    def _flag_value(args, flag):
        return args[args.index(flag) + 1]

    def test_command_flags_and_private_mcp_config(self):
        args = claude_harness._build_command("/fake/claude")
        self.assertEqual(args[:2], ["/fake/claude", "-p"])
        self.assertIn("--bare", args)
        self.assertEqual(self._flag_value(args, "--model"), "gemini-4-neon-high")
        self.assertNotIn("--fallback-model", args)
        self.assertEqual(self._flag_value(args, "--output-format"), "stream-json")
        for flag in (
            "--verbose",
            "--include-partial-messages",
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--no-session-persistence",
        ):
            self.assertIn(flag, args)
        self.assertEqual(self._flag_value(args, "--tools"), "")
        self.assertEqual(self._flag_value(args, "--setting-sources"), "")
        self.assertEqual(self._flag_value(args, "--permission-mode"), "dontAsk")
        max_turns = int(self._flag_value(args, "--max-turns"))
        self.assertGreater(max_turns, 0)
        self.assertLessEqual(max_turns, 10)
        self.assertNotIn(PROMPT, " ".join(args))

        for valid_model in (
            "gemini-pro-orchestrator-neon",
            "claude-opus-5-5-high",
            "claude-sonnet-5-5-medium",
        ):
            with self.subTest(valid_model=valid_model):
                custom = claude_harness._build_command("/fake/claude", valid_model)
                self.assertIn("--bare", custom)
                self.assertEqual(self._flag_value(custom, "--model"), valid_model)
        for bad_model in (
            "claude",
            "opus",
            "sonnet",
            "default",
            "auto",
            "-claude-opus-5-5",
            "gemini-",
            "claude-opus-",
            "Gemini-4-Neon-High",
            "Claude-Opus-5-5-High",
            "gemini-x\n--evil",
            "claude-opus;rm",
            "../claude-opus",
            "claude-opus..5",
            "gemini-" + "a" * 60,
        ):
            with self.subTest(bad_model=bad_model), self.assertRaises(ValueError):
                claude_harness._build_command("/fake/claude", bad_model)

        allowed = self._flag_value(args, "--allowedTools").split(",")
        self.assertEqual(
            allowed,
            [
                "mcp__tvdot__indicators",
                "mcp__tvdot__analyze",
                "mcp__tvdot__news",
            ],
        )
        self.assertFalse(any("*" in item for item in allowed))
        self.assertNotIn("Bash", allowed)

        config = json.loads(self._flag_value(args, "--mcp-config"))
        self.assertEqual(list(config["mcpServers"]), ["tvdot"])
        server = config["mcpServers"]["tvdot"]
        self.assertEqual(server["type"], "stdio")
        self.assertEqual(server["command"], sys.executable)
        self.assertEqual(
            server["args"], ["-m", "tvdot.claude_harness", "--mcp-stdio"]
        )
        pythonpath = server["env"]["PYTHONPATH"].split(os.pathsep)
        self.assertEqual(pythonpath[0], str(claude_harness._PROJECT_ROOT))
        self.assertIn("/custom/pythonpath", pythonpath)
        serialized = json.dumps(config, ensure_ascii=False)
        for secret in (
            "openai-secret",
            "anthropic-secret",
            "anthropic-token",
            "llm-secret",
            "alpaca-secret",
            "finnhub-secret",
            "mcp-secret",
            "github-secret",
            "aws-secret",
        ):
            self.assertNotIn(secret, serialized)
            self.assertNotIn(secret, " ".join(args))

    def test_only_unauthenticated_loopback_proxy_reaches_market_tools(self):
        with patch.dict(os.environ, HTTP_PROXY="http://127.0.0.1:9090",
                        HTTPS_PROXY="http://name:password@localhost:9090"):
            env = claude_harness._mcp_config()["mcpServers"]["tvdot"]["env"]
            self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:9090")
            self.assertNotIn("HTTPS_PROXY", env)
            self.assertNotIn("HTTP_PROXY", claude_harness._cli_env())

    def test_cli_env_is_allowlisted_and_disables_sdk_retries(self):
        env = claude_harness._cli_env()
        self.assertEqual(env["HOME"], str(self.home))
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], "/custom/claude")
        self.assertEqual(env["CLAUDE_CODE_MAX_RETRIES"], "0")
        self.assertEqual(env["NO_COLOR"], "1")
        self.assertEqual(env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertEqual(env["DISABLE_AUTOUPDATER"], "1")
        self.assertEqual(env["DISABLE_TELEMETRY"], "1")
        self.assertEqual(env["DISABLE_ERROR_REPORTING"], "1")
        self.assertEqual(env["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        path_parts = env["PATH"].split(os.pathsep)
        self.assertIn("/usr/bin", path_parts)
        self.assertIn(str(self.home / ".local" / "bin"), path_parts)
        for forbidden in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "LLM_API_KEY",
            "ALPACA_API_KEY",
            "FINNHUB_API_KEY",
            "MCP_AUTH_TOKEN",
            "GITHUB_TOKEN",
            "AWS_SECRET_ACCESS_KEY",
            "SSH_AUTH_SOCK",
            "CLAUDECODE",
            "NODE_OPTIONS",
            "PYTHONPATH",
            "HTTPS_PROXY",
            "NO_PROXY",
            "HTTP_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        ):
            self.assertNotIn(forbidden, env)
        for secret in (
            "openai-secret",
            "anthropic-secret",
            "anthropic-token",
            "llm-secret",
            "alpaca-secret",
            "finnhub-secret",
            "mcp-secret",
            "github-secret",
            "aws-secret",
            "http://127.0.0.1:2080",
        ):
            self.assertNotIn(secret, env.values())

    def test_gateway_env_overrides_and_strips_proxies_and_claude_auth(self):
        env = claude_harness._gateway_env(
            {
                "ANTHROPIC_BASE_URL": "http://127.0.0.1:4567",
                "ANTHROPIC_AUTH_TOKEN": "gateway-token",
                "HTTPS_PROXY": "http://127.0.0.1:9999",
                "https_proxy": "http://127.0.0.1:9999",
                "NO_PROXY": "localhost",
                "ANTHROPIC_API_KEY": "real-claude-key",
                "CLAUDE_CODE_OAUTH_TOKEN": "real-oauth-token",
                "CLAUDE_CODE_MAX_RETRIES": "9",
                "DISABLE_TELEMETRY": "0",
            }
        )
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "http://127.0.0.1:4567")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "gateway-token")
        self.assertEqual(env["HOME"], str(self.home))
        self.assertEqual(env["CLAUDE_CODE_MAX_RETRIES"], "0")
        self.assertEqual(env["DISABLE_TELEMETRY"], "1")
        for forbidden in (
            "HTTPS_PROXY",
            "https_proxy",
            "NO_PROXY",
            "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_OAUTH_TOKEN",
        ):
            self.assertNotIn(forbidden, env)
        with self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "缺少必要配置"):
            claude_harness._gateway_env({"ANTHROPIC_BASE_URL": "http://127.0.0.1:4567"})
        with self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "有效环境配置"):
            claude_harness._gateway_env("not-a-mapping")

    @unittest.skipUnless(find_spec("dotenv"), "requires python-dotenv")
    def test_mcp_dotenv_loader_keeps_only_market_news_allowlist(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env_file = project / "settings.env"
        env_file.write_text(
            "\n".join(
                [
                    "DATA_SOURCE=alpaca",
                    "ALPACA_API_KEY=dotenv-alpaca-key",
                    "ALPACA_API_SECRET=dotenv-alpaca-secret",
                    "FINNHUB_API_KEY=dotenv-finnhub-overrides",
                    "NEWS_SOURCES=yahoo,alpaca",
                    "OPENAI_API_KEY=dotenv-openai",
                    "ANTHROPIC_API_KEY=dotenv-anthropic",
                    "LLM_API_KEY=dotenv-llm",
                    "NEWS_LLM_API_KEY=dotenv-news-llm",
                    "MCP_AUTH_TOKEN=dotenv-mcp",
                    "GITHUB_TOKEN=dotenv-github",
                    "REDDIT_CLIENT_SECRET=dotenv-reddit",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        env = {
            "FINNHUB_API_KEY": "already-set",
            "OPENAI_API_KEY": "existing-openai",
        }
        with patch.dict(os.environ, env, clear=True):
            claude_harness._load_tool_env_from_dotenv(env_file)
            self.assertEqual(os.environ["DATA_SOURCE"], "alpaca")
            self.assertEqual(os.environ["ALPACA_API_KEY"], "dotenv-alpaca-key")
            self.assertEqual(os.environ["ALPACA_API_SECRET"], "dotenv-alpaca-secret")
            self.assertEqual(os.environ["FINNHUB_API_KEY"], "already-set")
            self.assertEqual(os.environ["NEWS_SOURCES"], "yahoo,alpaca")
            for key in (
                "ANTHROPIC_API_KEY",
                "LLM_API_KEY",
                "NEWS_LLM_API_KEY",
                "MCP_AUTH_TOKEN",
                "GITHUB_TOKEN",
                "REDDIT_CLIENT_SECRET",
            ):
                self.assertNotIn(key, os.environ)
            self.assertEqual(os.environ["OPENAI_API_KEY"], "existing-openai")

    def test_mcp_stdio_main_uses_private_server(self):
        fake_server = types.SimpleNamespace(run=Mock())
        with (
            patch.object(claude_harness, "_load_tool_env_from_dotenv") as load,
            patch.object(claude_harness, "_build_mcp_server", return_value=fake_server) as build,
        ):
            self.assertEqual(claude_harness.main(["--mcp-stdio"]), 0)
        load.assert_called_once_with()
        build.assert_called_once_with()
        fake_server.run.assert_called_once_with(transport="stdio")

    def test_mcp_config_imports_source_checkout_from_an_empty_cwd(self):
        server = claude_harness._mcp_config()["mcpServers"]["tvdot"]
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run(
                [server["command"], "-m", "tvdot.claude_harness", "--help"],
                cwd=cwd,
                env=server["env"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(os.listdir(cwd), [])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Private stdio MCP server", proc.stdout)

    def test_gateway_factory_returns_harness_gateway_and_keeps_alias(self):
        from tvdot import claude_gateway

        self.assertIs(claude_harness._harness_gateway_factory, claude_harness._gemini_gateway_factory)
        self.assertIs(claude_harness._gemini_gateway_factory(), claude_gateway.harness_gateway)

    def test_exit_error_messages_are_mapped_without_stderr_text(self):
        login = claude_harness._exit_error_message(
            "Claude Code", 1, b"Not logged in: token=sk-raw-secret"
        )
        self.assertIn("登录", login)
        self.assertIn("agy", login)
        self.assertNotIn("sk-raw-secret", login)
        rate = claude_harness._exit_error_message(
            "Claude Code", 1, b"rate limit exceeded"
        )
        self.assertIn("频繁", rate)
        self.assertIn("agy", rate)
        generic = claude_harness._exit_error_message(
            "Claude Code", 7, b"fatal sk-raw-secret-value"
        )
        self.assertIn("退出码 7", generic)
        self.assertNotIn("sk-raw-secret-value", generic)


class ParserTests(unittest.TestCase):
    def test_reject_missing_or_extra_tools_at_startup(self):
        for tools in ([], [*claude_harness._ALLOWED_CLAUDE_TOOLS, "Bash"]):
            with self.assertRaises(claude_harness.ClaudeHarnessError):
                claude_harness._ClaudeStreamParser().feed({
                    "type": "system", "subtype": "init", "tools": tools,
                    "mcp_servers": [{"name": "tvdot", "status": "connected"}],
                })

    @staticmethod
    def _feed_all(parser, events):
        out = []
        for event in events:
            out.extend(parser.feed(event))
        return out

    def test_partial_stream_progress_and_completed_messages_do_not_duplicate(self):
        parser = claude_harness._ClaudeStreamParser(max_turns=6)
        events = [
            {
                "type": "system",
                "subtype": "init",
                "tools": list(claude_harness._ALLOWED_CLAUDE_TOOLS),
                "mcp_servers": [{"name": "tvdot", "status": "connected"}],
            },
            _stream({"type": "message_start", "message": {"id": "msg_1"}}),
            _stream(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "thinking", "thinking": ""},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": "内部推理"},
                }
            ),
            _stream({"type": "content_block_stop", "index": 0}),
            _stream(
                {
                    "type": "content_block_start",
                    "index": 1,
                    "content_block": {"type": "text", "text": ""},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "text_delta", "text": "先看"},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "text_delta", "text": "指标。"},
                }
            ),
            _stream({"type": "content_block_stop", "index": 1}),
            _stream(
                {
                    "type": "content_block_start",
                    "index": 2,
                    "content_block": {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "mcp__tvdot__indicators",
                        "input": {},
                    },
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 2,
                    "delta": {"type": "input_json_delta", "partial_json": '{"symbol":"NV'},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 2,
                    "delta": {"type": "input_json_delta", "partial_json": 'DA"}'},
                }
            ),
            _stream({"type": "content_block_stop", "index": 2}),
            _assistant(
                "msg_1",
                [
                    {"type": "text", "text": "先看指标。"},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "mcp__tvdot__indicators",
                        "input": {"symbol": "NVDA"},
                    },
                ],
            ),
            _user_result("toolu_1", content="raw-secret-tool-output"),
            _stream({"type": "message_start", "message": {"id": "msg_2"}}),
            _stream(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "结论："},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "偏多。"},
                }
            ),
            _stream({"type": "content_block_stop", "index": 0}),
            _assistant("msg_2", [{"type": "text", "text": "结论：偏多。"}]),
            _assistant("msg_2", [{"type": "text", "text": "结论：偏多。"}]),
            _success_result("结论：偏多。", num_turns=2),
        ]

        out = self._feed_all(parser, events)
        out.extend(parser.finish())
        self.assertEqual(
            out,
            [
                ("delta", "先看"),
                ("delta", "指标。"),
                ("step", "正在调用工具 indicators（NVDA）..."),
                ("step", "工具 indicators 已完成。"),
                ("delta", "结论："),
                ("delta", "偏多。"),
            ],
        )
        rendered = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("内部推理", rendered)
        self.assertNotIn("raw-secret-tool-output", rendered)

    def test_completed_messages_only_and_result_fallback(self):
        parser = claude_harness._ClaudeStreamParser()
        out = self._feed_all(
            parser,
            [
                _assistant(
                    "msg_1",
                    [
                        {
                            "type": "tool_use",
                            "id": "toolu_a",
                            "name": "analyze",
                            "input": {"symbol": " nvda "},
                        }
                    ],
                ),
                _user_result("toolu_a", is_error=True, content="secret-error-body"),
                _assistant("msg_2", [{"type": "text", "text": "最终回答"}]),
                _success_result("最终回答"),
            ],
        )
        out.extend(parser.finish())
        self.assertEqual(
            out,
            [
                ("step", "正在调用工具 analyze（NVDA）..."),
                ("step", "工具 analyze 返回错误，Claude 将基于可用信息继续分析。"),
                ("delta", "最终回答"),
            ],
        )
        self.assertNotIn("secret-error-body", json.dumps(out, ensure_ascii=False))

        fallback = claude_harness._ClaudeStreamParser()
        result = self._feed_all(fallback, [_success_result("仅结果回退")])
        result.extend(fallback.finish())
        self.assertEqual(result, [("delta", "仅结果回退")])

        empty = claude_harness._ClaudeStreamParser()
        empty.feed({"type": "result", "subtype": "success", "is_error": False})
        with self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "未返回分析内容"):
            empty.finish()

    def test_partial_text_mismatch_and_hold_prefix_do_not_duplicate_or_leak(self):
        # Text beginning like a possible CLI error is held only while it could
        # match; normal prose then flushes intact.
        parser = claude_harness._ClaudeStreamParser()
        out = []
        out.extend(
            parser.feed(
                _stream(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "A"},
                    }
                )
            )
        )
        self.assertEqual(out, [])
        out.extend(
            parser.feed(
                _stream(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "PI usage is rising"},
                    }
                )
            )
        )
        self.assertEqual(out, [("delta", "API usage is rising")])
        # The completed assistant message matches what was already streamed.
        out = parser.feed(
            _assistant("msg_api", [{"type": "text", "text": "API usage is rising"}])
        )
        self.assertEqual(out, [])

        # A completed message that carries extra trailing text emits only the
        # un-streamed suffix.
        parser2 = claude_harness._ClaudeStreamParser()
        out2 = []
        out2.extend(
            parser2.feed(
                _stream(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "前半"},
                    }
                )
            )
        )
        out2.extend(
            parser2.feed(
                _assistant("msg_extra", [{"type": "text", "text": "前半后半"}])
            )
        )
        self.assertEqual(out2, [("delta", "前半"), ("delta", "后半")])

        # A held prefix completed only by result.result is emitted once.
        parser3 = claude_harness._ClaudeStreamParser()
        out3 = []
        out3.extend(
            parser3.feed(
                _stream(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "A"},
                    }
                )
            )
        )
        out3.extend(parser3.feed(_success_result("API usage is rising")))
        out3.extend(parser3.finish())
        self.assertEqual(
            out3, [("delta", "A"), ("delta", "PI usage is rising")]
        )

    def test_api_error_text_is_suppressed_and_mapped_to_safe_message(self):
        parser = claude_harness._ClaudeStreamParser()
        out = []
        error_text = "API Error: Unable to connect to API (UND_ERR_INVALID_ARG) key=sk-live-secret"
        out.extend(
            parser.feed(
                _stream(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "API "},
                    }
                )
            )
        )
        out.extend(
            parser.feed(
                _stream(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": error_text[4:]},
                    }
                )
            )
        )
        self.assertEqual(out, [])
        with self.assertRaises(claude_harness.ClaudeHarnessError) as ctx:
            parser.feed(
                _assistant(
                    "msg_err",
                    [{"type": "text", "text": error_text}],
                    error="unknown",
                )
            )
        message = str(ctx.exception)
        self.assertIn("无法连接或调用 API", message)
        for raw in ("UND_ERR_INVALID_ARG", "sk-live-secret", "API Error:"):
            self.assertNotIn(raw, message)

        # Even when the CLI reports result subtype=success, error-looking result
        # text is not emitted as an answer.
        no_text = claude_harness._ClaudeStreamParser()
        with self.assertRaises(claude_harness.ClaudeHarnessError) as ctx:
            no_text.feed(_success_result(error_text))
        self.assertNotIn("UND_ERR_INVALID_ARG", str(ctx.exception))
        self.assertNotIn("sk-live-secret", str(ctx.exception))

        # A suppressed partial message with no final event still fails safely.
        unfinished = claude_harness._ClaudeStreamParser()
        unfinished.feed(
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": error_text},
                }
            )
        )
        with self.assertRaises(claude_harness.ClaudeHarnessError) as ctx:
            unfinished.finish()
        self.assertNotIn("UND_ERR_INVALID_ARG", str(ctx.exception))

    def test_result_error_subtypes_permission_denials_and_auth_errors_are_safe(self):
        cases = [
            (
                {
                    "type": "result",
                    "subtype": "error_max_turns",
                    "is_error": True,
                    "errors": ["raw secret turn error"],
                },
                "最大推理轮次上限",
            ),
            (
                {
                    "type": "result",
                    "subtype": "error_max_budget_usd",
                    "is_error": True,
                    "errors": ["raw secret budget error"],
                },
                "预算上限",
            ),
            (
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "errors": ["raw secret execution error"],
                },
                "执行失败",
            ),
            (
                _success_result("", permission_denials=[{"tool_name": "mcp__tvdot__news", "tool_use_id": "raw-secret"}]),
                "只读工具调用被拒绝",
            ),
            (
                _success_result("", errors=["raw secret validation error"]),
                "执行失败",
            ),
            (
                {
                    "type": "error",
                    "error": {"type": "authentication_error", "message": "raw secret auth"},
                },
                "登录",
            ),
            (
                _assistant("msg_auth", [], error="authentication_failed"),
                "登录",
            ),
            (
                _assistant("msg_rate", [], error="rate_limit"),
                "频繁",
            ),
        ]
        for event, expected in cases:
            with self.subTest(event=event):
                parser = claude_harness._ClaudeStreamParser()
                with self.assertRaises(claude_harness.ClaudeHarnessError) as ctx:
                    parser.feed(event)
                message = str(ctx.exception)
                self.assertIn(expected, message)
                self.assertNotIn("raw secret", message)
                self.assertNotIn("raw-secret", message)

    def test_unknown_tool_fails_closed(self):
        parser = claude_harness._ClaudeStreamParser()
        with self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "未授权"):
            parser.feed(
                _assistant(
                    "msg_bad",
                    [
                        {
                            "type": "tool_use",
                            "id": "toolu_bad",
                            "name": "Bash",
                            "input": {"command": "rm -rf /"},
                        }
                    ],
                )
            )

    def test_tool_steps_are_deduplicated_and_never_echo_raw_input(self):
        parser = claude_harness._ClaudeStreamParser()
        out = self._feed_all(
            parser,
            [
                _assistant(
                    "msg_1",
                    [
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "mcp__tvdot__news",
                            "input": {"symbol": "NVDA\n<img src=x>", "days": 999},
                        }
                    ],
                ),
                _assistant(
                    "msg_1",
                    [
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "mcp__tvdot__news",
                            "input": {"symbol": "NVDA\n<img src=x>", "days": 999},
                        }
                    ],
                ),
                _user_result("toolu_1", content="raw tool payload"),
                _user_result("toolu_1", content="raw tool payload"),
                {
                    "type": "tool_progress",
                    "tool_use_id": "toolu_progress",
                    "tool_name": "mcp__tvdot__indicators",
                },
                _user_result("toolu_progress"),
            ],
        )
        self.assertEqual(
            out,
            [
                ("step", "正在调用工具 news..."),
                ("step", "工具 news 已完成。"),
                ("step", "正在调用工具 indicators..."),
                ("step", "工具 indicators 已完成。"),
            ],
        )
        self.assertNotIn("<img", json.dumps(out, ensure_ascii=False))
        self.assertNotIn("raw tool payload", json.dumps(out, ensure_ascii=False))


class McpToolTests(unittest.TestCase):
    def setUp(self):
        self.backend = types.SimpleNamespace(
            us_stock_indicators=Mock(return_value='{"score": 1}'),
            us_stock_analyze=Mock(return_value="## report"),
            us_stock_news=Mock(return_value="## news"),
        )
        self.enterContext(
            patch.object(claude_harness, "_mcp_backend", return_value=self.backend)
        )

    def test_indicators_validates_symbol_period_interval_and_reuses_mcp_function(self):
        result = claude_harness._mcp_indicators(" nvda ", period=" 6MO ", interval="1D")
        self.assertEqual(result, '{"score": 1}')
        self.backend.us_stock_indicators.assert_called_once_with(
            "NVDA", period="6mo", interval="1d"
        )

        bad_symbols = ["", "  ", "NVDA\nMSFT", "../NVDA", "NVDA;rm", "A" * 20, None, 123]
        for symbol in bad_symbols:
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                claude_harness._mcp_indicators(symbol)
        for kwargs in (
            {"period": "max"},
            {"period": "10y"},
            {"interval": "1m"},
            {"interval": "2h"},
            {"period": 123},
            {"interval": None},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                claude_harness._mcp_indicators("NVDA", **kwargs)
        self.assertEqual(self.backend.us_stock_indicators.call_count, 1)

    def test_analyze_forces_charts_off_and_restricts_timeframes(self):
        result = claude_harness._mcp_analyze(" nvda ", " 1D, 1h, 1d ")
        self.assertEqual(result, "## report")
        self.backend.us_stock_analyze.assert_called_once_with(
            "NVDA", timeframes="1d,1h", include_chart=False
        )

        with self.assertRaises(TypeError):
            claude_harness._mcp_analyze("NVDA", include_chart=True)  # type: ignore[call-arg]

        for timeframes in ("", " , ", "1m", "1wk,4h", "1d,1h,1wk,5m", 123, "1d\nNVDA"):
            with self.subTest(timeframes=timeframes), self.assertRaises(ValueError):
                claude_harness._mcp_analyze("NVDA", timeframes)
        with self.assertRaises(ValueError):
            claude_harness._mcp_analyze("NVDA", "1d," * 30)
        self.assertEqual(self.backend.us_stock_analyze.call_count, 1)

    def test_news_bounds_and_reuses_mcp_news(self):
        self.assertEqual(
            claude_harness._mcp_news("nvda", days=30, limit=30), "## news"
        )
        self.backend.us_stock_news.assert_called_once_with(
            "NVDA", days=30, limit=30
        )
        for kwargs in (
            {"days": 0},
            {"days": 31},
            {"days": True},
            {"days": "7"},
            {"days": 1.5},
            {"limit": 0},
            {"limit": 31},
            {"limit": False},
            {"limit": "20"},
            {"limit": None},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                claude_harness._mcp_news("NVDA", **kwargs)
        self.assertEqual(self.backend.us_stock_news.call_count, 1)

    def test_backend_failures_are_sanitized(self):
        cases = [
            (
                "us_stock_indicators",
                lambda: claude_harness._mcp_indicators("NVDA"),
                "指标工具",
            ),
            (
                "us_stock_analyze",
                lambda: claude_harness._mcp_analyze("NVDA"),
                "分析工具",
            ),
            (
                "us_stock_news",
                lambda: claude_harness._mcp_news("NVDA"),
                "新闻工具",
            ),
        ]
        for attr, call, expected in cases:
            with self.subTest(attr=attr):
                mock = getattr(self.backend, attr)
                mock.side_effect = RuntimeError("upstream secret sk-upstream-value")
                try:
                    with self.assertRaises(claude_harness.ClaudeHarnessError) as ctx:
                        call()
                    message = str(ctx.exception)
                    self.assertIn(expected, message)
                    self.assertNotIn("sk-upstream-value", message)
                    self.assertNotIn("upstream", message)
                finally:
                    mock.side_effect = None

    @unittest.skipUnless(find_spec("mcp"), "mcp extra not installed")
    def test_mcp_server_registers_only_three_read_only_tools(self):
        server = claude_harness._build_mcp_server()
        tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
        self.assertEqual(set(tools), {"indicators", "analyze", "news"})
        self.assertEqual(
            set(tools["indicators"].inputSchema["properties"]),
            {"symbol", "period", "interval"},
        )
        self.assertEqual(
            set(tools["analyze"].inputSchema["properties"]),
            {"symbol", "timeframes"},
        )
        self.assertNotIn("include_chart", tools["analyze"].inputSchema["properties"])
        self.assertEqual(
            set(tools["news"].inputSchema["properties"]),
            {"symbol", "days", "limit"},
        )
        for tool in tools.values():
            self.assertIn("只读", tool.description or "")
            self.assertNotIn("us_stock_", tool.name)


class StreamIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("tvdot.harness_check.check_runtime", return_value={"verified": True}))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.record_dir = self.tmp / "records"
        self.record_dir.mkdir()
        self.gateway_calls = []

        @asynccontextmanager
        async def fake_gateway(model):
            self.gateway_calls.append(model)
            yield {
                "ANTHROPIC_BASE_URL": "http://127.0.0.1:4567",
                "ANTHROPIC_AUTH_TOKEN": "gateway-token-value",
            }

        self.fake_gateway = fake_gateway
        self.enterContext(
            patch.object(claude_harness, "_detect_agy_binary", return_value=str(self.tmp / "agy"))
        )
        self.enterContext(
            patch.object(claude_harness, "_mcp_available", return_value=True)
        )
        self.enterContext(
            patch.object(claude_harness, "_gemini_gateway_factory", return_value=fake_gateway)
        )

    def _write_fake_cli(self, name, *, record_path, prefix="", events=None):
        script = self.tmp / name
        lines = [
            f"#!{sys.executable}",
            "import json, os, sys, time, subprocess",
            "from pathlib import Path",
            prefix,
            f"record = Path({str(record_path)!r})",
        ]
        if events is not None:
            lines.extend(
                [
                    "payload = {",
                    '    "argv": sys.argv[1:],',
                    '    "cwd": os.getcwd(),',
                    '    "entries": sorted(os.listdir(".")),',
                    '    "stdin": sys.stdin.read(),',
                    '    "env_keys": sorted(os.environ.keys()),',
                    '    "max_retries": os.environ.get("CLAUDE_CODE_MAX_RETRIES"),',
                    '    "no_color": os.environ.get("NO_COLOR"),',
                    '    "anthropic_base_url": os.environ.get("ANTHROPIC_BASE_URL"),',
                    '    "anthropic_auth_token": os.environ.get("ANTHROPIC_AUTH_TOKEN"),',
                    '    "https_proxy": os.environ.get("HTTPS_PROXY"),',
                    '    "no_proxy": os.environ.get("NO_PROXY"),',
                    '    "disable_nonessential": os.environ.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"),',
                    '    "disable_telemetry": os.environ.get("DISABLE_TELEMETRY"),',
                    "}",
                    "record.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')",
                    f"events = {events!r}",
                    "for event in events:",
                    "    print(json.dumps(event, ensure_ascii=False), flush=True)",
                ]
            )
        script.write_text("\n".join(lines) + "\n", encoding="utf-8")
        script.chmod(0o755)
        return script

    async def _wait_pid_gone(self, pid, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            await asyncio.sleep(0.02)
        return False

    def _secret_env(self):
        return {
            "HOME": str(self.tmp / "home"),
            "PATH": "/usr/bin:/bin",
            "LANG": "zh_CN.UTF-8",
            "CLAUDE_CONFIG_DIR": "/custom/claude-config",
            "HTTPS_PROXY": "http://127.0.0.1:2080",
            "NO_PROXY": "localhost",
            "PYTHONPATH": "/custom/pythonpath",
            "OPENAI_API_KEY": "openai-secret-value",
            "ANTHROPIC_API_KEY": "anthropic-secret-value",
            "ANTHROPIC_AUTH_TOKEN": "parent-anthropic-token",
            "CLAUDE_CODE_OAUTH_TOKEN": "parent-oauth-token",
            "LLM_API_KEY": "llm-secret-value",
            "ALPACA_API_KEY": "alpaca-secret-value",
            "ALPACA_API_SECRET": "alpaca-secret-2",
            "FINNHUB_API_KEY": "finnhub-secret-value",
            "SHUJI_API_KEY": "shuji-secret-value",
            "MCP_AUTH_TOKEN": "mcp-secret-value",
            "GITHUB_TOKEN": "github-secret-value",
            "AWS_SECRET_ACCESS_KEY": "aws-secret-value",
            "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
            "CLAUDECODE": "1",
            "NODE_OPTIONS": "--require /tmp/hook.js",
        }

    async def test_stream_uses_stdin_empty_cwd_sanitized_env_and_cleans_tempdir(self):
        record_path = self.record_dir / "normal.json"
        events = [
            _stream({"type": "message_start", "message": {"id": "msg_1"}}),
            _stream(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "历史延续："},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "看多。"},
                }
            ),
            _stream({"type": "content_block_stop", "index": 0}),
            _assistant("msg_1", [{"type": "text", "text": "历史延续：看多。"}]),
            _success_result("历史延续：看多。"),
        ]
        script = self._write_fake_cli(
            "fake-claude-normal", record_path=record_path, events=events
        )
        with (
            patch.dict(os.environ, self._secret_env(), clear=True),
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
        ):
            items = []
            async with aclosing(claude_harness.stream_claude_harness(PROMPT)) as stream:
                async for item in stream:
                    items.append(item)

        self.assertEqual(items, [("delta", "历史延续："), ("delta", "看多。")])
        self.assertEqual(self.gateway_calls, ["gemini-4-neon-high"])
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["stdin"], PROMPT)
        self.assertEqual(record["argv"][0], "-p")
        self.assertIn("--bare", record["argv"])
        self.assertEqual(record["argv"][record["argv"].index("--model") + 1], "gemini-4-neon-high")
        self.assertIn("--include-partial-messages", record["argv"])
        self.assertNotIn(PROMPT, " ".join(record["argv"]))
        for secret in ("openai-secret-value", "anthropic-secret-value", "parent-anthropic-token", "parent-oauth-token"):
            self.assertNotIn(secret, json.dumps(record))
        self.assertEqual(record["entries"], [])
        cwd_path = Path(record["cwd"])
        self.assertNotEqual(cwd_path, claude_harness._PROJECT_ROOT.resolve())
        self.assertFalse(cwd_path.exists())
        self.assertEqual(record["max_retries"], "0")
        self.assertEqual(record["no_color"], "1")
        self.assertEqual(record["anthropic_base_url"], "http://127.0.0.1:4567")
        self.assertEqual(record["anthropic_auth_token"], "gateway-token-value")
        self.assertIsNone(record["https_proxy"])
        self.assertIsNone(record["no_proxy"])
        self.assertEqual(record["disable_nonessential"], "1")
        self.assertEqual(record["disable_telemetry"], "1")

        env_keys = set(record["env_keys"])
        for forbidden in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "https_proxy",
            "http_proxy",
            "all_proxy",
            "no_proxy",
            "LLM_API_KEY",
            "ALPACA_API_KEY",
            "ALPACA_API_SECRET",
            "FINNHUB_API_KEY",
            "SHUJI_API_KEY",
            "MCP_AUTH_TOKEN",
            "GITHUB_TOKEN",
            "AWS_SECRET_ACCESS_KEY",
            "SSH_AUTH_SOCK",
            "CLAUDECODE",
            "NODE_OPTIONS",
            "PYTHONPATH",
        ):
            self.assertNotIn(forbidden, env_keys)
        for allowed in (
            "HOME", "PATH", "LANG", "CLAUDE_CONFIG_DIR",
            "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_TELEMETRY",
        ):
            self.assertIn(allowed, env_keys)

    async def test_stream_uses_selected_model_and_validates_model_ids(self):
        for model in ("gemini-pro-orchestrator-neon", "claude-opus-5-5-high", "claude-sonnet-5-5-medium"):
            with self.subTest(model=model):
                self.gateway_calls.clear()
                record_path = self.record_dir / f"{model}.json"
                script = self._write_fake_cli(
                    f"fake-claude-{model}", record_path=record_path, events=[_success_result("OK")]
                )
                with (
                    patch.dict(os.environ, self._secret_env(), clear=True),
                    patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
                ):
                    async with aclosing(
                        claude_harness.stream_claude_harness(PROMPT, model=model)
                    ) as stream:
                        items = [item async for item in stream]
                self.assertEqual(items, [("delta", "OK")])
                self.assertEqual(self.gateway_calls, [model])
                record = json.loads(record_path.read_text(encoding="utf-8"))
                self.assertIn("--bare", record["argv"])
                self.assertEqual(record["argv"][record["argv"].index("--model") + 1], model)
                self.assertEqual(record["anthropic_base_url"], "http://127.0.0.1:4567")
                self.assertEqual(record["anthropic_auth_token"], "gateway-token-value")
                env_keys = set(record["env_keys"])
                for forbidden in (
                    "ANTHROPIC_API_KEY",
                    "CLAUDE_CODE_OAUTH_TOKEN",
                    "HTTPS_PROXY",
                    "HTTP_PROXY",
                    "ALL_PROXY",
                    "NO_PROXY",
                ):
                    self.assertNotIn(forbidden, env_keys)

        self.gateway_calls.clear()
        with patch.object(claude_harness, "detect_claude_binary") as detect:
            for bad_model in (
                "claude",
                "opus",
                "sonnet",
                "default",
                "auto",
                "-claude-opus",
                "gemini-",
                "claude-opus-",
                "Gemini-4-Neon-High",
                "gemini-4 neon",
                "claude-opus..5",
                "claude-opus;rm",
                "gemini-" + "a" * 60,
                "../gemini-4",
                "gemini-x\n--evil",
            ):
                with self.subTest(bad_model=bad_model), self.assertRaises(ValueError):
                    async for _ in claude_harness.stream_claude_harness(PROMPT, model=bad_model):
                        pass
            detect.assert_not_called()
        self.assertEqual(self.gateway_calls, [])

    async def test_missing_agy_or_mcp_and_gateway_failures_are_safe(self):
        script = self.tmp / "fake-claude-never"
        script.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
        script.chmod(0o755)
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            patch.object(claude_harness, "_detect_agy_binary", return_value=""),
            self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "Antigravity|agy") as ctx,
        ):
            async for _ in claude_harness.stream_claude_harness(PROMPT):
                pass
        self.assertIn("agy 模型", str(ctx.exception))
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            patch.object(claude_harness, "_mcp_available", return_value=False),
            self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "mcp"),
        ):
            async for _ in claude_harness.stream_claude_harness(PROMPT):
                pass
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            patch.object(
                claude_harness,
                "_gemini_gateway_factory",
                side_effect=ImportError("SECRET-GATEWAY"),
            ),
            self.assertRaises(claude_harness.ClaudeHarnessError) as ctx,
        ):
            async for _ in claude_harness.stream_claude_harness(PROMPT):
                pass
        self.assertIn("网关", str(ctx.exception))
        self.assertIn("agy", str(ctx.exception))
        self.assertNotIn("SECRET-GATEWAY", str(ctx.exception))

        @asynccontextmanager
        async def broken_gateway(model):
            raise RuntimeError("SECRET-TOKEN-123")
            yield {}

        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            patch.object(
                claude_harness, "_gemini_gateway_factory", return_value=broken_gateway
            ),
            self.assertRaises(claude_harness.ClaudeHarnessError) as ctx,
        ):
            async for _ in claude_harness.stream_claude_harness(PROMPT):
                pass
        self.assertIn("agy", str(ctx.exception))
        self.assertNotIn("SECRET-TOKEN-123", str(ctx.exception))
        self.assertEqual(claude_harness._DEFAULT_TIMEOUT_SECONDS, 300.0)

    async def test_stream_error_line_is_safe_end_to_end(self):
        record_path = self.record_dir / "error.json"
        error_text = "API Error: Unable to connect to API (UND_ERR_INVALID_ARG) key=sk-raw-value"
        events = [
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "API "},
                }
            ),
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": error_text[4:]},
                }
            ),
            _assistant(
                "msg_err",
                [{"type": "text", "text": error_text}],
                error="unknown",
            ),
            _success_result(error_text),
        ]
        script = self._write_fake_cli(
            "fake-claude-error", record_path=record_path, events=events
        )
        collected = []
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            self.assertRaises(claude_harness.ClaudeHarnessError) as ctx,
        ):
            async with aclosing(claude_harness.stream_claude_harness(PROMPT)) as stream:
                async for item in stream:
                    collected.append(item)
        self.assertEqual(collected, [])
        message = str(ctx.exception)
        self.assertIn("无法连接或调用 API", message)
        self.assertNotIn("UND_ERR_INVALID_ARG", message)
        self.assertNotIn("sk-raw-value", message)

    async def test_nonzero_exit_does_not_echo_stderr_secret(self):
        script = self.tmp / "fake-claude-exit"
        script.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "sys.stderr.write('fatal failure sk-live-secret-value\\n')\n"
            "sys.stderr.flush()\n"
            "sys.exit(7)\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            self.assertRaises(claude_harness.ClaudeHarnessError) as ctx,
        ):
            async with aclosing(claude_harness.stream_claude_harness(PROMPT)) as stream:
                async for _ in stream:
                    pass
        message = str(ctx.exception)
        self.assertIn("退出码 7", message)
        self.assertNotIn("sk-live-secret-value", message)
        self.assertNotIn("fatal failure", message)

    @unittest.skipUnless(os.name == "posix", "process-group assertion is POSIX-only")
    async def test_disconnect_aclose_reaps_cli_and_its_child(self):
        record_path = self.record_dir / "disconnect.json"
        script = self.tmp / "fake-claude-disconnect"
        first_line = json.dumps(
            _stream(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "第一段"},
                }
            ),
            ensure_ascii=False,
        )
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"Path({str(record_path)!r}).write_text(json.dumps({{'pid': os.getpid(), 'child': child.pid}}), encoding='utf-8')\n"
            f"print({first_line!r}, flush=True)\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        with patch.object(claude_harness, "detect_claude_binary", return_value=str(script)):
            async with aclosing(claude_harness.stream_claude_harness("断开测试")) as stream:
                first = await anext(stream)
                self.assertEqual(first, ("delta", "第一段"))
                pids = json.loads(record_path.read_text(encoding="utf-8"))
        for pid in (pids["pid"], pids["child"]):
            self.assertTrue(await self._wait_pid_gone(pid), f"pid {pid} still alive")

    @unittest.skipUnless(os.name == "posix", "process-group assertion is POSIX-only")
    async def test_timeout_reaps_cli_and_its_child(self):
        record_path = self.record_dir / "timeout.json"
        script = self.tmp / "fake-claude-timeout"
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"Path({str(record_path)!r}).write_text(json.dumps({{'pid': os.getpid(), 'child': child.pid}}), encoding='utf-8')\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=str(script)),
            patch.object(claude_harness, "_DEFAULT_TIMEOUT_SECONDS", 1.0),
            self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "超时") as ctx,
        ):
            async with aclosing(claude_harness.stream_claude_harness("超时测试")) as stream:
                async for _ in stream:
                    pass
        self.assertIn("1 秒", str(ctx.exception))
        pids = json.loads(record_path.read_text(encoding="utf-8"))
        for pid in (pids["pid"], pids["child"]):
            self.assertTrue(await self._wait_pid_gone(pid), f"pid {pid} still alive")

    async def test_empty_prompt_and_missing_binary_are_rejected_safely(self):
        with patch.object(claude_harness, "detect_claude_binary") as detect:
            with self.assertRaisesRegex(ValueError, "不能为空"):
                async for _ in claude_harness.stream_claude_harness("   "):
                    pass
            detect.assert_not_called()
        with (
            patch.object(claude_harness, "detect_claude_binary", return_value=""),
            self.assertRaisesRegex(claude_harness.ClaudeHarnessError, "未检测到 Claude Code CLI"),
        ):
            async for _ in claude_harness.stream_claude_harness(PROMPT):
                pass


if __name__ == "__main__":
    unittest.main()
