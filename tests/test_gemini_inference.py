import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tvdot import gemini_inference
from tvdot.gemini_inference import (
    DEFAULT_HARNESS_MODEL,
    HARNESS_MODEL_MAX_LEN,
    infer_antigravity,
    infer_gemini,
    is_valid_harness_model,
)


class GeminiInferenceTests(unittest.IsolatedAsyncioTestCase):
    def test_aliases_and_generalized_model_validation(self):
        self.assertIs(infer_gemini, infer_antigravity)
        self.assertEqual(DEFAULT_HARNESS_MODEL, "gemini-4-neon-high")
        self.assertEqual(HARNESS_MODEL_MAX_LEN, 64)
        self.assertIn("infer_antigravity", gemini_inference.__all__)
        self.assertIn("infer_gemini", gemini_inference.__all__)

        valid_models = (
            "gemini-4-neon-high",
            "gemini-pro-orchestrator-neon",
            "gemini-2.5-flash",
            "claude-opus-5-5-high",
            "claude-sonnet-5-5-medium",
            "gpt.6-2-sol",
            "a-" + "b" * 62,  # exact 64 chars
        )
        for model in valid_models:
            with self.subTest(valid=model):
                self.assertTrue(is_valid_harness_model(model))

        invalid_models = (
            "",
            "claude",
            "opus",
            "sonnet",
            "default",
            "auto",
            "-gemini-4",
            "--help",
            "gemini-",
            "claude-opus-",
            "gemini-4.",
            "gemini-4_",
            "Gemini-4-Neon-High",
            "Claude-Opus-5-5-High",
            "gemini-x --flag",
            "gemini-4 neon",
            "gemini-x\n--evil",
            "gemini-4-neon-high\n",
            "gemini-bad;rm",
            "../gemini-4",
            "foo/bar-1",
            "gemini-4..5",
            "gemini--4",
            "a-" + "b" * 63,  # 65 chars
            None,
            123,
        )
        for model in invalid_models:
            with self.subTest(invalid=model):
                self.assertFalse(is_valid_harness_model(model))

    async def test_one_stdin_message_isolated_from_command_and_credentials(self):
        decision = {"text": "", "tool": "mcp__tvdot__news", "arguments": '{"symbol":"AMD"}'}
        prompt = "private question\n/another turn"
        seen_models = []

        async def stream(args, *, cwd, stdin_prompt, env, **kwargs):
            seen_models.append(args[args.index("--model") + 1])
            self.assertEqual(list(Path(cwd).iterdir()), [])
            self.assertNotIn(prompt, " ".join(args))
            self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertEqual(len(stdin_prompt.splitlines()), 1)
            self.assertTrue(json.loads(stdin_prompt)["message"]["content"].endswith(prompt))
            deny = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
            self.assertTrue({"command(*)", "read_file(*)", "write_file(*)", "mcp(*)"} <= set(deny))
            yield b'{"event":"init"}'
            yield json.dumps({"event": "result", "result": {
                "status": "SUCCESS", "structured_output": decision,
            }}).encode()

        with (
            patch.dict("os.environ", ANTHROPIC_AUTH_TOKEN="test-only", ANTHROPIC_API_KEY="api-only"),
            patch("tvdot.gemini_inference.detect_agent_binary", return_value="agy"),
            patch("tvdot.claude_harness._stream_process", stream),
        ):
            self.assertEqual(await infer_antigravity("claude-opus-5-5-high", prompt), decision)
            self.assertEqual(await infer_gemini("gemini-4-neon-high", prompt), decision)

        self.assertEqual(seen_models, ["claude-opus-5-5-high", "gemini-4-neon-high"])

    async def test_invalid_model_and_failure_messages(self):
        for invalid in ("claude", "opus", "sonnet", "default", "auto", "--help", "gemini-x --flag", "gemini-", "a-" + "b" * 63):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Invalid Antigravity model"):
                await infer_antigravity(invalid, "test")

        async def failed_stream(*args, **kwargs):
            yield json.dumps({"event": "result", "result": {"status": "FAILURE"}}).encode()

        async def bad_decision_stream(*args, **kwargs):
            yield json.dumps({"event": "result", "result": {"status": "SUCCESS", "structured_output": {"text": 1}}}).encode()

        with patch("tvdot.gemini_inference.detect_agent_binary", return_value="agy"):
            with (
                patch("tvdot.claude_harness._stream_process", failed_stream),
                self.assertRaisesRegex(RuntimeError, "Antigravity inference failed"),
            ):
                await infer_antigravity("claude-sonnet-5-5-medium", "test")
            with (
                patch("tvdot.claude_harness._stream_process", bad_decision_stream),
                self.assertRaisesRegex(ValueError, "Invalid Antigravity decision"),
            ):
                await infer_antigravity("claude-sonnet-5-5-medium", "test")
