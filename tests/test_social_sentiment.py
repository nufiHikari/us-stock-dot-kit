"""Unit tests for the independent sentiment index and Reddit social layer (fully mocked)."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

from tvdot import market_data
from tvdot import sentiment as sentiment_mod
from tvdot import social as social_mod
from tvdot.indicators import compute_signal_summary

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _news(headline, *, hours_ago=1, kind="news", lang="en", sentiment=None, llm_label=None):
    return {
        "id": f"test:{headline}",
        "kind": kind,
        "lang": lang,
        "headline": headline,
        "summary": "",
        "published_at": _iso(_now() - timedelta(hours=hours_ago)),
        "sentiment": sentiment,
        "sentiment_label": sentiment_mod.label_for(sentiment),
        "llm_label": llm_label,
    }


def _post(title, *, hours_ago=1, likes=10, comments=2):
    return {
        "id": f"post:{title}",
        "title": title,
        "text": "",
        "created_at": _iso(_now() - timedelta(hours=hours_ago)),
        "likes": likes,
        "comments": comments,
        "sentiment": None,
        "sentiment_label": None,
    }


class _FakeResponse:
    def __init__(self, status_code=200, text="", json_data=None):
        self.status_code = status_code
        self._text = text
        self._json = json_data

    @property
    def text(self):
        return self._text

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeRedditClient:
    def __init__(self, post_handler=None, get_handler=None):
        self.post_handler = post_handler or (lambda *_: _FakeResponse(200, json_data={}))
        self.get_handler = get_handler or (lambda *_: _FakeResponse(200, json_data={"data": {"children": []}}))
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, headers=None, data=None, auth=None):
        self.calls.append(("POST", url, headers or {}, data or {}, auth))
        return self.post_handler(url, headers or {}, data or {})

    def get(self, url, headers=None, params=None):
        self.calls.append(("GET", url, headers or {}, params or {}))
        return self.get_handler(url, headers or {}, params or {})


def _child(
    post_id,
    title,
    *,
    score=10,
    comments=3,
    hours_ago=1,
    subreddit="wallstreetbets",
    author="someone",
    selftext="",
    over_18=False,
    stickied=False,
):
    return {
        "data": {
            "id": post_id,
            "title": title,
            "selftext": selftext,
            "author": author,
            "subreddit": subreddit,
            "created_utc": (_now() - timedelta(hours=hours_ago)).timestamp(),
            "score": score,
            "num_comments": comments,
            "upvote_ratio": 0.87,
            "permalink": f"/r/{subreddit}/comments/{post_id}/x/",
            "url": f"https://example.com/{post_id}",
            "over_18": over_18,
            "stickied": stickied,
        }
    }


def _reddit_payload(children):
    return {"data": {"children": children}}


def _ohlcv(rows=260):
    index = pd.date_range("2024-01-01", periods=rows, freq="B")
    close = [100 + i * 0.15 + (i % 9) for i in range(rows)]
    return pd.DataFrame(
        {
            "Open": [value - 0.4 for value in close],
            "High": [value + 1.0 for value in close],
            "Low": [value - 1.0 for value in close],
            "Close": close,
            "Volume": [1_000_000 + i * 500 for i in range(rows)],
        },
        index=index,
    )


class LexiconTests(unittest.TestCase):
    def test_positive_negative_and_neutral(self):
        self.assertGreater(sentiment_mod.score_text("Strong growth and record profit"), 0)
        self.assertLess(sentiment_mod.score_text("Weak results and a lawsuit"), 0)
        self.assertEqual(sentiment_mod.score_text("The company issued a statement"), 0.0)

    def test_negation_flips_sentiment(self):
        self.assertLess(sentiment_mod.score_text("not strong growth"), 0)
        self.assertLess(sentiment_mod.score_text("no profit gains"), 0)
        self.assertLess(sentiment_mod.score_text("fails to beat estimates"), 0)

    def test_non_english_returns_none(self):
        self.assertIsNone(sentiment_mod.score_text("英伟达业绩大涨"))
        self.assertIsNone(sentiment_mod.score_text(""))
        self.assertIsNone(sentiment_mod.score_text("12345 !!!"))

    def test_label_thresholds(self):
        self.assertEqual(sentiment_mod.label_for(0.15), "利好")
        self.assertEqual(sentiment_mod.label_for(-0.15), "利空")
        self.assertEqual(sentiment_mod.label_for(0.149), "中性")
        self.assertIsNone(sentiment_mod.label_for(None))

    def test_annotate_news_and_social(self):
        news = [
            _news("Strong growth and record profit"),
            _news("Weak results and lawsuit"),
            _news("英伟达业绩大涨", lang="zh"),
        ]
        sentiment_mod.annotate_news(news)
        self.assertEqual(news[0]["sentiment_label"], "利好")
        self.assertEqual(news[1]["sentiment_label"], "利空")
        self.assertIsNone(news[2]["sentiment"])
        posts = [_post("NVDA to the moon"), _post("puts and bagholders")]
        sentiment_mod.annotate_social(posts)
        self.assertGreater(posts[0]["sentiment"], 0)
        self.assertLess(posts[1]["sentiment"], 0)

    def test_headline_weighted_more_than_summary(self):
        headline_only = _news("strong")
        summary_only = _news("neutral headline")
        summary_only["summary"] = "strong"
        sentiment_mod.annotate_news([headline_only, summary_only])
        self.assertGreater(headline_only["sentiment"], summary_only["sentiment"])


class SentimentIndexTests(unittest.TestCase):
    def test_insufficient_sample(self):
        result = sentiment_mod.build_sentiment_index(
            [_news("strong"), _news("record profit")], [], None
        )
        self.assertIsNone(result["value"])
        self.assertEqual(result["label"], "样本不足")
        self.assertIsNone(result["news"]["value"])
        self.assertEqual(result["news"]["label"], "样本不足")
        self.assertEqual(result["news"]["count"], 2)

    def test_news_and_social_are_combined(self):
        news = [_news("strong growth"), _news("record profit"), _news("bullish upgrade")]
        posts = [
            _post("weak miss and lawsuit", likes=100, comments=50),
            _post("downgrade and loss", likes=80, comments=20),
            _post("bearish decline", likes=60, comments=10),
        ]
        result = sentiment_mod.build_sentiment_index(
            news, posts, {"mention_ratio": 1.8}
        )
        self.assertGreater(result["news"]["value"], 50)
        self.assertLess(result["social"]["value"], 50)
        self.assertTrue(result["social"]["value"] < result["value"] < result["news"]["value"])
        self.assertEqual(result["social"]["mention_ratio"], 1.8)
        self.assertEqual(result["news"]["bullish"], 3)

    def test_filings_are_excluded(self):
        filings = [_news("strong record profit", kind="filing") for _ in range(3)]
        result = sentiment_mod.build_sentiment_index(filings, [], None)
        self.assertIsNone(result["news"]["value"])
        self.assertEqual(result["news"]["count"], 0)

    def test_time_decay_puts_more_weight_on_recent_news(self):
        old_positive = [_news("strong record profit", hours_ago=60) for _ in range(3)]
        recent_negative = [_news("weak miss lawsuit", hours_ago=0) for _ in range(3)]
        result = sentiment_mod.build_sentiment_index(old_positive + recent_negative, [], None)
        self.assertLess(result["news"]["value"], 50)

    def test_outside_window_is_ignored(self):
        result = sentiment_mod.build_sentiment_index(
            [_news("strong", hours_ago=100) for _ in range(5)], [], None, window_hours=72
        )
        self.assertIsNone(result["news"]["value"])
        self.assertEqual(result["news"]["count"], 0)

    def test_llm_engine_uses_labels_and_falls_back_to_lexicon(self):
        items = [
            _news("neutral text", llm_label="利好"),
            _news("neutral text", llm_label="利好"),
            _news("strong growth", sentiment=0.9),
        ]
        result = sentiment_mod.build_sentiment_index(items, [], None, engine="llm")
        self.assertEqual(result["engine"], "llm")
        self.assertGreater(result["news"]["value"], 50)
        self.assertEqual(result["news"]["count"], 3)

    def test_lexicon_engine_ignores_llm_labels(self):
        items = [_news("neutral text", llm_label="利空") for _ in range(3)]
        result = sentiment_mod.build_sentiment_index(items, [], None, engine="lexicon")
        self.assertEqual(result["news"]["value"], 50)
        self.assertEqual(result["engine"], "lexicon")

    def test_apply_llm_labels_aligns_displayed_fields(self):
        items = [
            _news("neutral text", sentiment=0.0, llm_label="利好"),
            _news("neutral text", sentiment=0.0, llm_label="胡编"),
            _news("neutral text", sentiment=0.0),
        ]
        self.assertEqual(sentiment_mod.apply_llm_labels(items), 1)
        self.assertEqual(items[0]["sentiment_label"], "利好")
        self.assertEqual(items[0]["sentiment"], 0.6)
        self.assertEqual(items[1]["sentiment_label"], "中性")
        self.assertEqual(items[2]["sentiment_label"], "中性")

    def test_no_score_key_anywhere(self):
        result = sentiment_mod.build_sentiment_index(
            [_news("strong")], [_post("moon")], None
        )

        def walk(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    self.assertNotEqual(key, "score")
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(result)

    def test_disclaimer_present(self):
        result = sentiment_mod.build_sentiment_index([], [], None)
        self.assertIn("不计入技术综合评分", result["disclaimer"])
        self.assertEqual(result["window_hours"], 72)


class RedditTests(unittest.TestCase):
    def setUp(self):
        market_data.clear_ohlcv_cache()
        social_mod._TOKEN_CACHE.clear()

    def _client(self, children):
        def get_handler(url, headers, params):
            return _FakeResponse(200, json_data=_reddit_payload(children))

        return _FakeRedditClient(
            post_handler=lambda *_: _FakeResponse(
                200, json_data={"access_token": "tok-123", "expires_in": 3600}
            ),
            get_handler=get_handler,
        )

    def test_token_is_cached_and_search_is_mapped(self):
        child = _child(
            "p1",
            "NVDA beats earnings",
            selftext="x" * 800,
            score=42,
            comments=7,
        )
        fake = self._client([child])
        env = {"REDDIT_CLIENT_ID": "cid", "REDDIT_CLIENT_SECRET": "secret"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            social_mod.httpx, "Client", return_value=fake
        ), patch.object(social_mod, "_company_short_name", return_value=None):
            first = social_mod.fetch_social("NVDA", refresh=True)
            second = social_mod.fetch_social("NVDA", refresh=True)
        posts = first["posts"]
        self.assertEqual(len(posts), 1)
        post = posts[0]
        self.assertEqual(post["id"], "reddit:p1")
        self.assertEqual(post["title"], "NVDA beats earnings")
        self.assertEqual(len(post["text"]), 500)
        self.assertEqual(post["likes"], 42)
        self.assertEqual(post["comments"], 7)
        self.assertEqual(post["community"], "wallstreetbets")
        self.assertEqual(post["url"], "https://www.reddit.com/r/wallstreetbets/comments/p1/x/")
        self.assertTrue(post["created_at"].endswith("Z"))
        self.assertEqual(post["cashtags"], [])
        self.assertEqual(post["sentiment_label"], "利好")
        post_calls = [call for call in fake.calls if call[0] == "POST"]
        get_calls = [call for call in fake.calls if call[0] == "GET"]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(len(get_calls), 2)
        self.assertIsNotNone(post_calls[0][4])
        self.assertEqual(get_calls[0][2]["Authorization"], "bearer tok-123")
        self.assertIn("$NVDA", get_calls[0][3]["q"])
        self.assertEqual(len(second["posts"]), 1)

    def test_noise_is_filtered(self):
        children = [
            _child("nsfw", "NVDA nsfw", over_18=True),
            _child("sticky", "NVDA sticky", stickied=True),
            _child("auto", "NVDA automod", author="AutoModerator"),
            _child("low", "NVDA low score", score=1),
            _child("tags", "NVDA $A $B $C $D $E $F"),
            _child("promo", "$NVDA join my discord.gg"),
            _child("a", "NVDA to the moon", score=10),
            _child("b", "NVDA to the moon", score=50),
            _child("ok", "NVDA beats earnings", score=12),
        ]
        fake = self._client(children)
        env = {"REDDIT_CLIENT_ID": "cid", "REDDIT_CLIENT_SECRET": "secret", "SOCIAL_MIN_SCORE": "2"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            social_mod.httpx, "Client", return_value=fake
        ), patch.object(social_mod, "_company_short_name", return_value=None):
            result = social_mod.fetch_social("NVDA", refresh=True)
        ids = [post["id"] for post in result["posts"]]
        self.assertEqual(ids, ["reddit:b", "reddit:ok"])
        self.assertEqual(result["metrics"]["mentions_24h"], 2)

    def test_short_code_requires_cashtag_or_company_name(self):
        posts = [
            social_mod._map_post(_child("1", "AI is the future")["data"], "AI"),
            social_mod._map_post(_child("2", "$AI to the moon")["data"], "AI"),
            social_mod._map_post(_child("3", "Artificial Intelligence is huge")["data"], "AI"),
        ]
        cleaned = social_mod._clean_posts(posts, "AI", "Artificial Intelligence", 2)
        self.assertEqual([post["id"] for post in cleaned], ["reddit:2", "reddit:3"])
        self.assertFalse(social_mod._matches_symbol({"title": "AI is the future", "text": ""}, "AI", None))

    def test_placeholder_providers_do_not_send_requests(self):
        client = MagicMock()
        with patch.dict(os.environ, {"SOCIAL_SOURCES": "x,xai,stocktwits"}, clear=True), patch.object(
            social_mod.httpx, "Client", client
        ):
            result = social_mod.fetch_social("PLACE")
        client.assert_not_called()
        self.assertEqual(result["posts"], [])
        for name in ("x", "xai", "stocktwits"):
            self.assertEqual(result["meta"]["sources"][name]["status"], "not_implemented")
        self.assertFalse(social_mod.test_social_provider("x")["ok"])

    def test_missing_reddit_keys_are_skipped_without_http(self):
        client = MagicMock()
        with patch.dict(os.environ, {}, clear=True), patch.object(social_mod.httpx, "Client", client):
            result = social_mod.fetch_social("NOKEY")
        client.assert_not_called()
        self.assertEqual(result["meta"]["sources"]["reddit"]["status"], "skipped")
        self.assertFalse(social_mod.test_social_provider("reddit")["ok"])

    def test_blocked_token_is_unavailable_and_single_request(self):
        fake = _FakeRedditClient(post_handler=lambda *_: _FakeResponse(403, text="blocked"))
        env = {"REDDIT_CLIENT_ID": "cid", "REDDIT_CLIENT_SECRET": "secret"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            social_mod.httpx, "Client", return_value=fake
        ):
            result = social_mod.fetch_social("BLOCKED", refresh=True)
        self.assertEqual(result["meta"]["sources"]["reddit"]["status"], "unavailable")
        self.assertEqual(len(fake.calls), 1)

    def test_social_cache_and_refresh(self):
        fake = self._client([_child("cache", "NVDA news")])
        env = {"REDDIT_CLIENT_ID": "cid", "REDDIT_CLIENT_SECRET": "secret"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            social_mod.httpx, "Client", return_value=fake
        ), patch.object(social_mod, "_company_short_name", return_value=None):
            first = social_mod.fetch_social("CACHED")
            second = social_mod.fetch_social("CACHED")
            self.assertFalse(first["meta"]["cached"])
            self.assertTrue(second["meta"]["cached"])
            self.assertEqual(len([call for call in fake.calls if call[0] == "GET"]), 1)
            social_mod.fetch_social("CACHED", refresh=True)
            self.assertEqual(len([call for call in fake.calls if call[0] == "GET"]), 2)

    def test_metrics_mention_ratio_and_communities(self):
        now = _now()
        posts = []
        for index in range(14):
            posts.append({
                "created_at": _iso(now - timedelta(hours=index * 8)),
                "likes": 5,
                "comments": 1,
                "community": "wallstreetbets" if index % 2 else "stocks",
            })
        metrics = social_mod._build_metrics(posts, now)
        self.assertEqual(metrics["mentions_7d"], 14)
        self.assertEqual(metrics["mentions_24h"], 3)
        self.assertEqual(metrics["mention_ratio"], 1.5)
        self.assertEqual(metrics["top_communities"][0]["count"], 7)

        posts_short = posts[:6]
        short_metrics = social_mod._build_metrics(posts_short, now)
        self.assertIsNone(short_metrics["mention_ratio"])

    def test_social_markdown(self):
        result = {
            "symbol": "NVDA",
            "posts": [{
                "community": "wallstreetbets", "likes": 10, "comments": 2,
                "created_at": "2026-12-10T00:00:00Z", "title": "NVDA moon", "url": "https://reddit.com/x",
            }],
            "metrics": {"mentions_24h": 1, "mentions_7d": 7, "mention_ratio": 1.0, "engagement_24h": 12, "top_communities": []},
        }
        text = social_mod.format_social_markdown(result)
        self.assertIn("Reddit 舆情", text)
        self.assertIn("wallstreetbets", text)


class IsolationGuardTests(unittest.TestCase):
    def test_technical_score_is_unchanged_by_news_and_social(self):
        df = _ohlcv()
        before = compute_signal_summary(df.copy(), "TEST")["score"]

        import tvdot.news
        import tvdot.social
        import tvdot.sentiment  # noqa: F401

        extreme_news = {
            "symbol": "TEST",
            "items": [_news("record profit strong beats") for _ in range(10)],
            "meta": {},
        }
        extreme_social = {
            "symbol": "TEST",
            "posts": [_post("moon rocket tendies", likes=99999, comments=9999) for _ in range(10)],
            "metrics": {},
            "meta": {},
        }
        with patch("tvdot.news.fetch_news", return_value=extreme_news), patch(
            "tvdot.social.fetch_social", return_value=extreme_social
        ):
            tvdot.news.fetch_news("TEST")
            tvdot.social.fetch_social("TEST")
            after = compute_signal_summary(df.copy(), "TEST")["score"]
        self.assertEqual(before, after)

    def test_technical_modules_do_not_import_sentiment_modules(self):
        forbidden = {"tvdot.news", "tvdot.social", "tvdot.sentiment", "tvdot.news_llm"}
        relative_forbidden = {"news", "social", "sentiment", "news_llm"}
        for filename in ("indicators.py", "screener.py", "backtest.py", "analyze.py"):
            with self.subTest(filename=filename):
                source = (PROJECT_ROOT / "tvdot" / filename).read_text(encoding="utf-8")
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertNotIn(alias.name, forbidden)
                            self.assertFalse(
                                any(alias.name.startswith(name + ".") for name in forbidden)
                            )
                    elif isinstance(node, ast.ImportFrom):
                        module = node.module or ""
                        self.assertNotIn(module, forbidden)
                        if node.level >= 1:
                            self.assertNotIn(module, relative_forbidden)


if __name__ == "__main__":
    unittest.main()
