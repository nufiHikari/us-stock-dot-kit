"""Offline unit tests for the 薯鸡 Bot SSE feed adapter (no network)."""

from __future__ import annotations

import ast
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from tvdot import sentiment, shuji

FIXTURE = Path(__file__).parent / "fixtures" / "shuji_events.json"


class _FakeResponse:
    def __init__(self, lines=(), *, status_code=200, content_type="text/event-stream", quiet=True):
        self.lines = list(lines)
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self.quiet = quiet

    def iter_lines(self):
        yield from self.lines
        if self.quiet:
            raise httpx.ReadTimeout("quiet")


class _FakeStream:
    def __init__(self, response):
        self.response = response

    def __enter__(self):
        return self.response

    def __exit__(self, *args):
        return False


def _sse(*events):
    lines = ["retry: 3000", ""]
    for event in events:
        if event.get("id") is not None:
            lines.append(f"id: {event['id']}")
        lines.append("event: news")
        lines.append("data: " + json.dumps(event["data"], ensure_ascii=False))
        lines.append("")
    return lines


def _event(event_id, *, seconds_ago=0, **overrides):
    now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=seconds_ago)
    stamp = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    data = {
        "id": event_id,
        "source_name": "财联社(CLS) 7x24电报API",
        "grp": "cn_hk",
        "title": "英伟达发布新一代芯片",
        "summary": "财联社电，英伟达发布新一代芯片，股价盘后上涨。",
        "url": "https://www.cls.cn/detail/1",
        "published_at": stamp,
        "first_seen_at": stamp,
        "matched_keywords": "",
        "is_chinese": True,
    }
    data.update(overrides)
    return {"id": event_id, "data": data}


class _Clock:
    def __init__(self, start=1000.0):
        self.value = start

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class ShujiTestCase(unittest.TestCase):
    def setUp(self):
        shuji.reset_state()
        self.addCleanup(shuji.reset_state)
        self.clock = _Clock()
        clock_patch = patch.object(shuji, "_monotonic", new=self.clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def stream(self, *responses):
        """Patch the single network seam; returns the recorded Last-Event-ID list."""
        calls = []
        queue = list(responses)

        def fake(api_key, last_event_id, *, read_timeout=shuji.QUIET_TIMEOUT):
            calls.append(last_event_id)
            if not queue:
                raise AssertionError("unexpected stream call")
            return _FakeStream(queue.pop(0))

        patcher = patch.object(shuji, "_open_stream", new=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def seed(self, records, *, cursor=None):
        with shuji._LOCK:
            shuji._STATE.items = OrderedDict((record.id, record) for record in records)
            shuji._STATE.cursor = cursor if cursor is not None else (records[-1].id if records else None)
            shuji._STATE.last_ok = self.clock()

    def record(self, rid, title="英伟达发布", *, hours_ago=1, **kwargs):
        now = datetime.now(timezone.utc)
        published = now - timedelta(hours=hours_ago)
        return shuji.ShujiRecord(
            id=rid,
            grp=kwargs.get("grp", "cn_hk"),
            source="财联社",
            title=title,
            summary=kwargs.get("summary", ""),
            url="",
            published=published,
            first_seen=published,
            lang="zh",
            halt_symbol=kwargs.get("halt_symbol"),
        )

    def settings(self, **overrides):
        value = {"shuji_api_key": "k", "shuji_max_items": 12}
        value.update(overrides)
        return value


class SseParseTests(unittest.TestCase):
    def test_standard_frame(self):
        frames = list(shuji.parse_sse(['id: 7', 'event: news', 'data: {"a":1}', ""]))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].id, 7)
        self.assertEqual(frames[0].event, "news")
        self.assertEqual(frames[0].data, '{"a":1}')

    def test_retry_and_comment_are_ignored(self):
        frames = list(shuji.parse_sse(["retry: 3000", ": heartbeat", "", ": heartbeat", ""]))
        self.assertEqual(frames, [])

    def test_crlf_and_no_space_after_colon(self):
        frames = list(shuji.parse_sse(["id:9\r", "event:news\r", 'data:{"id":9}\r', "\r"]))
        self.assertEqual(frames[0].id, 9)
        self.assertEqual(frames[0].event, "news")
        self.assertEqual(frames[0].data, '{"id":9}')

    def test_multi_line_data_is_joined(self):
        frames = list(shuji.parse_sse(["data: one", "data: two", ""]))
        self.assertEqual(frames[0].data, "one\ntwo")
        self.assertEqual(frames[0].event, "message")

    def test_incomplete_tail_is_dropped(self):
        frames = list(shuji.parse_sse(['id: 1', "event: news", 'data: {"a":1}']))
        self.assertEqual(frames, [])

    def test_bad_id_becomes_none(self):
        frames = list(shuji.parse_sse(["id: abc", "event: news", "data: {}", ""]))
        self.assertIsNone(frames[0].id)


