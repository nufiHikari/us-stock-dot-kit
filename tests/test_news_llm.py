"""Unit tests for the multi-model news summarizer and LLM dispatch helpers (no network)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tvdot import news_llm

with patch("dotenv.load_dotenv"):
    from tvdot import web_server


def _item(item_id, *, lang="en", headline=None):
    return {
        "id": item_id,
        "headline": headline or f"Headline {item_id}",
        "summary": f"Summary {item_id}",
        "source": "Reuters",
        "lang": lang,
        "zh_headline": None,
        "zh_summary": None,
        "llm_label": None,
    }


class SummarizeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache_path = self.directory / "news_llm_cache.json"

    async def test_fenced_json_updates_items_and_cache(self):
        items = [_item("n1"), _item("n2")]
        calls = []

        async def complete(system_prompt, messages):
            calls.append((system_prompt, messages))
            payload = [
                {"i": 1, "zh_headline": "英伟达胜预期", "zh_summary": "业绩超预期", "label": "利好"},
                {"i": 2, "zh_headline": "英伟达发布新品", "zh_summary": "推出新芯片", "label": "中性"},
            ]
            return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"

        result = await news_llm.summarize_news(
            items, complete, model_key="deepseek:deepseek-chat", cache_path=self.cache_path
        )
        self.assertEqual(result, {"updated": 2, "cached": 0, "failed": 0, "error": ""})
        self.assertEqual(items[0]["zh_headline"], "英伟达胜预期")
        self.assertEqual(items[0]["zh_summary"], "业绩超预期")
        self.assertEqual(items[0]["llm_label"], "利好")
        self.assertEqual(items[1]["llm_label"], "中性")
        self.assertEqual(len(calls), 1)
        self.assertIn("只输出 JSON", calls[0][0])
        payload = json.loads(calls[0][1][0]["content"])
        self.assertEqual(payload[0]["i"], 1)
        self.assertEqual(payload[0]["headline"], "Headline n1")
        cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertEqual(cache["version"], 1)
        self.assertIn("deepseek:deepseek-chat|n1", cache["entries"])
        self.assertEqual(cache["entries"]["deepseek:deepseek-chat|n1"]["llm_label"], "利好")

    async def test_chinese_items_only_receive_label(self):
        items = [_item("zh1", lang="zh", headline="英伟达发布新品")]

        async def complete(system_prompt, messages):
            return json.dumps(
                [{"i": 1, "zh_headline": "不应写入", "zh_summary": "不应写入", "label": "利好"}],
                ensure_ascii=False,
            )

        result = await news_llm.summarize_news(
            items, complete, model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(result["updated"], 1)
        self.assertIsNone(items[0]["zh_headline"])
        self.assertIsNone(items[0]["zh_summary"])
        self.assertEqual(items[0]["llm_label"], "利好")

    async def test_invalid_json_marks_failed_without_raising(self):
        items = [_item("bad1"), _item("bad2")]

        async def complete(system_prompt, messages):
            return "not json at all"

        result = await news_llm.summarize_news(
            items, complete, model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(result["failed"], 2)
        self.assertEqual(result["updated"], 0)
        self.assertIsNone(items[0]["zh_headline"])
        self.assertFalse(self.cache_path.exists())

    async def test_complete_exception_is_captured(self):
        items = [_item("err1")]

        async def complete(system_prompt, messages):
            raise RuntimeError("llm down")

        result = await news_llm.summarize_news(
            items, complete, model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(result["failed"], 1)
        self.assertIn("llm down", result["error"])

    async def test_cache_hit_skips_complete_and_model_key_isolated(self):
        first_items = [_item("c1"), _item("c2")]
        calls = []

        async def complete(system_prompt, messages):
            calls.append(1)
            return json.dumps(
                [
                    {"i": 1, "zh_headline": "一", "zh_summary": "一", "label": "利好"},
                    {"i": 2, "zh_headline": "二", "zh_summary": "二", "label": "利空"},
                ],
                ensure_ascii=False,
            )

        await news_llm.summarize_news(
            first_items, complete, model_key="model-a", cache_path=self.cache_path
        )
        second_items = [_item("c1"), _item("c2")]
        result = await news_llm.summarize_news(
            second_items, complete, model_key="model-a", cache_path=self.cache_path
        )
        self.assertEqual(result["cached"], 2)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(second_items[0]["zh_headline"], "一")
        third_items = [_item("c1")]
        await news_llm.summarize_news(
            third_items, complete, model_key="model-b", cache_path=self.cache_path
        )
        self.assertEqual(len(calls), 2)

    async def test_expired_entries_are_ignored_and_pruned(self):
        entries = {
            "m|old": {
                "zh_headline": "旧",
                "zh_summary": "旧",
                "llm_label": "利好",
                "created_at": "2020-01-01T00:00:00Z",
            }
        }
        self.cache_path.write_text(
            json.dumps({"version": 1, "entries": entries}, ensure_ascii=False), encoding="utf-8"
        )
        calls = []

        async def complete(system_prompt, messages):
            calls.append(1)
            return json.dumps([{"i": 1, "zh_headline": "新", "zh_summary": "新", "label": "中性"}], ensure_ascii=False)

        items = [_item("fresh")]
        result = await news_llm.summarize_news(
            items, complete, model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(result["cached"], 0)
        self.assertEqual(len(calls), 1)
        cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertNotIn("m|old", cache["entries"])
        self.assertIn("m|fresh", cache["entries"])

    async def test_entry_cap_prunes_oldest_and_writes_atomically(self):
        entries = {}
        for index in range(8):
            entries[f"m|seed{index}"] = {
                "zh_headline": "t",
                "zh_summary": "s",
                "llm_label": "中性",
                "created_at": f"2026-12-0{(index % 8) + 1}T00:00:0{index % 10}Z",
            }
        self.cache_path.write_text(
            json.dumps({"version": 1, "entries": entries}, ensure_ascii=False), encoding="utf-8"
        )

        async def complete(system_prompt, messages):
            return json.dumps([{"i": 1, "zh_headline": "新", "zh_summary": "新", "label": "利好"}], ensure_ascii=False)

        with patch.object(news_llm, "CACHE_MAX_ENTRIES", 5):
            await news_llm.summarize_news(
                [_item("new")], complete, model_key="m", cache_path=self.cache_path
            )
        cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertLessEqual(len(cache["entries"]), 5)
        self.assertIn("m|new", cache["entries"])
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()), ["news_llm_cache.json"])

    async def test_apply_cached_summaries(self):
        async def complete(system_prompt, messages):
            return json.dumps([{"i": 1, "zh_headline": "缓存标题", "zh_summary": "缓存摘要", "label": "利好"}], ensure_ascii=False)

        await news_llm.summarize_news(
            [_item("a1")], complete, model_key="mk", cache_path=self.cache_path
        )
        items = [_item("a1"), _item("missing")]
        applied = news_llm.apply_cached_summaries(items, model_key="mk", cache_path=self.cache_path)
        self.assertEqual(applied, 1)
        self.assertEqual(items[0]["zh_headline"], "缓存标题")
        self.assertIsNone(items[1]["zh_headline"])

    async def test_rag_items_never_read_or_write_llm_cache(self):
        rag = _item("rag1")
        rag["retrieval"] = "rag"
        normal = _item("n1")
        seeded = {
            "version": 1,
            "entries": {
                "m|rag1": {
                    "zh_headline": "旧 RAG 缓存",
                    "zh_summary": "旧",
                    "llm_label": "利空",
                    "created_at": "2026-12-13T00:00:00Z",
                },
                "m|n1": {
                    "zh_headline": "普通缓存",
                    "zh_summary": "普通",
                    "llm_label": "利好",
                    "created_at": "2026-12-13T00:00:00Z",
                },
            },
        }
        self.cache_path.write_text(json.dumps(seeded, ensure_ascii=False), encoding="utf-8")
        before = self.cache_path.read_text(encoding="utf-8")

        applied = news_llm.apply_cached_summaries(
            [rag, normal], model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(applied, 1)
        self.assertIsNone(rag["llm_label"])
        self.assertIsNone(rag["zh_headline"])
        self.assertEqual(normal["zh_headline"], "普通缓存")

        calls = []

        async def complete(system_prompt, messages):
            calls.append(1)
            return json.dumps(
                [{"i": 1, "zh_headline": "手动摘要", "zh_summary": "手动", "label": "利好"}],
                ensure_ascii=False,
            )

        result = await news_llm.summarize_news(
            [rag], complete, model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["cached"], 0)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(calls, [1])
        self.assertEqual(rag["zh_headline"], "手动摘要")
        self.assertEqual(rag["llm_label"], "利好")
        self.assertEqual(self.cache_path.read_text(encoding="utf-8"), before)

    async def test_mixed_batch_caches_only_non_rag_items(self):
        normal = _item("normal1")
        rag = _item("rag2")
        rag["retrieval"] = "rag"
        sent = []

        async def complete(system_prompt, messages):
            sent.extend(json.loads(messages[0]["content"]))
            return json.dumps(
                [
                    {"i": 1, "zh_headline": "普通", "zh_summary": "普通", "label": "利好"},
                    {"i": 2, "zh_headline": "检索", "zh_summary": "检索", "label": "中性"},
                ],
                ensure_ascii=False,
            )

        result = await news_llm.summarize_news(
            [normal, rag], complete, model_key="m", cache_path=self.cache_path
        )
        self.assertEqual(result, {"updated": 2, "cached": 0, "failed": 0, "error": ""})
        self.assertEqual([entry["headline"] for entry in sent], ["Headline normal1", "Headline rag2"])
        cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertIn("m|normal1", cache["entries"])
        self.assertNotIn("m|rag2", cache["entries"])
        self.assertEqual(rag["llm_label"], "中性")


class SettingsTests(unittest.TestCase):
    def test_get_news_llm_settings_clamps_and_reads(self):
        env = {
            "NEWS_LLM_PROVIDER": "DeepSeek",
            "NEWS_LLM_MODEL": "deepseek-chat",
            "NEWS_LLM_API_KEY": "key",
            "NEWS_LLM_BASE_URL": "https://example.com",
            "NEWS_LLM_MAX_ITEMS": "999",
            "NEWS_LLM_SUMMARY": "true",
            "NEWS_SENTIMENT_ENGINE": "LLM",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = news_llm.get_news_llm_settings()
        self.assertEqual(settings["provider"], "deepseek")
        self.assertEqual(settings["max_items"], 100)
        self.assertTrue(settings["summary_enabled"])
        self.assertEqual(settings["sentiment_engine"], "llm")

    def test_get_news_llm_settings_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = news_llm.get_news_llm_settings()
        self.assertEqual(settings["max_items"], 20)
        self.assertFalse(settings["summary_enabled"])


class LlmConfigTests(unittest.TestCase):
    def test_empty_override_equals_base_llm_settings(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(web_server._news_llm_cfg(), web_server._llm_settings())

    def test_override_provider_uses_news_specific_values(self):
        env = {
            "NEWS_LLM_PROVIDER": "deepseek",
            "NEWS_LLM_MODEL": "deepseek-chat",
            "NEWS_LLM_API_KEY": "news-key",
            "NEWS_LLM_BASE_URL": "https://api.deepseek.com/v1",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = web_server._news_llm_cfg()
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(cfg["model"], "deepseek-chat")
        self.assertEqual(cfg["api_key"], "news-key")
        self.assertEqual(cfg["base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(cfg["effort"], "low")
        self.assertFalse(cfg["attach_chart"])

    def test_same_provider_reuses_base_llm_key(self):
        env = {
            "LLM_PROVIDER": "openai",
            "LLM_MODEL": "gpt-4o",
            "LLM_API_KEY": "base-key",
            "NEWS_LLM_PROVIDER": "openai",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = web_server._news_llm_cfg()
        self.assertEqual(cfg["api_key"], "base-key")
        self.assertEqual(cfg["model"], "gpt-4o")


class CompleteTextTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_path_joins_chunks(self):
        prompts = []

        async def fake_stream(binary, prompt, **options):
            prompts.append((binary, prompt, options))
            yield "A"
            yield "B"

        cfg = {"provider": "codex", "resolved_cli_path": "/tmp/codex", "model": "m", "effort": "low"}
        with patch.object(web_server, "stream_codex", fake_stream):
            text = await web_server._llm_complete_text(cfg, "系统提示", [{"role": "user", "content": "问题"}])
        self.assertEqual(text, "AB")
        self.assertIn("系统提示", prompts[0][1])
        self.assertEqual(prompts[0][0], "/tmp/codex")

    async def test_antigravity_path_joins_chunks(self):
        async def fake_stream(binary, prompt, **options):
            yield "X"
            yield "Y"

        cfg = {"provider": "antigravity", "resolved_cli_path": "/tmp/agy", "model": "", "effort": ""}
        with patch.object(web_server, "stream_antigravity", fake_stream):
            text = await web_server._llm_complete_text(cfg, "sys", [{"role": "user", "content": "q"}])
        self.assertEqual(text, "XY")

    async def test_anthropic_path_joins_chunks(self):
        async def fake_stream(cfg, system_prompt, messages):
            yield "claude"
            yield "-ok"

        cfg = {"provider": "anthropic"}
        with patch.object(web_server, "_stream_anthropic_compat", fake_stream):
            text = await web_server._llm_complete_text(cfg, "sys", [{"role": "user", "content": "q"}])
        self.assertEqual(text, "claude-ok")

    async def test_openai_compat_path_joins_chunks(self):
        async def fake_stream(cfg, system_prompt, messages):
            yield "gpt"
            yield "-ok"

        cfg = {"provider": "deepseek"}
        with patch.object(web_server, "_stream_openai_compat", fake_stream):
            text = await web_server._llm_complete_text(cfg, "sys", [{"role": "user", "content": "q"}])
        self.assertEqual(text, "gpt-ok")


if __name__ == "__main__":
    unittest.main()
