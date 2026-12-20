import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tvdot import harness_check as checks
from tvdot.research_workspace import ResearchContext


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_recheck_changes_and_invalidate_after_failure(self):
        first = checks.Runtime("claude", (1,))
        second = checks.Runtime("claude", (2,))
        with (
            patch.object(checks, "_verified", None),
            patch.object(checks, "_lock", asyncio.Lock()),
            patch.object(checks, "_runtime", return_value=first) as runtime,
            patch.object(checks, "_version", AsyncMock(return_value="test")),
            patch.object(checks, "_probe", AsyncMock()) as probe,
        ):
            results = await asyncio.gather(checks.check_runtime(), checks.check_runtime())
            self.assertTrue(all(result["verified"] for result in results))
            probe.assert_awaited_once()
            runtime.return_value = second
            self.assertTrue((await checks.check_runtime())["verified"])
            self.assertEqual(probe.await_count, 2)
            probe.side_effect = RuntimeError("private")
            self.assertFalse((await checks.check_runtime(force=True))["verified"])
            self.assertIsNone(checks._verified)

    async def test_probe_uses_synthetic_predict_round_trip(self):
        async def fake_stream(prompt, *, probe=None, **kwargs):
            self.assertIsNotNone(probe)
            nonce, predict = probe
            first = await predict("claude-opus-5-5-high", prompt)
            self.assertEqual(first["tool"], "mcp__tvdot__indicators")
            second = await predict("claude-opus-5-5-high", f"{prompt}\n{nonce}")
            self.assertEqual(second["tool"], "")
            yield ("delta", second["text"])

        with patch("tvdot.claude_harness.stream_claude_harness", fake_stream):
            await checks._probe()

    def test_research_context_is_opt_in_and_bounded(self):
        self.assertEqual(ResearchContext().instructions(), "")
        context = ResearchContext(mode="risk", preferences="只看周线")
        self.assertIn("只看周线", context.instructions())
        self.assertIn("复盘", context.instructions())
        with self.assertRaises(ValueError):
            ResearchContext(preferences="x" * 1501)