class TimeTests(unittest.TestCase):
    def test_supplier_utc_suffix(self):
        parsed = shuji.parse_utc("2026-12-13 09:55:09 UTC")
        self.assertEqual(parsed, datetime(2026, 12, 13, 9, 55, 9, tzinfo=timezone.utc))

    def test_date_only(self):
        self.assertEqual(shuji.parse_utc("2026-12-13"), datetime(2026, 12, 13, tzinfo=timezone.utc))

    def test_iso_with_offset(self):
        parsed = shuji.parse_utc("2026-12-13T09:55:09+08:00")
        self.assertEqual(parsed, datetime(2026, 12, 13, 1, 55, 9, tzinfo=timezone.utc))

    def test_naive_is_utc(self):
        parsed = shuji.parse_utc("2026-12-13 09:55:09")
        self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_epoch_seconds_and_millis(self):
        expected = datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)
        self.assertEqual(shuji.parse_utc(1_700_000_000), expected)
        self.assertEqual(shuji.parse_utc(str(1_700_000_000)), expected)
        self.assertEqual(shuji.parse_utc("1700000000000"), expected)

    def test_garbage(self):
        for value in ("", None, "yesterday", "---"):
            self.assertIsNone(shuji.parse_utc(value))

    def test_always_aware(self):
        parsed = shuji.parse_utc("2026-12-13")
        self.assertIsNotNone(parsed.tzinfo)
        self.assertLess(parsed, datetime.now(timezone.utc))


class NormalizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.records = {raw["id"]: shuji.normalize_record(raw) for raw in cls.fixture}

    def test_real_samples_clean_up(self):
        self.assertIn("英伟达", self.records[357].title)
        self.assertEqual(self.records[357].summary, "")  # summary repeated the headline
        self.assertEqual(self.records[357].source, "华尔街见闻 全球7x24快讯")
        self.assertTrue(self.records[3989].title.startswith("彭博："))
        self.assertEqual(self.records[4212].title, "国泰海通医药｜当下买什么")
        self.assertIsNone(self.records[41])  # crypto_pred is dropped

    def test_halt_row_becomes_readable(self):
        record = self.records[21]
        self.assertEqual(record.halt_symbol, "PFSA")
        self.assertEqual(record.title, "PFSA 交易暂停（Nasdaq 停牌通告）")
        self.assertIn("11/25/2026", record.summary)
        self.assertEqual(record.lang, "zh")

    def test_old_backfill_is_dropped(self):
        # 2026-11-23 的文章在 11-27 才入库：超过 72h 的回填不当新闻。
        self.assertIsNone(self.records[230])

    def test_placeholder_title_uses_summary(self):
        raw = _event(1, title="1:", summary="1:【ZX机械】量子科技快评|（突发）美国对量子计算技术实施出口管控，国产替代迫切性提升")["data"]
        record = shuji.normalize_record(raw)
        self.assertEqual(record.title, "（突发）美国对量子计算技术实施出口管控，国产替代迫切性提升")

    def test_time_prefixed_title(self):
        raw = _event(
            2,
            title="1:22:14:17【独家】奕境汽车将与宇树科技达成战略合作",
            summary="1:22:14:17【独家】奕境汽车将与宇树科技达成战略合作 财联社电",
        )["data"]
        self.assertEqual(shuji.normalize_record(raw).title, "【独家】奕境汽车将与宇树科技达成战略合作")

    def test_disclaimer_and_html_are_stripped(self):
        raw = _event(
            3,
            title="特斯拉上海工厂扩产",
            summary="<p>特斯拉上海工厂扩产</p> 财联社11月30日电。\t\t免责声明：信息来源于网络。",
        )["data"]
        record = shuji.normalize_record(raw)
        self.assertNotIn("免责声明", record.summary)
        self.assertNotIn("<p>", record.summary)

    def test_missing_time_and_bad_url(self):
        raw = {"id": 4, "grp": "cn_hk", "title": "标题够长", "summary": "", "url": "javascript:alert(1)"}
        self.assertIsNone(shuji.normalize_record(raw))
        raw.update({"published_at": "2026-12-13 09:00:00 UTC", "first_seen_at": "2026-12-13 09:00:00 UTC"})
        record = shuji.normalize_record(raw)
        self.assertEqual(record.url, "")
        self.assertEqual(record.lang, "en")

    def test_future_publish_is_clamped_to_first_seen(self):
        raw = _event(
            5,
            title="特朗普表示将推出新芯片",
            published_at="2026-12-13 12:00:00 UTC",
            first_seen_at="2026-12-13 09:00:00 UTC",
        )["data"]
        self.assertEqual(shuji.normalize_record(raw).published, datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc))

    def test_meaningless_title_is_dropped(self):
        raw = _event(6, title="1:", summary="1:")["data"]
        self.assertIsNone(shuji.normalize_record(raw))


