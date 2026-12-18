"""Unit tests for the news aggregation core (100% mocked, no network)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import concurrent.futures
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from tvdot import market_data
from tvdot import news as news_mod
from tvdot import shuji as shuji_mod

with patch("dotenv.load_dotenv"):
    from tvdot import web_server


class _FakeResponse:
    def __init__(self, status_code=200, text="", json_data=None, headers=None):
        self.status_code = status_code
        self._text = text
        self._json = json_data
        self.headers = headers or {}

    @property
    def text(self):
        return self._text

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeClient:
    def __init__(self, get_handler=None, post_handler=None):
        self.get_handler = get_handler
        self.post_handler = post_handler
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, headers=None, params=None):
        self.calls.append(("GET", url, headers or {}, params or {}))
        return self.get_handler(url, headers or {}, params or {})

    def post(self, url, headers=None, params=None, data=None, json=None, auth=None):
        self.calls.append(("POST", url, headers or {}, data or {}))
        return self.post_handler(url, headers or {}, data or {})


def _utc_now():
    return datetime.now(timezone.utc)


def _iso(dt=None):
    return (dt or _utc_now()).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _raw_item(**overrides):
    base = {
        "id": "test:1",
        "kind": "news",
        "symbol": "TEST",
        "related": [],
        "headline": "NVIDIA beats estimates",
        "summary": "",
        "url": "https://example.com/a",
        "source": "Reuters",
        "provider": "yahoo",
        "providers": ["yahoo"],
        "published_at": _iso(),
        "image": None,
        "lang": "en",
        "tags": [],
        "sentiment": None,
        "sentiment_label": None,
        "zh_headline": None,
        "zh_summary": None,
        "llm_label": None,
    }
    base.update(overrides)
    return base


class NewsTestCase(unittest.TestCase):
    def setUp(self):
        market_data.clear_ohlcv_cache()
        news_mod._SHORT_NAME_CACHE.clear()
        news_mod._NAME_LOOKUPS.clear()
        news_mod._NAME_MISS_AT.clear()


class YahooAdapterTests(NewsTestCase):
    def test_new_and_old_payload_are_mapped(self):
        now = _utc_now()
        payload = [
            {
                "id": "new-1",
                "content": {
                    "id": "content-1",
                    "title": "NVIDIA beats estimates",
                    "summary": "<p>Strong <b>revenue</b></p>",
                    "pubDate": _iso(now - timedelta(hours=2)),
                    "provider": {"displayName": "Reuters"},
                    "canonicalUrl": {"url": "https://example.com/news/1?utm_source=feed"},
                    "thumbnail": {"originalUrl": "https://example.com/img/1.jpg"},
                    "contentType": "STORY",
                    "relatedTickers": ["AMD", "NVDA"],
                },
            },
            {
                "title": "NVIDIA announces new chip",
                "link": "https://example.com/news/2",
                "publisher": "Benzinga",
                "providerPublishTime": int((now - timedelta(hours=3)).timestamp()),
                "relatedTickers": ["NVDA"],
            },
            {
                "title": "Podcast only",
                "link": "https://example.com/podcast",
                "publisher": "Yahoo Finance",
                "providerPublishTime": int(now.timestamp()),
                "content": {"contentType": "PODCAST", "title": "Podcast only", "pubDate": _iso(now)},
            },
        ]
        fake_ticker = MagicMock()
        fake_ticker.news = payload
        with patch.object(news_mod.yf, "Ticker", return_value=fake_ticker):
            result = news_mod.fetch_news(
                "NVDA", days=7, sources=["yahoo"], refresh=True, with_sentiment=False
            )
        self.assertEqual(result["meta"]["sources"]["yahoo"]["status"], "ok")
        self.assertEqual(len(result["items"]), 2)
        first = result["items"][0]
        self.assertEqual(first["id"], "yahoo:content-1")
        self.assertEqual(first["headline"], "NVIDIA beats estimates")
        self.assertEqual(first["summary"], "Strong revenue")
        self.assertEqual(first["source"], "Reuters")
        self.assertEqual(first["related"], ["AMD"])
        self.assertEqual(first["image"], "https://example.com/img/1.jpg")
        self.assertTrue(first["published_at"].endswith("Z"))
        second = result["items"][1]
        self.assertTrue(second["id"].startswith("yahoo:"))
        self.assertNotEqual(second["id"], "yahoo:content-1")
        self.assertEqual(second["source"], "Benzinga")

    def test_yahoo_dash_conversion(self):
        self.assertEqual(news_mod._yahoo_symbol("BRK.B"), "BRK-B")


class RemovedAlpacaNewsTests(NewsTestCase):
    def test_provider_registration_and_priority_are_removed(self):
        self.assertNotIn("alpaca", news_mod.NEWS_PROVIDERS)
        self.assertNotIn("alpaca", news_mod.PROVIDER_PRIORITY)
        self.assertNotIn("alpaca", news_mod.DEFAULT_SOURCES)
        self.assertFalse(hasattr(news_mod, "_fetch_alpaca"))

    def test_shared_keys_do_not_enter_news_settings(self):
        with patch.dict(
            os.environ,
            {"ALPACA_API_KEY": "key", "ALPACA_API_SECRET": "secret"},
            clear=True,
        ):
            settings = news_mod.get_news_settings()
        self.assertNotIn("alpaca_api_key", settings)
        self.assertNotIn("alpaca_api_secret", settings)

    def test_legacy_sources_with_alpaca_keep_other_choices(self):
        with patch.dict(os.environ, {"NEWS_SOURCES": "yahoo,alpaca,finnhub"}, clear=True):
            self.assertEqual(news_mod.get_news_settings()["sources"], ["yahoo", "finnhub"])
        with patch.dict(os.environ, {"NEWS_SOURCES": "shuji, alpaca"}, clear=True):
            self.assertEqual(news_mod.get_news_settings()["sources"], ["shuji"])

    def test_legacy_only_alpaca_falls_back_to_defaults_without_shuji(self):
        with patch.dict(os.environ, {"NEWS_SOURCES": "alpaca"}, clear=True):
            settings = news_mod.get_news_settings()
        self.assertEqual(settings["sources"], list(news_mod.DEFAULT_SOURCES))
        self.assertNotIn("shuji", settings["sources"])

    def test_explicit_alpaca_source_is_ignored_without_http(self):
        fake = MagicMock()
        with patch.dict(
            os.environ,
            {"ALPACA_API_KEY": "key", "ALPACA_API_SECRET": "secret"},
            clear=True,
        ), patch.object(news_mod.httpx, "Client", fake):
            result = news_mod.fetch_news(
                "NVDA", sources=["alpaca"], refresh=True, with_sentiment=False
            )
        self.assertEqual(result["items"], [])
        self.assertEqual(result["meta"]["sources"], {})
        fake.assert_not_called()


class FinnhubAdapterTests(NewsTestCase):
    def test_mapping_and_query(self):
        now = _utc_now()
        payload = [
            {
                "id": 202,
                "headline": "NVIDIA downgraded",
                "summary": "Weak outlook",
                "source": "Reuters",
                "url": "https://example.com/finnhub/1",
                "image": "https://example.com/f.jpg",
                "datetime": int((now - timedelta(hours=4)).timestamp()),
                "related": "NVDA,AMD",
                "category": "company",
            }
        ]
        fake = _FakeClient(get_handler=lambda *_: _FakeResponse(200, json_data=payload))
        with patch.dict(os.environ, {"FINNHUB_API_KEY": "fh-key"}, clear=True), patch.object(
            news_mod.httpx, "Client", return_value=fake
        ):
            result = news_mod.fetch_news("NVDA", sources=["finnhub"], refresh=True, with_sentiment=False)
        item = result["items"][0]
        self.assertEqual(item["id"], "finnhub:202")
        self.assertEqual(item["related"], ["AMD"])
        self.assertEqual(item["source"], "Reuters")
        call = fake.calls[0]
        self.assertEqual(call[1], "https://finnhub.io/api/v1/company-news")
        self.assertEqual(call[3]["token"], "fh-key")
        self.assertEqual(call[3]["symbol"], "NVDA")


class GoogleAdapterTests(NewsTestCase):
    def _rss(self, title, link, source, published):
        return (
            "<rss><channel><item>"
            f"<title>{title}</title><link>{link}</link>"
            f"<pubDate>{format_datetime(published)}</pubDate>"
            f"<source>{source}</source><guid>{link}-guid</guid>"
            "</item></channel></rss>"
        )

    def test_rss_mapping_and_source_split(self):
        now = _utc_now()
        rss = self._rss("NVIDIA beats estimates - Reuters", "https://example.com/g/1", "Reuters", now)
        fake = _FakeClient(get_handler=lambda *_: _FakeResponse(200, text=rss))
        with patch.object(news_mod, "_company_short_name", return_value="NVIDIA"), patch.object(
            news_mod.httpx, "Client", return_value=fake
        ):
            result = news_mod.fetch_news("NVDA", days=7, sources=["google"], refresh=True, with_sentiment=False)
        item = result["items"][0]
        self.assertEqual(item["headline"], "NVIDIA beats estimates")
        self.assertEqual(item["source"], "Reuters")
        self.assertEqual(item["lang"], "en")
        self.assertEqual(item["provider"], "google")
        self.assertIn("NVIDIA", fake.calls[0][3]["q"])
        self.assertIn("when:7d", fake.calls[0][3]["q"])

    def test_zh_request_adds_second_call(self):
        now = _utc_now()
        en_rss = self._rss("NVIDIA news - Reuters", "https://example.com/g/1", "Reuters", now)
        zh_rss = self._rss("英伟达发布新品 - 新浪财经", "https://example.com/g/2", "新浪财经", now)

        def handler(url, headers, params):
            return _FakeResponse(200, text=zh_rss if params.get("hl") == "zh-CN" else en_rss)

        fake = _FakeClient(get_handler=handler)
        with patch.dict(os.environ, {"NEWS_GOOGLE_ZH": "true"}, clear=True), patch.object(
            news_mod, "_company_short_name", return_value=None
        ), patch.object(news_mod.httpx, "Client", return_value=fake):
            result = news_mod.fetch_news("NVDA", days=7, sources=["google"], refresh=True, with_sentiment=False)
        langs = sorted(item["lang"] for item in result["items"])
        self.assertEqual(langs, ["en", "zh"])
        self.assertEqual(len(fake.calls), 2)

    def test_company_short_name(self):
        with patch.object(news_mod, "get_fundamentals", return_value={"name": "NVIDIA Corporation"}):
            self.assertEqual(news_mod._company_short_name("NVDA"), "NVIDIA")
        with patch.object(news_mod, "get_fundamentals", return_value={"name": "International Business Machines"}):
            self.assertEqual(news_mod._company_short_name("IBM"), "International Business Machines")
        news_mod._SHORT_NAME_CACHE.clear()
        with patch.object(news_mod, "get_fundamentals", return_value={"name": "AAPL"}):
            self.assertIsNone(news_mod._company_short_name("AAPL"))
        news_mod._SHORT_NAME_CACHE.clear()
        with patch.object(news_mod, "get_fundamentals", side_effect=RuntimeError("boom")):
            self.assertIsNone(news_mod._company_short_name("MSFT"))

    def test_company_name_does_not_block_a_slow_lookup(self):
        with (
            patch.object(news_mod, "_company_short_name", side_effect=lambda _: time.sleep(30)),
            patch.object(news_mod, "NAME_LOOKUP_BUDGET_SECONDS", 0.2),
        ):
            started = time.monotonic()
            self.assertIsNone(news_mod._company_name("NVDA"))
            self.assertLess(time.monotonic() - started, 5)

    def test_company_name_miss_is_retried_after_cooldown(self):
        with patch.object(news_mod, "_company_short_name", return_value=None):
            self.assertIsNone(news_mod._company_name("NVDA"))
        with (
            patch.object(news_mod, "_company_short_name", return_value="NVIDIA"),
            patch.object(news_mod, "NAME_RETRY_SECONDS", 0),
        ):
            self.assertEqual(news_mod._company_name("NVDA"), "NVIDIA")


class SecAdapterTests(NewsTestCase):
    def _client(self):
        now = _utc_now()
        tickers = {"0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"}}
        submissions = {
            "filings": {
                "recent": {
                    "form": ["8-K", "10-Q", "S-1"],
                    "filingDate": [
                        (now - timedelta(days=1)).date().isoformat(),
                        (now - timedelta(days=2)).date().isoformat(),
                        (now - timedelta(days=3)).date().isoformat(),
                    ],
                    "acceptanceDateTime": [
                        _iso(now - timedelta(days=1)),
                        _iso(now - timedelta(days=2)),
                        _iso(now - timedelta(days=3)),
                    ],
                    "accessionNumber": ["0001-23-456789", "0001-23-456790", "0001-23-456791"],
                    "primaryDocument": ["doc8k.htm", "doc10q.htm", "docs1.htm"],
                    "primaryDocDescription": ["8-K current report", "Quarterly report", "Registration"],
                    "items": ["2.02,9.01", "", ""],
                }
            }
        }

        def handler(url, headers, params):
            if url.endswith("company_tickers.json"):
                return _FakeResponse(200, json_data=tickers)
            return _FakeResponse(200, json_data=submissions)

        return _FakeClient(get_handler=handler)

    def test_cik_lookup_cache_and_filing_mapping(self):
        fake = self._client()
        env = {"SEC_USER_AGENT": "us-stock-dot-kit test@example.com"}
        with patch.dict(os.environ, env, clear=True), patch.object(news_mod.httpx, "Client", return_value=fake):
            first = news_mod.fetch_news("NVDA", days=7, sources=["sec"], refresh=True, with_sentiment=False)
            second = news_mod.fetch_news("NVDA", days=7, sources=["sec"], refresh=True, with_sentiment=False)
        self.assertEqual(first["meta"]["sources"]["sec"]["status"], "ok")
        self.assertEqual(len(first["items"]), 3)
        filing = [item for item in first["items"] if item["headline"].startswith("8-K")][0]
        self.assertEqual(filing["kind"], "filing")
        self.assertEqual(filing["headline"], "8-K：2.02 业绩发布")
        self.assertEqual(filing["source"], "SEC EDGAR")
        self.assertIn("/Archives/edgar/data/1045810/000123456789/doc8k.htm", filing["url"])
        self.assertIn("tags", filing)
        self.assertIn("filing", filing["tags"])
        ticker_calls = [call for call in fake.calls if call[1].endswith("company_tickers.json")]
        self.assertEqual(len(ticker_calls), 1)
        self.assertEqual(ticker_calls[0][2]["User-Agent"], "us-stock-dot-kit test@example.com")
        self.assertEqual(len(second["items"]), 3)

    def test_default_sec_user_agent_note(self):
        fake = self._client()
        with patch.dict(os.environ, {}, clear=True), patch.object(news_mod.httpx, "Client", return_value=fake):
            result = news_mod.fetch_news("NVDA", days=7, sources=["sec"], refresh=True, with_sentiment=False)
        note = result["meta"]["sources"]["sec"].get("note", "")
        self.assertIn("SEC_USER_AGENT", note)
        self.assertEqual(fake.calls[0][2]["User-Agent"], news_mod.DEFAULT_SEC_USER_AGENT)

    def test_non_us_symbol_skips_sec_without_request(self):
        fake = _FakeClient()
        with patch.object(news_mod.httpx, "Client", return_value=fake):
            result = news_mod.fetch_news("BTC-USD", days=7, sources=["sec"], refresh=True, with_sentiment=False)
        self.assertEqual(result["meta"]["sources"]["sec"]["status"], "skipped")
        self.assertEqual(fake.calls, [])


class DedupeTests(NewsTestCase):
    def test_same_url_with_tracking_params_merges_and_prefers_priority(self):
        now = _utc_now()
        finnhub = _raw_item(
            provider="finnhub", providers=["finnhub"], summary="",
            url="https://www.reuters.com/x?utm_source=finnhub&guccounter=1", published_at=_iso(now),
        )
        yahoo = _raw_item(
            provider="yahoo", providers=["yahoo"], summary="Details", image="https://img/x.jpg",
            url="https://reuters.com/x/", published_at=_iso(now - timedelta(minutes=10)),
            related=["AMD"],
        )
        merged = news_mod._dedupe([yahoo, finnhub])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["provider"], "finnhub")
        self.assertEqual(merged[0]["providers"], ["finnhub", "yahoo"])
        self.assertEqual(merged[0]["summary"], "Details")
        self.assertEqual(merged[0]["image"], "https://img/x.jpg")
        self.assertEqual(merged[0]["related"], ["AMD"])

    def test_title_suffix_and_similarity_merge(self):
        now = _utc_now()
        first = _raw_item(headline="NVIDIA beats quarterly estimates - Reuters", published_at=_iso(now))
        second = _raw_item(
            headline="NVIDIA beats quarterly estimates - Bloomberg",
            provider="google", providers=["google"], url="https://other.com/x",
            published_at=_iso(now - timedelta(hours=2)),
        )
        third = _raw_item(
            headline="NVIDIA beats quarterly estimate",
            provider="finnhub", providers=["finnhub"], url="https://third.com/x",
            published_at=_iso(now - timedelta(hours=3)),
        )
        merged = news_mod._dedupe([first, second, third])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["providers"], ["finnhub", "google", "yahoo"])

    def test_title_similarity_outside_48h_window_does_not_merge(self):
        older = _raw_item(
            headline="NVIDIA beats estimates", url="https://a.com/1",
            published_at=_iso(_utc_now() - timedelta(days=4)),
        )
        newer = _raw_item(
            headline="NVIDIA beats estimates", url="https://b.com/2",
            published_at=_iso(_utc_now()),
        )
        self.assertEqual(len(news_mod._dedupe([older, newer])), 2)

    def test_filings_are_not_deduped_with_news(self):
        now = _iso()
        filing = _raw_item(kind="filing", provider="sec", providers=["sec"], url="https://sec.gov/x")
        article = _raw_item(url="https://sec.gov/x", published_at=now)
        self.assertEqual(len(news_mod._dedupe([filing, article])), 2)

    def test_normalize_url(self):
        self.assertEqual(
            news_mod._normalize_url("https://www.Example.com/a/?utm_source=x&b=2&a=1&guccounter=1#frag"),
            "example.com/a?a=1&b=2",
        )


class ProviderFailureTests(NewsTestCase):
    def test_one_provider_failure_isolated(self):
        now = _utc_now()
        good = _raw_item(id="finnhub:1", provider="finnhub", providers=["finnhub"], published_at=_iso(now))

        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        with patch.dict(news_mod.NEWS_PROVIDERS, {"yahoo": boom, "finnhub": lambda *a, **k: [good]}):
            result = news_mod.fetch_news("ISOL", sources=["yahoo", "finnhub"], refresh=True, with_sentiment=False)
        self.assertEqual(result["meta"]["sources"]["yahoo"]["status"], "error")
        self.assertIn("boom", result["meta"]["sources"]["yahoo"]["error"])
        self.assertEqual(result["meta"]["sources"]["finnhub"]["status"], "ok")
        self.assertEqual(len(result["items"]), 1)

    def test_provider_timeout_marked_error(self):
        def slow(*args, **kwargs):
            time.sleep(0.25)
            return []

        with patch.object(news_mod, "SOURCE_TIMEOUT_SECONDS", 0.05), patch.dict(
            news_mod.NEWS_PROVIDERS, {"yahoo": slow}
        ):
            result = news_mod.fetch_news("SLOW", sources=["yahoo"], refresh=True, with_sentiment=False)
        self.assertEqual(result["meta"]["sources"]["yahoo"]["status"], "error")
        self.assertIn("超时", result["meta"]["sources"]["yahoo"]["error"])


class BlockedSourceTests(NewsTestCase):
    def test_403_is_unavailable_and_not_retried(self):
        fake = _FakeClient(get_handler=lambda *_: _FakeResponse(403, text="forbidden"))
        with patch.dict(os.environ, {"FINNHUB_API_KEY": "k"}, clear=True), patch.object(
            news_mod.httpx, "Client", return_value=fake
        ):
            result = news_mod.fetch_news("BLOCK", sources=["finnhub"], refresh=True, with_sentiment=False)
        meta = result["meta"]["sources"]["finnhub"]
        self.assertEqual(meta["status"], "unavailable")
        self.assertIn("403", meta["error"])
        self.assertEqual(len(fake.calls), 1)

    def test_429_is_unavailable(self):
        fake = _FakeClient(get_handler=lambda *_: _FakeResponse(429, text="too many"))
        with patch.dict(os.environ, {"FINNHUB_API_KEY": "k"}, clear=True), patch.object(
            news_mod.httpx, "Client", return_value=fake
        ):
            result = news_mod.fetch_news("LIMIT", sources=["finnhub"], refresh=True, with_sentiment=False)
        self.assertEqual(result["meta"]["sources"]["finnhub"]["status"], "unavailable")
        self.assertEqual(len(fake.calls), 1)

    def test_cloudflare_html_is_unavailable(self):
        fake = _FakeClient(
            get_handler=lambda *_: _FakeResponse(200, text="<html>Just a moment...</html>")
        )
        with patch.object(news_mod.httpx, "Client", return_value=fake):
            result = news_mod.fetch_news("CF", sources=["google"], refresh=True, with_sentiment=False)
        meta = result["meta"]["sources"]["google"]
        self.assertEqual(meta["status"], "unavailable")
        self.assertIn("验证页", meta["error"])
        self.assertEqual(len(fake.calls), 1)

    def test_check_blocked_markers(self):
        self.assertIsNotNone(news_mod._check_blocked(_FakeResponse(401, text="")))
        self.assertIn("challenges.cloudflare.com", news_mod._check_blocked(
            _FakeResponse(200, text="see challenges.cloudflare.com")
        ))
        self.assertIn("captcha", news_mod._check_blocked(_FakeResponse(200, text="Please solve CAPTCHA")))
        self.assertIsNone(news_mod._check_blocked(_FakeResponse(200, text="ok")))


class MissingKeyTests(NewsTestCase):
    def test_unconfigured_sources_are_skipped_without_http(self):
        fake = MagicMock()
        with patch.dict(os.environ, {}, clear=True), patch.object(news_mod.httpx, "Client", fake):
            result = news_mod.fetch_news(
                "NOKEY", sources=["finnhub"], refresh=True, with_sentiment=False
            )
        self.assertEqual(result["meta"]["sources"]["finnhub"]["status"], "skipped")
        self.assertIn("Finnhub", result["meta"]["sources"]["finnhub"]["error"])
        fake.assert_not_called()


class ShujiProviderTests(NewsTestCase):
    def setUp(self):
        super().setUp()
        shuji_mod.reset_state()
        self.addCleanup(shuji_mod.reset_state)

    def _record(self, rid=1, title="英伟达发布新芯片", *, url=""):
        now = _utc_now().replace(microsecond=0)
        return shuji_mod.ShujiRecord(
            id=rid,
            grp="cn_hk",
            source="财联社",
            title=title,
            summary="",
            url=url,
            published=now,
            first_seen=now,
            lang="zh",
        )

    def test_missing_key_is_skipped_without_network(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            news_mod, "_company_name", return_value=None
        ), patch.object(shuji_mod, "_open_stream", side_effect=AssertionError("no network")):
            result = news_mod.fetch_news("NVDA", sources=["shuji"], refresh=True, with_sentiment=False)
        meta = result["meta"]["sources"]["shuji"]
        self.assertEqual(meta["status"], "skipped")
        self.assertIn("SHUJI_API_KEY", meta["error"])

    def test_url_less_shuji_items_are_kept_but_others_are_not(self):
        now = _utc_now()
        start = now - timedelta(days=1)
        shuji_item = _raw_item(id="shuji:1", provider="shuji", providers=["shuji"], url="", published_at=_iso(now))
        google_item = _raw_item(id="google:1", provider="google", providers=["google"], url="", published_at=_iso(now))
        kept = news_mod._filter_items([shuji_item, google_item], start, now)
        self.assertEqual([item["provider"] for item in kept], ["shuji"])
        bad = dict(shuji_item, url="javascript:alert(1)")
        self.assertEqual(news_mod._filter_items([bad], start, now), [])

    def test_dedupe_keeps_two_url_less_items(self):
        now = _utc_now()
        first = _raw_item(
            id="shuji:1", provider="shuji", providers=["shuji"], url="",
            headline="英伟达发布新芯片", published_at=_iso(now),
        )
        second = _raw_item(
            id="shuji:2", provider="shuji", providers=["shuji"], url="",
            headline="特斯拉上海工厂扩产", published_at=_iso(now),
        )
        self.assertEqual(len(news_mod._dedupe([first, second])), 2)

    def test_meta_note_and_lang(self):
        record = self._record()
        with patch.dict(os.environ, {"SHUJI_API_KEY": "k"}, clear=True), patch.object(
            news_mod, "_company_name", return_value=None
        ), patch.object(shuji_mod, "fetch_items", return_value=[record]), patch.object(
            shuji_mod, "coverage_note", return_value="本地缓冲 9 条"
        ):
            result = news_mod.fetch_news("NVDA", sources=["shuji"], refresh=True, with_sentiment=False)
        meta = result["meta"]["sources"]["shuji"]
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["note"], "本地缓冲 9 条")
        item = result["items"][0]
        self.assertEqual(item["provider"], "shuji")
        self.assertEqual(item["lang"], "zh")
        self.assertEqual(item["url"], "")

    def test_test_news_provider_probes_connection(self):
        with patch.object(
            shuji_mod, "test_connection", return_value={"ok": True, "message": "凭证有效"}
        ) as probe:
            result = news_mod.test_news_provider("shuji", "NVDA")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "凭证有效")
        probe.assert_called_once()

    def test_shuji_returned_alpaca_sourced_item_is_not_filtered(self):
        record = shuji_mod.ShujiRecord(
            id=77,
            grp="cn_hk",
            source="Alpaca",
            title="英伟达与 Alpaca 相关快讯",
            summary="",
            url="",
            published=_utc_now().replace(microsecond=0),
            first_seen=_utc_now().replace(microsecond=0),
            lang="zh",
        )
        with patch.dict(os.environ, {"SHUJI_API_KEY": "k"}, clear=True), patch.object(
            news_mod, "_company_name", return_value=None
        ), patch.object(shuji_mod, "fetch_items", return_value=[record]), patch.object(
            shuji_mod, "coverage_note", return_value=""
        ):
            result = news_mod.fetch_news("NVDA", sources=["shuji"], refresh=True, with_sentiment=False)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["provider"], "shuji")
        self.assertEqual(result["items"][0]["source"], "Alpaca")

    def test_worker_pool_covers_every_enabled_source(self):
        real = concurrent.futures.ThreadPoolExecutor
        captured = {}

        def factory(*args, **kwargs):
            captured.update(kwargs)
            return real(*args, **kwargs)

        providers = {name: (lambda *a, **k: []) for name in ("a", "b", "c", "d", "e", "f")}
        with patch.dict(news_mod.NEWS_PROVIDERS, providers), patch.object(
            news_mod.concurrent.futures, "ThreadPoolExecutor", side_effect=factory
        ):
            news_mod.fetch_news("POOL", sources=list(providers), refresh=True, with_sentiment=False)
        self.assertGreaterEqual(captured.get("max_workers", 0), 6)

    def test_rag_mode_uses_rag_endpoint_without_sse_fallback(self):
        record = self._record()
        env = {"RADAR_API_KEY": "radar-key", "SHUJI_API_KEY": "old-key", "SHUJI_MODE": "rag"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            shuji_mod, "fetch_items", side_effect=AssertionError("no SSE buffer")
        ), patch.object(shuji_mod, "fetch_rag_items", return_value=[record]) as rag:
            result = news_mod.fetch_news(
                "NVDA", days=3, sources=["shuji"], refresh=True, with_sentiment=False
            )
        meta = result["meta"]["sources"]["shuji"]
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["count"], 1)
        self.assertIn("RAG", meta["note"])
        self.assertNotIn("本地缓冲", meta["note"])
        item = result["items"][0]
        self.assertEqual(item["provider"], "shuji")
        self.assertEqual(item["retrieval"], "rag")
        rag.assert_called_once()
        self.assertEqual(rag.call_args.args[3]["radar_api_key"], "radar-key")

    def test_rag_empty_is_ok_while_schema_and_auth_errors_are_distinct(self):
        env = {"RADAR_API_KEY": "k", "SHUJI_MODE": "rag"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            shuji_mod, "fetch_items", side_effect=AssertionError("no SSE")
        ), patch.object(shuji_mod, "fetch_rag_items", return_value=[]):
            empty = news_mod.fetch_news(
                "NVDA", days=3, sources=["shuji"], refresh=True, with_sentiment=False
            )
        meta = empty["meta"]["sources"]["shuji"]
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["count"], 0)
        self.assertIn("0 条", meta["note"])

        with patch.dict(os.environ, env, clear=True), patch.object(
            shuji_mod, "fetch_items", side_effect=AssertionError("no SSE")
        ), patch.object(
            shuji_mod, "fetch_rag_items", side_effect=shuji_mod.ShujiResponseError("results 结构未知")
        ):
            broken = news_mod.fetch_news(
                "NVDA", days=3, sources=["shuji"], refresh=True, with_sentiment=False
            )
        meta = broken["meta"]["sources"]["shuji"]
        self.assertEqual(meta["status"], "error")
        self.assertEqual(meta["count"], 0)
        self.assertIn("结构未知", meta["error"])

        with patch.dict(os.environ, env, clear=True), patch.object(
            shuji_mod, "fetch_items", side_effect=AssertionError("no SSE")
        ), patch.object(
            shuji_mod,
            "fetch_rag_items",
            side_effect=shuji_mod.ShujiAuthError("薯鸡 API Key 无效或已失效，请检查密钥"),
        ):
            auth = news_mod.fetch_news(
                "NVDA", days=3, sources=["shuji"], refresh=True, with_sentiment=False
            )
        meta = auth["meta"]["sources"]["shuji"]
        self.assertEqual(meta["status"], "unavailable")
        self.assertIn("检查密钥", meta["error"])

    def test_rag_bypasses_shuji_and_merged_cache_but_keeps_other_source_cache(self):
        now = _utc_now().replace(microsecond=0)
        yahoo_calls = []

        def yahoo_provider(symbol, start, end, settings):
            yahoo_calls.append(1)
            return [
                _raw_item(
                    id="yahoo:rag-cache",
                    provider="yahoo",
                    providers=["yahoo"],
                    headline="NVIDIA update",
                    published_at=_iso(now),
                )
            ]

        env = {"RADAR_API_KEY": "k", "SHUJI_MODE": "rag"}
        providers = dict(news_mod.NEWS_PROVIDERS, yahoo=yahoo_provider)
        with patch.dict(os.environ, env, clear=True), patch.dict(
            news_mod.NEWS_PROVIDERS, providers
        ), patch.object(shuji_mod, "fetch_rag_items", return_value=[self._record()]) as rag, patch.object(
            shuji_mod, "fetch_items", side_effect=AssertionError("no SSE")
        ):
            first = news_mod.fetch_news(
                "RAGX", days=3, sources=["shuji", "yahoo"], with_sentiment=False
            )
            second = news_mod.fetch_news(
                "RAGX", days=3, sources=["shuji", "yahoo"], with_sentiment=False
            )
        self.assertEqual(len(yahoo_calls), 1)  # 非薯鸡单源缓存保留
        self.assertEqual(rag.call_count, 2)  # RAG 不读缓存
        self.assertFalse(first["meta"]["cached"])
        self.assertFalse(second["meta"]["cached"])
        self.assertEqual(second["meta"]["sources"]["yahoo"]["note"], "缓存")
        self.assertIsNone(news_mod._cache_get(("news", "shuji", "RAGX", 3)))
        self.assertIsNone(news_mod._cache_get(("news", "merged", "RAGX", 3, ("shuji", "yahoo"))))
        cached_result = news_mod._cache_get(("news", "merged-non-rag", "RAGX", 3, ("yahoo",)))
        self.assertEqual([item["provider"] for item in cached_result["items"]], ["yahoo"])
        self.assertNotIn("shuji", cached_result["meta"]["sources"])

    def test_cached_news_items_reads_non_rag_subset_in_mixed_mode(self):
        now = _utc_now().replace(microsecond=0)

        def yahoo_provider(symbol, start, end, settings):
            return [
                _raw_item(
                    id="yahoo:mixed-cache",
                    provider="yahoo",
                    providers=["yahoo"],
                    headline="NVIDIA update",
                    published_at=_iso(now),
                )
            ]

        env = {
            "RADAR_API_KEY": "k",
            "SHUJI_MODE": "rag",
            "NEWS_SOURCES": "shuji,yahoo",
        }
        providers = dict(news_mod.NEWS_PROVIDERS, yahoo=yahoo_provider)
        with patch.dict(os.environ, env, clear=True), patch.dict(
            news_mod.NEWS_PROVIDERS, providers
        ), patch.object(shuji_mod, "fetch_rag_items", return_value=[self._record()]), patch.object(
            shuji_mod, "fetch_items", side_effect=AssertionError("no SSE")
        ):
            news_mod.fetch_news("RAGC", days=7, with_sentiment=False)
            cached = web_server._cached_news_items("RAGC")
        self.assertEqual([item["provider"] for item in cached], ["yahoo"])


class CacheTests(NewsTestCase):
    def test_cache_hit_and_refresh(self):
        now = _utc_now()
        calls = []

        def provider(*args, **kwargs):
            calls.append(1)
            return [_raw_item(id="yahoo:cache", published_at=_iso(now))]

        with patch.dict(news_mod.NEWS_PROVIDERS, {"yahoo": provider}):
            first = news_mod.fetch_news("CACHE", days=3, sources=["yahoo"], with_sentiment=False)
            second = news_mod.fetch_news("CACHE", days=3, sources=["yahoo"], with_sentiment=False)
            self.assertFalse(first["meta"]["cached"])
            self.assertTrue(second["meta"]["cached"])
            self.assertEqual(len(calls), 1)
            third = news_mod.fetch_news("CACHE", days=3, sources=["yahoo"], refresh=True, with_sentiment=False)
            self.assertFalse(third["meta"]["cached"])
            self.assertEqual(len(calls), 2)


class TagTests(NewsTestCase):
    def test_tag_rules(self):
        cases = {
            "earnings": "Company beats EPS and revenue estimates",
            "guidance": "Management raises guidance outlook",
            "analyst": "Analyst upgrade with higher price target",
            "mna": "Company announces acquisition and merger",
            "legal": "Company faces lawsuit and investigation",
            "product": "Company unveils new chip partnership",
            "insider": "Insider sells shares in Form 4 filing",
            "capital": "Board approves dividend and buyback",
        }
        for tag, headline in cases.items():
            with self.subTest(tag=tag):
                self.assertIn(tag, news_mod._tag_item(_raw_item(headline=headline)))
        self.assertIn("filing", news_mod._tag_item(_raw_item(kind="filing", headline="8-K")))


class ProviderTestEndpointTests(NewsTestCase):
    def test_test_news_provider_maps_status(self):
        with patch.object(
            news_mod,
            "fetch_news",
            return_value={"items": [], "meta": {"sources": {"yahoo": {"status": "ok", "count": 3}}}},
        ):
            result = news_mod.test_news_provider("yahoo")
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 3)

    def test_unknown_provider(self):
        self.assertFalse(news_mod.test_news_provider("unknown")["ok"])
        self.assertFalse(news_mod.test_news_provider("alpaca")["ok"])


class FormatMarkdownTests(NewsTestCase):
    def test_markdown_contains_table_disclaimer_and_social(self):
        news_result = {
            "symbol": "NVDA",
            "items": [_raw_item(headline="NVIDIA beats", url="https://example.com/1", tags=["earnings"], sentiment_label="利好")],
        }
        social = {"posts": [{"community": "wallstreetbets", "likes": 10, "comments": 2, "title": "NVDA moon", "url": "https://reddit.com/x"}]}
        sentiment = {"value": 63, "label": "偏乐观", "disclaimer": "情绪指数仅供参考，不计入技术综合评分，不构成投资建议。"}
        text = news_mod.format_news_markdown(news_result, social, sentiment)
        self.assertIn("情绪指数", text)
        self.assertIn("不计入技术综合评分", text)
        self.assertIn("NVIDIA beats", text)
        self.assertIn("Reddit 热帖 Top 5", text)
        self.assertIn("wallstreetbets", text)


def _news_payload(symbol="NVDA", count=3):
    items = [
        _raw_item(
            id=f"yahoo:{index}",
            symbol=symbol,
            headline=[
                "NVIDIA plunges after guidance cut",
                "NVIDIA beats earnings estimates",
                "NVIDIA announces new chip",
            ][index % 3],
            url=f"https://example.com/news/{index}",
            published_at=_iso(_utc_now() - timedelta(hours=index)),
        )
        for index in range(count)
    ]
    return {
        "symbol": symbol,
        "items": items,
        "meta": {
            "fetched_at": _iso(),
            "cached": False,
            "days": 7,
            "limit": 30,
            "sources": {"yahoo": {"status": "ok", "count": count, "error": "", "elapsed_ms": 10}},
        },
    }


def _social_payload(symbol="NVDA", count=3):
    posts = [
        {
            "id": f"reddit:{index}",
            "provider": "reddit",
            "symbol": symbol,
            "title": f"{symbol} discussion {index}",
            "text": "",
            "url": f"https://reddit.com/{index}",
            "author": "user",
            "community": "wallstreetbets",
            "created_at": _iso(_utc_now() - timedelta(hours=index)),
            "likes": 20 - index,
            "comments": 3,
            "reposts": None,
            "upvote_ratio": 0.9,
            "followers": None,
            "cashtags": [symbol],
            "sentiment": 0.2,
            "sentiment_label": "利好",
        }
        for index in range(count)
    ]
    return {
        "symbol": symbol,
        "posts": posts,
        "metrics": {
            "mentions_24h": count,
            "mentions_7d": count,
            "mention_ratio": None,
            "engagement_24h": 30,
            "top_communities": [{"name": "wallstreetbets", "count": count}],
        },
        "meta": {"fetched_at": _iso(), "cached": False, "sources": {"reddit": {"status": "ok", "count": count}}},
    }


class NewsApiTests(unittest.TestCase):
    def setUp(self):
        market_data.clear_ohlcv_cache()
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(web_server, "ENV_PATH", directory / ".env"))
        self.enterContext(patch.object(web_server, "OUTPUTS_DIR", directory))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def test_news_endpoint_calls_fetch_and_validates_symbol(self):
        payload = _news_payload()
        with patch.object(web_server, "fetch_news", return_value=payload) as fetch:
            response = self.client.get(
                "/api/news",
                params={"symbol": "nvda", "days": 3, "limit": 5, "sources": "yahoo,google"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["symbol"], "NVDA")
        fetch.assert_called_once_with("NVDA", 3, 5, ["yahoo", "google"], refresh=False, with_sentiment=True)
        self.assertEqual(self.client.get("/api/news", params={"symbol": "bad symbol!"}).status_code, 422)

    def test_social_endpoint(self):
        payload = _social_payload()
        with patch.object(web_server, "fetch_social", return_value=payload) as fetch:
            response = self.client.get("/api/social", params={"symbol": "nvda", "refresh": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["symbol"], "NVDA")
        fetch.assert_called_once_with("NVDA", refresh=True, limit=50)
        self.assertEqual(self.client.get("/api/social", params={"symbol": ""}).status_code, 422)

    def test_sentiment_endpoint_uses_cached_news_and_social(self):
        with patch.object(web_server, "fetch_news", return_value=_news_payload()), patch.object(
            web_server, "fetch_social", return_value=_social_payload()
        ):
            response = self.client.get("/api/sentiment", params={"symbol": "NVDA"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("sentiment_index", body)
        self.assertNotIn("score", body["sentiment_index"])
        self.assertIn("disclaimer", body["sentiment_index"])
        self.assertEqual(self.client.get("/api/sentiment", params={"symbol": "$$$"}).status_code, 422)

    def test_sentiment_endpoint_uses_cached_llm_labels_for_chinese_items(self):
        zh_items = [
            _raw_item(
                id=f"shuji:{index}",
                symbol="NVDA",
                headline="英伟达财报超预期",
                published_at=_iso(_utc_now() - timedelta(hours=index)),
                lang="zh",
                sentiment=None,
                sentiment_label=None,
            )
            for index in range(3)
        ]
        payload = {"symbol": "NVDA", "items": zh_items, "meta": {"sources": {}}}

        def fake_apply(items, *, model_key, cache_path=None):
            for item in items:
                item["llm_label"] = "利好"
            return len(items)

        env = {
            "NEWS_SENTIMENT_ENGINE": "llm",
            "NEWS_LLM_PROVIDER": "openai",
            "NEWS_LLM_API_KEY": "k",
            "NEWS_LLM_MODEL": "m",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(
            web_server, "fetch_news", return_value=payload
        ), patch.object(
            web_server, "fetch_social", return_value=_social_payload()
        ), patch.object(
            web_server, "apply_cached_summaries", side_effect=fake_apply
        ) as apply_cached:
            body = self.client.get("/api/sentiment", params={"symbol": "NVDA"}).json()
        index = body["sentiment_index"]
        self.assertEqual(index["engine"], "llm")
        self.assertEqual(index["news"]["count"], 3)
        self.assertEqual(index["news"]["bullish"], 3)
        apply_cached.assert_called_once()

    def test_sentiment_endpoint_lexicon_excludes_chinese_items(self):
        zh_items = [
            _raw_item(
                id=f"shuji:{index}",
                symbol="NVDA",
                headline="英伟达财报超预期",
                published_at=_iso(_utc_now() - timedelta(hours=index)),
                lang="zh",
                sentiment=None,
                sentiment_label=None,
            )
            for index in range(3)
        ]
        payload = {"symbol": "NVDA", "items": zh_items, "meta": {"sources": {}}}
        with patch.dict(os.environ, {}, clear=True), patch.object(
            web_server, "fetch_news", return_value=payload
        ), patch.object(
            web_server, "fetch_social", return_value={"symbol": "NVDA", "posts": [], "metrics": {}}
        ):
            body = self.client.get("/api/sentiment", params={"symbol": "NVDA"}).json()
        index = body["sentiment_index"]
        self.assertEqual(index["engine"], "lexicon")
        self.assertEqual(index["news"]["count"], 0)
        self.assertIsNone(index["value"])

    def test_news_endpoint_shows_llm_labels_when_engine_is_llm(self):
        payload = _news_payload()

        def fake_apply(items, *, model_key, cache_path=None):
            items[0]["llm_label"] = "利空"
            return 1

        env = {
            "NEWS_SENTIMENT_ENGINE": "llm",
            "NEWS_LLM_PROVIDER": "openai",
            "NEWS_LLM_API_KEY": "k",
            "NEWS_LLM_MODEL": "m",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(
            web_server, "fetch_news", return_value=payload
        ), patch.object(web_server, "apply_cached_summaries", side_effect=fake_apply):
            body = self.client.get("/api/news", params={"symbol": "NVDA"}).json()
        self.assertEqual(body["items"][0]["sentiment_label"], "利空")
        self.assertEqual(body["items"][0]["sentiment"], -0.6)
        self.assertIsNone(body["items"][1]["sentiment_label"])

    def test_news_endpoint_keeps_lexicon_labels_by_default(self):
        payload = _news_payload()

        def fake_apply(items, *, model_key, cache_path=None):
            items[0]["llm_label"] = "利空"
            return 1

        env = {"NEWS_LLM_PROVIDER": "openai", "NEWS_LLM_API_KEY": "k", "NEWS_LLM_MODEL": "m"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            web_server, "fetch_news", return_value=payload
        ), patch.object(web_server, "apply_cached_summaries", side_effect=fake_apply):
            body = self.client.get("/api/news", params={"symbol": "NVDA"}).json()
        self.assertNotEqual(body["items"][0]["sentiment_label"], "利空")

    def test_news_endpoint_applies_cached_summaries_without_auto_summary(self):
        env = {"NEWS_LLM_PROVIDER": "openai", "NEWS_LLM_API_KEY": "k", "NEWS_LLM_MODEL": "gpt-4o-mini"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            web_server, "fetch_news", return_value=_news_payload()
        ), patch.object(web_server, "apply_cached_summaries", return_value=0) as apply_cached, patch.object(
            web_server, "_schedule_news_summary"
        ) as schedule:
            response = self.client.get("/api/news", params={"symbol": "NVDA"})
        self.assertEqual(response.status_code, 200)
        apply_cached.assert_called_once()
        schedule.assert_not_called()

    def test_config_masks_keys_and_configured_flags(self):
        env = {
            "ALPACA_API_KEY": "shared-key",
            "ALPACA_API_SECRET": "shared-secret",
            "FINNHUB_API_KEY": "abcdef123456",
            "SHUJI_API_KEY": "etr_test_key_abcdefghijklmnopqrstuvwxyz",
            "REDDIT_CLIENT_ID": "reddit-client-id-value",
            "REDDIT_CLIENT_SECRET": "reddit-secret-value",
            "NEWS_LLM_API_KEY": "llm-key-value",
        }
        with patch.dict(os.environ, env, clear=True):
            body = self.client.get("/api/news/config").json()
        self.assertEqual(body["news"]["finnhub_api_key"], "abcd...3456")
        self.assertNotEqual(body["news"]["shuji_api_key"], "etr_test_key_abcdefghijklmnopqrstuvwxyz")
        self.assertEqual(body["news"]["shuji_max_items"], 12)
        self.assertNotIn("alpaca", body["providers"])
        self.assertNotEqual(body["social"]["reddit_client_id"], "reddit-client-id-value")
        self.assertNotEqual(body["llm"]["api_key"], "llm-key-value")
        self.assertTrue(body["providers"]["finnhub"]["configured"])
        self.assertTrue(body["providers"]["shuji"]["configured"])
        self.assertTrue(body["providers"]["reddit"]["configured"])
        self.assertTrue(body["providers"]["yahoo"]["configured"])

    def test_config_post_ignores_removed_alpaca_source(self):
        with patch.object(web_server, "_persist_env_updates") as persist:
            self.client.post(
                "/api/news/config",
                json={"news_sources": "yahoo,alpaca,finnhub"},
            )
        self.assertEqual(persist.call_args.args[0]["NEWS_SOURCES"], "yahoo,finnhub")
        with patch.object(web_server, "_persist_env_updates") as persist:
            self.client.post("/api/news/config", json={"news_sources": "alpaca"})
        updates = persist.call_args.args[0]
        self.assertEqual(updates["NEWS_SOURCES"], ",".join(web_server.DEFAULT_SOURCES))
        self.assertNotIn("shuji", updates["NEWS_SOURCES"])
        with patch.object(web_server, "_persist_env_updates") as persist:
            self.client.post("/api/news/config", json={"news_sources": "shuji"})
        self.assertEqual(persist.call_args.args[0]["NEWS_SOURCES"], "shuji")

    def test_config_post_clear_and_clamp(self):
        with patch.object(web_server, "_persist_env_updates") as persist:
            response = self.client.post(
                "/api/news/config",
                json={
                    "finnhub_api_key": "__clear__",
                    "shuji_api_key": "__clear__",
                    "shuji_max_items": 999,
                    "reddit_client_id": "new-id",
                    "news_default_days": 99,
                    "news_default_limit": 0,
                    "social_sources": "reddit,x",
                    "news_sentiment_engine": "LLM",
                    "news_llm_summary": True,
                },
            )
        self.assertEqual(response.status_code, 200)
        updates = persist.call_args.args[0]
        self.assertEqual(updates["FINNHUB_API_KEY"], "")
        self.assertEqual(updates["SHUJI_API_KEY"], "")
        self.assertEqual(updates["SHUJI_MAX_ITEMS"], "50")
        self.assertEqual(updates["REDDIT_CLIENT_ID"], "new-id")
        self.assertEqual(updates["NEWS_DEFAULT_DAYS"], "30")
        self.assertEqual(updates["NEWS_DEFAULT_LIMIT"], "1")
        self.assertEqual(updates["SOCIAL_SOURCES"], "reddit,x")
        self.assertEqual(updates["NEWS_SENTIMENT_ENGINE"], "llm")
        self.assertEqual(updates["NEWS_LLM_SUMMARY"], "true")
        with patch.object(web_server, "_persist_env_updates") as persist2:
            self.client.post("/api/news/config", json={"finnhub_api_key": ""})
        persist2.assert_not_called()

    def test_shuji_rag_config_mode_and_radar_key(self):
        env = {
            "RADAR_API_KEY": "radar-secret-value-123456",
            "SHUJI_API_KEY": "shuji-secret-value-abcdef",
            "SHUJI_MODE": "RAG",
        }
        with patch.dict(os.environ, env, clear=True):
            body = self.client.get("/api/news/config").json()
        self.assertEqual(body["news"]["shuji_mode"], "rag")
        self.assertEqual(body["providers"]["shuji"]["mode"], "rag")
        self.assertTrue(body["providers"]["shuji"]["configured"])
        self.assertNotEqual(body["news"]["radar_api_key"], "radar-secret-value-123456")
        self.assertNotEqual(body["news"]["shuji_api_key"], "radar-secret-value-123456")
        self.assertNotEqual(body["news"]["shuji_api_key"], "shuji-secret-value-abcdef")
        with patch.object(web_server, "_persist_env_updates") as persist:
            response = self.client.post(
                "/api/news/config",
                json={"radar_api_key": "new-radar-secret", "shuji_mode": "RAG"},
            )
        self.assertEqual(response.status_code, 200)
        updates = persist.call_args.args[0]
        self.assertEqual(updates["RADAR_API_KEY"], "new-radar-secret")
        self.assertEqual(updates["SHUJI_MODE"], "rag")
        with patch.object(web_server, "_persist_env_updates") as persist2:
            self.client.post("/api/news/config", json={"shuji_mode": "unknown"})
        self.assertEqual(persist2.call_args.args[0]["SHUJI_MODE"], "sse")

    def test_news_test_endpoints(self):
        with patch.object(
            web_server, "test_news_provider", return_value={"ok": True, "message": "已获取 3 条", "count": 3}
        ) as provider:
            response = self.client.post("/api/news/test", json={"provider": "yahoo", "symbol": "NVDA"})
        self.assertTrue(response.json()["ok"])
        provider.assert_called_once_with("yahoo", "NVDA")
        with patch.object(
            web_server, "test_social_provider", return_value={"ok": False, "message": "未配置", "count": 0}
        ):
            response = self.client.post("/api/news/test", json={"provider": "reddit"})
        self.assertFalse(response.json()["ok"])
        self.assertEqual(self.client.post("/api/news/test", json={"provider": "unknown"}).status_code, 422)
        self.assertEqual(self.client.post("/api/news/test", json={"provider": "alpaca"}).status_code, 422)

    def test_news_test_llm_probe(self):
        cfg = {"provider": "openai", "api_key": "k", "model": "m", "is_local_agent": False}

        async def fake_summarize(items, complete, *, model_key, max_items, cache_path):
            items[0]["zh_headline"] = "英伟达超预期"
            items[0]["llm_label"] = "利好"
            return {"updated": 1, "cached": 0, "failed": 0, "error": ""}

        with patch.object(web_server, "_news_llm_cfg", return_value=cfg), patch.object(
            web_server, "summarize_news", AsyncMock(side_effect=fake_summarize)
        ):
            response = self.client.post("/api/news/test", json={"provider": "llm", "symbol": "NVDA"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["count"], 1)

    def test_auto_summary_never_blocks_request_with_llm(self):
        env = {
            "NEWS_LLM_SUMMARY": "true",
            "NEWS_LLM_PROVIDER": "openai",
            "NEWS_LLM_API_KEY": "k",
            "NEWS_LLM_MODEL": "gpt-4o-mini",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(
            web_server, "fetch_news", return_value=_news_payload()
        ), patch.object(web_server, "apply_cached_summaries", return_value=0) as apply_cached, patch.object(
            web_server, "_schedule_news_summary"
        ) as schedule, patch.object(web_server, "summarize_news") as summarize:
            response = self.client.get("/api/news", params={"symbol": "NVDA"})
        self.assertEqual(response.status_code, 200)
        apply_cached.assert_called_once()
        schedule.assert_called_once()
        summarize.assert_not_called()

    def test_auto_summary_excludes_rag_items_from_cache_and_schedule(self):
        env = {
            "NEWS_LLM_SUMMARY": "true",
            "NEWS_LLM_PROVIDER": "openai",
            "NEWS_LLM_API_KEY": "k",
            "NEWS_LLM_MODEL": "gpt-4o-mini",
        }
        payload = _news_payload()
        payload["items"][0]["provider"] = "shuji"
        payload["items"][0]["providers"] = ["shuji"]
        payload["items"][0]["retrieval"] = "rag"
        with patch.dict(os.environ, env, clear=True), patch.object(
            web_server, "fetch_news", return_value=payload
        ), patch.object(
            web_server, "apply_cached_summaries", return_value=0
        ) as apply_cached, patch.object(web_server, "_schedule_news_summary") as schedule:
            response = self.client.get("/api/news", params={"symbol": "NVDA"})
        self.assertEqual(response.status_code, 200)
        # 列表里仍有非 RAG 条目时，只把非 RAG 子集交给缓存/后台摘要；这里仅验证 RAG 条目本身不进入
        self.assertEqual(
            [item["id"] for call in apply_cached.call_args_list for item in call.args[0]],
            [item["id"] for item in payload["items"] if item.get("retrieval") != "rag"],
        )
        if schedule.called:
            scheduled_ids = [item["id"] for item in schedule.call_args.args[1]]
            self.assertNotIn(payload["items"][0]["id"], scheduled_ids)

    def test_schedule_news_summary_skips_rag_only_results(self):
        cfg = {"provider": "openai", "api_key": "k", "model": "m", "is_local_agent": False}
        rag_item = _raw_item(id="shuji:rag-only", provider="shuji", providers=["shuji"], retrieval="rag")
        before = dict(web_server._NEWS_SUMMARY_TASKS)
        with patch.object(web_server, "summarize_news") as summarize:
            web_server._schedule_news_summary("NVDA", [rag_item], cfg)
        self.assertEqual(web_server._NEWS_SUMMARY_TASKS, before)
        summarize.assert_not_called()


class CopilotNewsIntentTests(unittest.TestCase):
    def setUp(self):
        market_data.clear_ohlcv_cache()
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(web_server, "ENV_PATH", directory / ".env"))
        self.enterContext(patch.object(web_server, "CHAT_SESSIONS_PATH", directory / "sessions.json"))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def _chat(self):
        return self.client.post(
            "/api/agent/chat",
            json={"message": "NVDA 为什么跌", "symbol": "NVDA", "trading_date": "2026-12-10"},
        )

    def test_news_intent_streams_news_and_sentiment(self):
        with patch.object(web_server, "analyze_symbol", return_value={}), patch.object(
            web_server, "format_analysis_markdown", return_value="规则报告"
        ), patch.object(web_server, "_agent_price_context", return_value={}), patch.object(
            web_server, "_is_llm_ready", return_value=False
        ), patch.object(web_server, "fetch_news", return_value=_news_payload()) as news_fetch, patch.object(
            web_server, "fetch_social", return_value=_social_payload()
        ) as social_fetch:
            response = self._chat()
        self.assertEqual(response.status_code, 200)
        self.assertIn("拉取 NVDA 近 3 日新闻", response.text)
        self.assertIn("NVIDIA plunges after guidance cut", response.text)
        self.assertIn("情绪指数（参考）", response.text)
        news_fetch.assert_called_once_with("NVDA", 3, 12)
        social_fetch.assert_called_once_with("NVDA")

    def test_non_news_question_does_not_fetch_news(self):
        with patch.object(web_server, "analyze_symbol", return_value={}), patch.object(
            web_server, "format_analysis_markdown", return_value="规则报告"
        ), patch.object(web_server, "_agent_price_context", return_value={}), patch.object(
            web_server, "_is_llm_ready", return_value=False
        ), patch.object(web_server, "fetch_news") as news_fetch, patch.object(
            web_server, "fetch_social"
        ) as social_fetch:
            response = self.client.post(
                "/api/agent/chat",
                json={"message": "AAPL 今日怎么看", "symbol": "AAPL", "trading_date": "2026-12-10"},
            )
        self.assertEqual(response.status_code, 200)
        news_fetch.assert_not_called()
        social_fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
