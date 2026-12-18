import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tvdot.gemini_inference import infer_gemini


class GeminiInferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_stdin_message_isolated_from_command_and_credentials(self):
        decision = {"text": "", "tool": "mcp__tvdot__news", "arguments": '{"symbol":"AMD"}'}
        prompt = "private question\n/another turn"

        async def stream(args, *, cwd, stdin_prompt, env, **kwargs):
            self.assertEqual(list(Path(cwd).iterdir()), [])
            self.assertNotIn(prompt, " ".join(args))
            self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
            self.assertEqual(len(stdin_prompt.splitlines()), 1)
            self.assertTrue(json.loads(stdin_prompt)["message"]["content"].endswith(prompt))
            deny = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
            self.assertTrue({"command(*)", "read_file(*)", "write_file(*)", "mcp(*)"} <= set(deny))
            yield b'{"event":"init"}'
            yield json.dumps({"event": "result", "result": {
                "status": "SUCCESS", "structured_output": decision,
            }}).encode()

        with (
            patch.dict("os.environ", ANTHROPIC_AUTH_TOKEN="test-only"),
            patch("tvdot.gemini_inference.detect_agent_binary", return_value="agy"),
            patch("tvdot.claude_harness._stream_process", stream),
        ):
            self.assertEqual(await infer_gemini("gemini-4-neon-high", prompt), decision)

    async def test_no_other_model_or_flag(self):
        for invalid in ("claude", "--help", "gemini-x --flag", "gemini-"):
            with self.assertRaises(ValueError):
                await infer_gemini(invalid, "test")