class AliasMatchTests(ShujiTestCase):
    def test_ticker_adjacent_to_cjk(self):
        self.assertEqual(shuji.match_record(self.record(1, "英伟达NVDA财报超预期"), "NVDA"), 2)
        self.assertEqual(shuji.match_record(self.record(1, "NVDAX 不是代码"), "NVDA"), 0)
        self.assertEqual(shuji.match_record(self.record(1, "$NVDA 盘后上涨"), "NVDA"), 2)

    def test_short_code_needs_cashtag(self):
        self.assertEqual(shuji.match_record(self.record(1, "F 车型发布"), "F"), 0)
        self.assertEqual(shuji.match_record(self.record(1, "$F 盘后上涨"), "F"), 2)
        self.assertEqual(shuji.match_record(self.record(1, "AI 会取代分析师吗"), "AI"), 0)

    def test_chinese_alias_scales(self):
        self.assertEqual(shuji.match_record(self.record(1, "英伟达发布新芯片"), "NVDA"), 2)
        self.assertEqual(shuji.match_record(self.record(1, "特斯拉上海工厂扩产"), "TSLA"), 2)

    def test_weak_alias_needs_context(self):
        self.assertEqual(shuji.match_record(self.record(1, "烟台苹果丰收，红富士价格走高"), "AAPL"), 0)
        self.assertEqual(shuji.match_record(self.record(1, "苹果股价盘后上涨 3%"), "AAPL"), 2)

    def test_macro_alias_is_not_reused_for_stocks(self):
        gold = self.record(1, "现货黄金站上 4200 美元，避险需求升温")
        self.assertEqual(shuji.match_record(gold, "GLD"), 2)
        self.assertEqual(shuji.match_record(gold, "AAPL"), 0)

    def test_macro_fed_news_only_for_proxies(self):
        fed = self.record(1, "美联储会议纪要提及英伟达", grp="macro_cb")
        self.assertEqual(shuji.match_record(fed, "NVDA"), 0)

    def test_halt_only_matches_its_symbol(self):
        halt = self.record(1, "PFSA 交易暂停（Nasdaq 停牌通告）", halt_symbol="PFSA")
        self.assertEqual(shuji.match_record(halt, "PFSA"), 2)
        self.assertEqual(shuji.match_record(halt, "AAPL"), 0)

    def test_summary_hit_is_weaker_than_title_hit(self):
        title_hit = self.record(1, "英伟达发布新芯片")
        summary_hit = self.record(1, "半导体板块盘后走强", summary="其中英伟达涨超 4%。")
        self.assertEqual(shuji.match_record(title_hit, "NVDA"), 2)
        self.assertEqual(shuji.match_record(summary_hit, "NVDA"), 1)

    def test_english_company_name(self):
        record = self.record(1, "NVIDIA announces new GPU")
        self.assertEqual(shuji.match_record(record, "NVDA", ["NVIDIA"]), 2)
        self.assertEqual(shuji.match_record(record, "NVDA"), 0)

    def test_roundup_is_not_a_symbol_story(self):
        record = self.record(
            1,
            "美股盘前科技股普涨",
            summary="英伟达、特斯拉、微软、亚马逊、谷歌、台积电、博通、美光、英特尔、超威半导体均涨超 2%。",
        )
        self.assertEqual(shuji.match_record(record, "NVDA"), 1)


class FetchItemsTests(ShujiTestCase):
    def test_no_key_skips_without_network(self):
        end = datetime.now(timezone.utc)
        with self.assertRaises(shuji.ShujiNotConfigured):
            shuji.fetch_items("NVDA", end - timedelta(days=7), end, {"shuji_api_key": ""})

    def test_window_sort_limit_and_roundup(self):
        records = [
            self.record(1, "英伟达发布新芯片", hours_ago=1),
            self.record(2, "半导体板块走强", hours_ago=2, summary="英伟达涨超 4%"),
            self.record(3, "旧闻英伟达", hours_ago=24 * 10),
            self.record(
                4,
                "美股盘前普涨",
                summary="英伟达、特斯拉、微软、亚马逊、谷歌、台积电、博通、美光、英特尔、超威半导体均涨",
            ),
            self.record(5, "苹果股价上涨", hours_ago=3),
        ]
        self.seed(records)
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=7)
        items = shuji.fetch_items("NVDA", start, end, self.settings(shuji_max_items=1))
        self.assertEqual([item.id for item in items], [1])
        items = shuji.fetch_items("NVDA", start, end, self.settings())
        self.assertEqual([item.id for item in items], [1, 2])  # title hit first, roundup dropped

    def test_limit_is_clamped(self):
        records = [self.record(i, f"英伟达消息 {i}", hours_ago=i) for i in range(1, 20)]
        self.seed(records)
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=7)
        self.assertEqual(len(shuji.fetch_items("NVDA", start, end, self.settings(shuji_max_items=500))), 19)
        self.assertEqual(len(shuji.fetch_items("NVDA", start, end, self.settings(shuji_max_items=0))), 1)

    def test_cold_start_probes_then_backfills(self):
        calls = self.stream(
            _FakeResponse(_sse(_event(1050))),
            _FakeResponse(_sse(_event(51, seconds_ago=120), _event(1050))),
        )
        end = datetime.now(timezone.utc)
        items = shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual([item.id for item in items], [1050, 51])
        self.assertEqual(calls, [None, 50])  # max(1050 - 1000, 0)

    def test_warm_pull_resumes_from_cursor(self):
        calls = self.stream(_FakeResponse(_sse(_event(11))))
        self.seed([self.record(10, "英伟达发布")], cursor=10)
        shuji._STATE.last_ok = 0.0
        end = datetime.now(timezone.utc)
        items = shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual({item.id for item in items}, {10, 11})
        self.assertEqual(calls, [10])

    def test_bad_json_is_skipped_and_cursor_still_advances(self):
        lines = ["id: 12", "event: news", "data: not-json", ""]
        self.stream(_FakeResponse(lines))
        self.seed([self.record(11, "英伟达发布")], cursor=11)
        shuji._STATE.last_ok = 0.0
        end = datetime.now(timezone.utc)
        shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual(shuji._STATE.cursor, 12)

    def test_auth_error_cools_down_until_key_changes(self):
        calls = self.stream(
            _FakeResponse([], status_code=401, content_type="application/json"),
            _FakeResponse([], status_code=401, content_type="application/json"),
        )
        end = datetime.now(timezone.utc)
        with self.assertRaises(shuji.ShujiAuthError):
            shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        with self.assertRaises(shuji.ShujiAuthError):
            shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual(calls, [None])  # 冷却期内不再开流
        with self.assertRaises(shuji.ShujiAuthError):
            shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings(shuji_api_key="other"))
        self.assertEqual(len(calls), 2)  # 换 Key 立即解除，再试一次

    def test_429_honours_retry_after(self):
        self.stream(_FakeResponse([], status_code=429, content_type="application/json"))
        end = datetime.now(timezone.utc)
        with patch.object(shuji, "_retry_after", return_value=7):
            with self.assertRaises(shuji.ShujiUnavailable):
                shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertAlmostEqual(shuji._STATE.retry_at, self.clock() + 7)

    def test_5xx_keeps_stale_buffer(self):
        self.seed([self.record(10, "英伟达发布")])
        shuji._STATE.last_ok = self.clock() - 60
        self.stream(_FakeResponse([], status_code=502, content_type="text/html"))
        end = datetime.now(timezone.utc)
        items = shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual([item.id for item in items], [10])
        self.assertIn("502", shuji.coverage_note())

    def test_protocol_400_resets_cursor_and_keeps_stale_buffer(self):
        self.seed([self.record(10, "英伟达发布")], cursor=10)
        shuji._STATE.last_ok = 0.0
        self.stream(_FakeResponse([], status_code=400, content_type="application/json"))
        end = datetime.now(timezone.utc)
        items = shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual([item.id for item in items], [10])
        self.assertIsNone(shuji._STATE.cursor)

    def test_quiet_stream_is_caught_up(self):
        self.stream(_FakeResponse([]))
        self.seed([self.record(10, "英伟达发布")], cursor=10)
        shuji._STATE.last_ok = 0.0
        end = datetime.now(timezone.utc)
        shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
        self.assertEqual(shuji._STATE.cursor, 10)
        self.assertFalse(shuji._STATE.last_partial)

    def test_single_flight_under_concurrency(self):
        calls = []
        entered = threading.Event()

        class SlowResponse(_FakeResponse):
            def iter_lines(self):
                entered.set()
                time.sleep(0.3)
                yield from super().iter_lines()

        def fake(api_key, last_event_id, *, read_timeout=shuji.QUIET_TIMEOUT):
            calls.append(last_event_id)
            return _FakeStream(SlowResponse(_sse(_event(11))))

        self.seed([self.record(10, "英伟达发布")], cursor=10)
        shuji._STATE.last_ok = 0.0
        end = datetime.now(timezone.utc)
        errors = []

        def worker():
            try:
                shuji.fetch_items("NVDA", end - timedelta(days=7), end, self.settings())
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        with patch.object(shuji, "_open_stream", new=fake):
            threads = [threading.Thread(target=worker) for _ in range(5)]
            for thread in threads:
                thread.start()
            entered.wait(1.0)
            for thread in threads:
                thread.join(2.0)
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 1)

    def test_ring_buffer_evicts_oldest(self):
        with shuji._LOCK:
            for index in range(1, shuji.RING_SIZE + 3):
                record = self.record(index, f"英伟达消息 {index}")
                shuji._STATE.items[record.id] = record
            while len(shuji._STATE.items) > shuji.RING_SIZE:
                shuji._STATE.items.popitem(last=False)
        self.assertEqual(len(shuji._STATE.items), shuji.RING_SIZE)
        self.assertNotIn(1, shuji._STATE.items)


class ConnectionTests(ShujiTestCase):
    def test_ok_with_first_frame(self):
        self.stream(_FakeResponse(_sse(_event(9))))
        result = shuji.test_connection({"shuji_api_key": "k"})
        self.assertTrue(result["ok"])
        self.assertIn("9", result["message"])

    def test_ok_without_frame(self):
        self.stream(_FakeResponse([]))
        result = shuji.test_connection({"shuji_api_key": "k"})
        self.assertTrue(result["ok"])
        self.assertIn("暂未收到", result["message"])

    def test_rejects_bad_key(self):
        self.stream(_FakeResponse([], status_code=401, content_type="application/json"))
        result = shuji.test_connection({"shuji_api_key": "k"})
        self.assertFalse(result["ok"])
        self.assertIn("无效", result["message"])

    def test_rejects_html(self):
        self.stream(_FakeResponse([], content_type="text/html"))
        self.assertFalse(shuji.test_connection({"shuji_api_key": "k"})["ok"])

    def test_no_key_makes_no_request(self):
        calls = self.stream()
        result = shuji.test_connection({"shuji_api_key": ""})
        self.assertFalse(result["ok"])
        self.assertEqual(calls, [])


class AliasTableTests(unittest.TestCase):
    def test_aliases_are_sane(self):
        for table in (shuji.STRONG_ALIASES, shuji.WEAK_ALIASES):
            for symbol, aliases in table.items():
                for alias in aliases:
                    self.assertGreaterEqual(len(alias), 2, alias)
                    self.assertTrue(alias.strip())

    def test_no_alias_maps_to_two_companies(self):
        owners: dict[str, set[str]] = {}
        for table in (shuji.STRONG_ALIASES, shuji.WEAK_ALIASES):
            for symbol, aliases in table.items():
                for alias in aliases:
                    owners.setdefault(alias, set()).add(symbol)
        allowed = {frozenset({"GOOGL", "GOOG"})}
        for alias, symbols in owners.items():
            if len(symbols) > 1:
                self.assertIn(frozenset(symbols), allowed, alias)


class NoteTests(ShujiTestCase):
    def test_note_reports_coverage(self):
        records = [self.record(i, "英伟达发布", hours_ago=i) for i in range(1, 4)]
        self.seed(records)
        note = shuji.coverage_note()
        self.assertIn("本地缓冲 3 条", note)
        self.assertIn("覆盖范围", note)

    def test_empty_buffer_note(self):
        self.assertIn("缓冲为空", shuji.coverage_note())


class ArchitectureTests(unittest.TestCase):
    def test_leaf_module_has_no_tvdot_imports(self):
        source = Path(__file__).parent.parent / "tvdot" / "shuji.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("tvdot"), alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertFalse((node.module or "").startswith("tvdot"))

    def test_chinese_items_only_count_with_llm_labels(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        item = {
            "headline": "英伟达发布新一代芯片",
            "summary": "股价盘后上涨 4%。",
            "lang": "zh",
            "published_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        sentiment.annotate_news([item])
        self.assertIsNone(item["sentiment"])
        self.assertIsNone(
            sentiment.build_sentiment_index([item, dict(item), dict(item)], None, engine="lexicon")["value"]
        )
        labelled = dict(item, llm_label="利好", sentiment=None)
        index = sentiment.build_sentiment_index(
            [labelled, dict(labelled), dict(labelled)], None, engine="llm"
        )
        self.assertEqual(index["news"]["count"], 3)
        self.assertEqual(index["news"]["value"], 80)


class _FakeRagResponse:
    def __init__(self, *, status_code=200, body=None, content_type="application/json", headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = {"content-type": content_type, **(headers or {})}
        self.text = (
            ""
            if body is None or isinstance(body, BaseException)
            else json.dumps(body, ensure_ascii=False)
        )

    def json(self):
        if isinstance(self._body, BaseException):
            raise self._body
        return self._body


class _FakeRagClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, headers=None, json=None):
        self.calls.append({"url": url, "headers": headers or {}, "json": json or {}})
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


def _rag_raw(record_id=357, **overrides):
    stamp = "2026-12-13 09:55:09 UTC"
    raw = {
        "id": record_id,
        "source_name": "财联社(CLS) 7x24电报API",
        "grp": "cn_hk",
        "title": "英伟达发布新一代芯片",
        "summary": "财联社电，英伟达发布新一代芯片，股价盘后上涨。",
        "url": "https://www.cls.cn/detail/1",
        "published_at": stamp,
        "first_seen_at": stamp,
        "matched_keywords": "英伟达",
        "is_chinese": True,
    }
    raw.update(overrides)
    return raw


class DesktopProxyTests(unittest.TestCase):
    def test_macos_leaves_network_settings_to_httpx(self):
        with patch.object(shuji.sys, "platform", "darwin"), patch.object(shuji.subprocess, "check_output") as read:
            self.assertIsNone(shuji._desktop_proxy())
            read.assert_not_called()

    def test_manual_https_proxy(self):
        with patch.object(shuji.sys, "platform", "linux"), patch.object(
            shuji, "getproxies_environment", return_value={}
        ), patch.object(shuji.subprocess, "check_output", side_effect=["'manual'", "[]", "'127.0.0.1'", "2080"]):
            self.assertEqual(shuji._desktop_proxy(), "http://127.0.0.1:2080")

    def test_environment_takes_priority(self):
        for proxies in ({"https": "http://localhost:8080"}, {"no": "kano520.com"}):
            with patch.object(shuji, "getproxies_environment", return_value=proxies), patch.object(
                shuji.subprocess, "check_output"
            ) as read:
                self.assertIsNone(shuji._desktop_proxy())
                read.assert_not_called()


class RagSearchTests(ShujiTestCase):
    def test_search_rag_request_shape_and_parse(self):
        response = _FakeRagResponse(body={"results": [_rag_raw()]})
        client = _FakeRagClient(response)
        captured = {}

        def factory(*args, **kwargs):
            captured.update(kwargs)
            return client

        with patch.object(shuji.httpx, "Client", side_effect=factory):
            records = shuji.search_rag(
                "NVDA",
                api_key="secret-radar-key",
                keyword="芯片",
                source="cn_hk",
                hours=72,
                limit=99,
            )
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.id, 357)
        self.assertEqual(record.title, "英伟达发布新一代芯片")
        self.assertEqual(record.source, "财联社 7x24电报")
        self.assertEqual(record.url, "https://www.cls.cn/detail/1")
        self.assertEqual(record.published, datetime(2026, 12, 13, 9, 55, 9, tzinfo=timezone.utc))
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertEqual(call["url"], shuji.BASE_URL + shuji.RAG_PATH)
        self.assertEqual(call["headers"]["Authorization"], "Bearer secret-radar-key")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["json"]["query"], "NVDA")
        self.assertEqual(call["json"]["limit"], 15)
        self.assertEqual(call["json"]["hours"], 72)
        self.assertEqual(call["json"]["keyword"], "芯片")
        self.assertEqual(call["json"]["source"], "cn_hk")
        self.assertFalse(captured.get("follow_redirects"))

    def test_empty_results_is_success_not_error(self):
        with patch.object(shuji, "_post_rag", return_value={"results": []}):
            self.assertEqual(shuji.search_rag("NVDA", api_key="k"), [])

    def test_unknown_structures_raise_response_error(self):
        cases = {
            "not_object": [],
            "missing_results": {},
            "results_not_list": {"results": {}},
            "item_not_object": {"results": ["x"]},
            "unknown_item": {"results": [{"foo": "bar"}]},
            "missing_id": {"results": [{k: v for k, v in _rag_raw().items() if k != "id"}]},
            "bad_id": {"results": [_rag_raw(id="not-an-int")]},
            "missing_time": {"results": [{k: v for k, v in _rag_raw().items() if k not in {"published_at", "first_seen_at"}}]},
            "missing_field": {"results": [{k: v for k, v in _rag_raw().items() if k != "source_name"}]},
            "bad_type": {"results": [_rag_raw(is_chinese="true")]},
            "missing_text": {"results": [_rag_raw(title="", summary="")]},
            "bad_time": {"results": [_rag_raw(published_at="yesterday")]},
        }
        for name, body in cases.items():
            with self.subTest(name=name), patch.object(shuji, "_post_rag", return_value=body):
                with self.assertRaises(shuji.ShujiResponseError):
                    shuji.search_rag("NVDA", api_key="k")

    def test_known_filters_are_skipped_not_treated_as_unknown(self):
        rows = [_rag_raw(published_at=""), dict(_rag_raw(id=358), score=0.9)]
        self.assertEqual([r.id for r in shuji._parse_rag_results({"results": rows})], [358])
        body = {"results": [_rag_raw(id=41, grp="crypto_pred")]}
        with patch.object(shuji, "_post_rag", return_value=body):
            self.assertEqual(shuji.search_rag("NVDA", api_key="k"), [])
        with patch.object(shuji, "_post_rag", return_value={"results": [_rag_raw(), _rag_raw(id=9999, grp="crypto_pred")]}):
            records = shuji.search_rag("NVDA", api_key="k")
        self.assertEqual([record.id for record in records], [357])

    def test_http_status_and_content_type_mapping(self):
        cases = [
            (401, {}, None, "json", shuji.ShujiAuthError),
            (403, {}, None, "json", shuji.ShujiAuthError),
            (429, {"retry-after": "12"}, None, "json", shuji.ShujiUnavailable),
            (400, {}, None, "json", shuji.ShujiProtocolError),
            (502, {}, None, "json", shuji.ShujiUnavailable),
            (302, {}, None, "json", shuji.ShujiUnavailable),
            (200, {}, None, "text/html", shuji.ShujiUnavailable),
            (200, {}, ValueError("bad json"), "application/json", shuji.ShujiResponseError),
        ]
        for status, headers, body, content_type, expected in cases:
            response = _FakeRagResponse(status_code=status, body=body, content_type=content_type, headers=headers)
            client = _FakeRagClient(response)
            with self.subTest(status=status, content_type=content_type), patch.object(
                shuji.httpx, "Client", return_value=client
            ):
                with self.assertRaises(expected) as ctx:
                    shuji.search_rag("NVDA", api_key="secret-radar-key")
                self.assertNotIn("secret-radar-key", str(ctx.exception))
        response = _FakeRagResponse(status_code=429, body=None, content_type="application/json", headers={"retry-after": "12"})
        with patch.object(shuji.httpx, "Client", return_value=_FakeRagClient(response)):
            with self.assertRaises(shuji.ShujiUnavailable) as ctx:
                shuji.search_rag("NVDA", api_key="k")
        self.assertEqual(ctx.exception.retry_after, 12.0)

    def test_auth_status_asks_to_check_key(self):
        response = _FakeRagResponse(status_code=401, body={"detail": "expired"}, content_type="application/json")
        with patch.object(shuji.httpx, "Client", return_value=_FakeRagClient(response)):
            with self.assertRaises(shuji.ShujiAuthError) as ctx:
                shuji.search_rag("NVDA", api_key="k")
        self.assertIn("检查密钥", str(ctx.exception))

    def test_network_error_is_wrapped_without_key(self):
        error = httpx.ConnectTimeout("timed out")
        client = _FakeRagClient(error)
        with patch.object(shuji.httpx, "Client", return_value=client):
            with self.assertRaises(shuji.ShujiUnavailable) as ctx:
                shuji.search_rag("NVDA", api_key="secret-radar-key")
        self.assertIn("ConnectTimeout", str(ctx.exception))
        self.assertNotIn("secret-radar-key", str(ctx.exception))

    def test_empty_query_and_missing_key_do_not_hit_network(self):
        with patch.object(shuji, "_post_rag") as post:
            with self.assertRaises(ValueError):
                shuji.search_rag("  ", api_key="k")
            with self.assertRaises(shuji.ShujiNotConfigured):
                shuji.search_rag("NVDA", api_key="")
        post.assert_not_called()

    def test_fetch_rag_items_uses_hours_and_clamps_limit(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        records = [
            self.record(1, "英伟达最近", hours_ago=1),
            self.record(2, "英伟达更近", hours_ago=0),
            self.record(3, "英伟达超窗", hours_ago=24 * 10),
        ]
        settings = {"radar_api_key": "radar-key", "shuji_api_key": "old-key", "shuji_max_items": 99}
        with patch.object(shuji, "search_rag", return_value=records) as search:
            items = shuji.fetch_rag_items("NVDA", now - timedelta(days=3), now, settings)
        self.assertEqual([record.id for record in items], [2, 1])
        search.assert_called_once()
        args, kwargs = search.call_args
        self.assertEqual(args[0], "NVDA")
        self.assertEqual(kwargs["api_key"], "radar-key")
        self.assertEqual(kwargs["hours"], 72)
        self.assertEqual(kwargs["limit"], 15)

    def test_key_precedence_and_mode_resolution(self):
        self.assertEqual(
            shuji.resolve_api_key({"radar_api_key": "radar", "shuji_api_key": "shuji"}), "radar"
        )
        self.assertEqual(shuji.resolve_api_key({"shuji_api_key": "shuji"}), "shuji")
        self.assertFalse(shuji.is_rag_mode({}))
        self.assertTrue(shuji.is_rag_mode({"shuji_mode": "RAG"}))

    def test_connection_uses_rag_endpoint_in_rag_mode(self):
        settings = {"shuji_api_key": "k", "shuji_mode": "rag"}
        with patch.object(shuji, "search_rag", return_value=[]) as search:
            result = shuji.test_connection(settings)
        self.assertTrue(result["ok"])
        self.assertIn("RAG", result["message"])
        self.assertEqual(search.call_args.kwargs["limit"], 1)
        with patch.object(
            shuji, "search_rag", side_effect=shuji.ShujiAuthError("薯鸡 API Key 无效或已失效，请检查密钥")
        ):
            result = shuji.test_connection(settings)
        self.assertFalse(result["ok"])
        self.assertIn("检查密钥", result["message"])
        with patch.object(shuji, "search_rag", side_effect=shuji.ShujiResponseError("results 结构未知")):
            result = shuji.test_connection(settings)
        self.assertFalse(result["ok"])
        self.assertIn("结构未知", result["message"])


class SubscribeTests(ShujiTestCase):
    def test_first_connect_reconnects_with_last_event_id_and_ignores_heartbeat(self):
        lines = ["retry: 3000", "", ": heartbeat", "", *_sse(_event(11)), ": heartbeat", ""]
        calls = self.stream(
            _FakeResponse(lines, quiet=True),
            _FakeResponse(_sse(_event(12)), quiet=True),
        )
        seen = []
        last = shuji.subscribe(
            "k",
            lambda record: seen.append(record.id),
            max_events=2,
            sleep=lambda _seconds: None,
        )
        self.assertEqual(last, 12)
        self.assertEqual(seen, [11, 12])
        self.assertEqual(calls, [None, 11])  # first has no Last-Event-ID; resumes after 11
        with shuji._LOCK:
            self.assertEqual(len(shuji._STATE.items), 0)
            self.assertIsNone(shuji._STATE.cursor)

    def test_empty_connection_reconnects_without_cursor(self):
        calls = self.stream(
            _FakeResponse([], quiet=True),
            _FakeResponse(_sse(_event(7)), quiet=True),
        )
        seen = []
        last = shuji.subscribe(
            "k", lambda record: seen.append(record.id), max_events=1, sleep=lambda _seconds: None
        )
        self.assertEqual(last, 7)
        self.assertEqual(seen, [7])
        self.assertEqual(calls, [None, None])

    def test_handler_failure_does_not_advance_cursor_and_replays(self):
        calls = self.stream(
            _FakeResponse(_sse(_event(11), _event(12)), quiet=True),
            _FakeResponse(_sse(_event(12)), quiet=True),
        )
        attempts = []
        failed_once = {"done": False}

        def handler(record):
            attempts.append(record.id)
            if record.id == 12 and not failed_once["done"]:
                failed_once["done"] = True
                raise RuntimeError("sink unavailable")

        last = shuji.subscribe(
            "k", handler, max_events=2, sleep=lambda _seconds: None, max_reconnects=2
        )
        self.assertEqual(last, 12)
        self.assertEqual(attempts, [11, 12, 12])
        self.assertEqual(calls, [None, 11])  # 12 was not saved after handler failed

    def test_handler_failure_with_no_reconnect_raises_without_saving_cursor(self):
        calls = self.stream(_FakeResponse(_sse(_event(11)), quiet=True))

        def handler(_record):
            raise RuntimeError("boom")

        with self.assertRaisesRegex(RuntimeError, "boom"):
            shuji.subscribe("k", handler, sleep=lambda _seconds: None, max_reconnects=0)
        self.assertEqual(calls, [None])

    def test_expired_frame_stops_and_asks_to_check_key(self):
        calls = self.stream(_FakeResponse(["event: expired", "data: expired", "", ""], quiet=True))
        with self.assertRaises(shuji.ShujiAuthError) as ctx:
            shuji.subscribe("k", lambda _record: None, sleep=lambda _seconds: None)
        self.assertIn("检查密钥", str(ctx.exception))
        self.assertIn("过期", str(ctx.exception))
        self.assertEqual(calls, [None])

    def test_401_stops_and_asks_to_check_key_without_reconnect(self):
        calls = self.stream(_FakeResponse([], status_code=401, content_type="application/json"))
        with self.assertRaises(shuji.ShujiAuthError) as ctx:
            shuji.subscribe("k", lambda _record: None, sleep=lambda _seconds: None)
        self.assertIn("检查密钥", str(ctx.exception))
        self.assertEqual(calls, [None])

    def test_no_key_makes_no_request(self):
        calls = self.stream()
        with self.assertRaises(shuji.ShujiNotConfigured):
            shuji.subscribe("", lambda _record: None)
        self.assertEqual(calls, [])


class CliSubscribeTests(unittest.TestCase):
    def test_cli_subscribe_invokes_subscriber(self):
        from tvdot import cli

        with patch.object(
            cli, "get_news_settings", return_value={"radar_api_key": "radar-key", "shuji_api_key": ""}
        ), patch.object(shuji, "subscribe") as subscribe:
            code = cli.main(
                ["shuji", "subscribe", "--last-event-id", "5", "--json", "--max-events", "1"]
            )
        self.assertEqual(code, 0)
        subscribe.assert_called_once()
        args, kwargs = subscribe.call_args
        self.assertEqual(args[0], "radar-key")
        self.assertEqual(kwargs["last_event_id"], 5)
        self.assertEqual(kwargs["max_events"], 1)

    def test_cli_subscribe_requires_key(self):
        from tvdot import cli

        with patch.object(cli, "get_news_settings", return_value={"radar_api_key": "", "shuji_api_key": ""}), patch.object(
            shuji, "subscribe"
        ) as subscribe:
            code = cli.main(["shuji", "subscribe"])
        self.assertEqual(code, 1)
        subscribe.assert_not_called()

