"""Unit tests for the Moomoo OpenD LV2 K-line engine (100% mocked, no network)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import patch

import pandas as pd

from tvdot import moomoo_kline as mk


class _Enum:
    pass


def _make_sdk_module():
    module = type("FakeMoomoo", (), {})()
    module.RET_OK = 0

    klt = _Enum()
    for name in (
        "K_1M", "K_3M", "K_5M", "K_15M", "K_30M", "K_60M",
        "K_120M", "K_240M", "K_DAY", "K_WEEK", "K_MON", "K_QUARTER",
    ):
        setattr(klt, name, name)
    module.KLType = klt

    au = _Enum()
    au.QFQ = "QFQ"
    au.HFQ = "HFQ"
    au.NONE = "NONE"
    module.AuType = au

    sub = _Enum()
    for name in ("K_1M", "K_3M", "K_5M", "K_15M", "K_30M", "K_60M", "K_DAY", "K_WEEK", "K_MON", "K_QUARTER"):
        setattr(sub, name, name)
    module.SubType = sub

    session = _Enum()
    session.RTH = "RTH"
    session.ETH = "ETH"
    session.ALL = "ALL"
    session.NONE = "NONE"
    module.Session = session

    user = _Enum()
    user.QOTRIGHT = "QOTRIGHT"
    user.API = "API"
    module.UserInfoField = user

    class _HandlerBase:
        def on_recv_rsp(self, rsp_pb):
            return 0, None

    module.CurKlineHandlerBase = _HandlerBase
    return module


class _FakeCtx:
    def __init__(self):
        self.subscribed = []
        self.unsubscribed = []

    def subscribe(self, codes, subtypes, **kwargs):
        self.subscribed.append((tuple(codes), tuple(subtypes), kwargs))
        return 0, None

    def unsubscribe(self, codes, subtypes):
        self.unsubscribed.append((tuple(codes), tuple(subtypes)))
        return 0, None

    def set_handler(self, handler):
        self.handler = handler


class _FakeLoop:
    def call_soon_threadsafe(self, fn, *args):
        fn(*args)


def _bar_frame(rows):
    return pd.DataFrame(rows, columns=["time_key", "open", "high", "low", "close", "volume"])


def _raw_bars(count: int, freq: str = "15min", start: str | None = None):
    if start is None:
        start = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d 09:30:00")
    idx = pd.date_range(start, periods=count, freq=freq)
    return pd.DataFrame(
        {
            "time_key": [ts.strftime("%Y-%m-%d %H:%M:%S") for ts in idx],
            "open": [100.0 + i for i in range(count)],
            "high": [101.0 + i for i in range(count)],
            "low": [99.0 + i for i in range(count)],
            "close": [100.5 + i for i in range(count)],
            "volume": [1000 + i for i in range(count)],
        }
    )


class SymbolTests(unittest.TestCase):
    def test_us_equities_and_etfs_are_supported(self):
        for symbol in ("NVDA", "SPY", "BRK-B", "US.NVDA", "NASDAQ:NVDA", "NYSE:SPY"):
            self.assertTrue(mk.is_moomoo_kline_symbol(symbol), symbol)

    def test_non_us_and_special_symbols_are_rejected(self):
        for symbol in (
            "BTC-USD",
            "^GSPC",
            "^VIX",
            "GC=F",
            "EURUSD=X",
            "HK.00700",
            "SH.600519",
            "AAPL250117C00150000",
            "",
        ):
            self.assertFalse(mk.is_moomoo_kline_symbol(symbol), symbol)

    def test_to_moomoo_code(self):
        self.assertEqual(mk.to_moomoo_us_code("NVDA"), "US.NVDA")
        self.assertEqual(mk.to_moomoo_us_code("BRK-B"), "US.BRK.B")
        self.assertEqual(mk.to_moomoo_us_code("US.BRK-B"), "US.BRK.B")
        self.assertEqual(mk.to_moomoo_us_code("NASDAQ:AAPL"), "US.AAPL")


class IntervalAndTimeTests(unittest.TestCase):
    def test_interval_plan_mapping(self):
        self.assertEqual(mk.INTERVAL_TO_MOOMOO["2m"], ("K_1M", "K_1M", "2min"))
        self.assertEqual(mk.INTERVAL_TO_MOOMOO["90m"], ("K_30M", "K_30M", "90min"))
        self.assertEqual(mk.INTERVAL_TO_MOOMOO["2h"], ("K_60M", "K_60M", "2h"))
        self.assertEqual(mk.INTERVAL_TO_MOOMOO["4h"], ("K_60M", "K_60M", "4h"))
        for interval in ("2m", "90m", "2h", "4h"):
            _, _, rule, base, is_intraday = mk._interval_plan(interval)
            self.assertIsNotNone(rule)
            self.assertTrue(is_intraday)
            self.assertIn(base, {"1m", "30m", "60m"})
        for interval in ("1m", "5m", "15m", "1d", "1wk", "1mo", "3mo"):
            self.assertIn(interval, mk.INTERVAL_TO_MOOMOO)

    def test_intraday_winter_and_summer_convert_to_naive_utc(self):
        winter = mk._normalize_single_time("2026-12-09 09:30:00", True)
        summer = mk._normalize_single_time("2026-07-09 09:30:00", True)
        self.assertEqual(winter, pd.Timestamp("2026-12-09 14:30:00"))
        self.assertEqual(summer, pd.Timestamp("2026-07-09 13:30:00"))
        self.assertIsNone(winter.tzinfo)

    def test_dst_ambiguous_falls_back_without_raising(self):
        ambiguous = mk._normalize_single_time("2026-11-01 01:30:00", True)
        self.assertIsInstance(ambiguous, pd.Timestamp)
        self.assertIsNone(ambiguous.tzinfo)

    def test_daily_bars_keep_naive_midnight(self):
        raw = _bar_frame(
            [
                ["2026-12-09 00:00:00", 10, 11, 9, 10.5, 100],
                ["2026-12-08 00:00:00", 9, 10, 8, 9.5, 90],
            ]
        )
        df = mk._normalize_bars(raw, is_intraday=False)
        self.assertEqual(list(df.index), [pd.Timestamp("2026-12-08"), pd.Timestamp("2026-12-09")])
        self.assertEqual(list(df.columns), ["Open", "High", "Low", "Close", "Volume"])

    def test_period_start_for_ytd_and_days(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(mk._period_start_dt("ytd").year, now.year)
        start = mk._period_start_dt("5d")
        self.assertLess(start, now)
        self.assertGreater(start, now - timedelta(days=12))


class FetchFlowTests(unittest.TestCase):
    def _manager(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()
        manager._ctx = _FakeCtx()
        return manager

    def test_cur_kline_path_avoids_history_quota(self):
        manager = self._manager()
        raw = _raw_bars(1000)
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(manager, "_get_cur_kline", return_value=raw),
            patch.object(manager, "_fetch_history", side_effect=AssertionError("history must not be called")),
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="5d", interval="15m")
        self.assertFalse(df.empty)
        self.assertEqual(meta["source_used"], "moomoo")
        self.assertEqual(meta["moomoo_method"], "cur_kline")
        self.assertTrue(meta["realtime_capable"])

    def test_history_backfill_merges_and_prefers_live_tail(self):
        manager = self._manager()
        cur = mk._normalize_bars(_raw_bars(1000), True)
        overlap_ts = cur.index[0]
        hist = pd.DataFrame(
            {"Open": [1.0], "High": [1.0], "Low": [1.0], "Close": [1.0], "Volume": [1.0]},
            index=pd.DatetimeIndex([overlap_ts - timedelta(minutes=15), overlap_ts]),
        )
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(manager, "_get_cur_kline", return_value=_raw_bars(1000)),
            patch.object(manager, "_fetch_history", return_value=hist),
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="max", interval="15m")
        self.assertEqual(meta["moomoo_method"], "history+cur_kline")
        self.assertGreater(df.loc[overlap_ts, "Close"], 1.0)

    def test_history_only_when_no_realtime_permission(self):
        manager = self._manager()
        hist = mk._normalize_bars(
            pd.DataFrame(
                {
                    "time_key": ["2026-12-01 09:30:00", "2026-12-01 09:45:00"],
                    "open": [10, 11],
                    "high": [11, 12],
                    "low": [9, 10],
                    "close": [10.5, 11.5],
                    "volume": [100, 200],
                }
            ),
            True,
        )
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=False),
            patch.object(manager, "_fetch_history", return_value=hist),
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="1mo", interval="15m")
        self.assertFalse(df.empty)
        self.assertEqual(meta["moomoo_method"], "history_kline")
        self.assertFalse(meta["realtime_capable"])

    def test_switching_session_falls_back_to_history(self):
        manager = self._manager()
        manager._settings = {
            **mk.get_moomoo_settings(),
            "autype": "qfq",
            "session": "eth",
            "max_subs": 40,
            "kline_enabled": True,
            "stream": True,
        }
        with manager._lock:
            manager._subs[("US.NVDA", "K_15M", "RTH")] = {
                "code": "US.NVDA",
                "subtype_attr": "K_15M",
                "session_key": "RTH",
                "ref_count": 1,
                "subscribed_at": 0.0,
                "last_used": 0.0,
            }
        ok, key = manager._ensure_subscription_locked("US.NVDA", "15m", "K_15M", True)
        self.assertFalse(ok)
        self.assertEqual(key, "RTH")

    def test_sixty_cur_bars_daily_still_backfills_history(self):
        manager = self._manager()
        start = (datetime.now(timezone.utc) - timedelta(days=60)).strftime(
            "%Y-%m-%d 09:30:00"
        )
        hist = mk._normalize_bars(_raw_bars(5, freq="D"), False)
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(
                manager,
                "_get_cur_kline",
                return_value=_raw_bars(60, freq="D", start=start),
            ),
            patch.object(manager, "_fetch_history", return_value=hist) as fetch_history,
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="6mo", interval="1d")
        fetch_history.assert_called_once()
        self.assertFalse(df.empty)
        self.assertEqual(meta["moomoo_method"], "history+cur_kline")

    def test_sixty_one_minute_bars_for_one_day_still_backfills_history(self):
        manager = self._manager()
        start = (datetime.now(timezone.utc) - timedelta(minutes=120)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        hist = mk._normalize_bars(_raw_bars(5, freq="1min"), True)
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(
                manager,
                "_get_cur_kline",
                return_value=_raw_bars(60, freq="1min", start=start),
            ),
            patch.object(manager, "_fetch_history", return_value=hist) as fetch_history,
        ):
            manager.fetch_ohlcv_with_meta("NVDA", period="1d", interval="1m")
        fetch_history.assert_called_once()

    def test_cur_bars_covering_target_start_skip_history(self):
        manager = self._manager()
        start = (datetime.now(timezone.utc) - timedelta(minutes=390)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(
                manager,
                "_get_cur_kline",
                return_value=_raw_bars(400, freq="1min", start=start),
            ),
            patch.object(
                manager,
                "_fetch_history",
                side_effect=AssertionError("history must not be called"),
            ),
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="1d", interval="1m")
        self.assertFalse(df.empty)
        self.assertEqual(meta["moomoo_method"], "cur_kline")

    def test_session_mismatch_skips_live_bars_and_backfills_history(self):
        manager = self._manager()
        manager._live_bars[("US.NVDA", "1m")] = pd.DataFrame(
            {
                "Open": [999.0],
                "High": [999.0],
                "Low": [999.0],
                "Close": [999.0],
                "Volume": [1.0],
            },
            index=pd.DatetimeIndex([pd.Timestamp("2026-12-09 14:31:00")]),
        )
        hist = pd.DataFrame(
            {
                "Open": [5.0],
                "High": [6.0],
                "Low": [4.0],
                "Close": [5.5],
                "Volume": [100.0],
            },
            index=pd.DatetimeIndex([pd.Timestamp("2026-12-09 14:30:00")]),
        )
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "_acquire", return_value=(None, False)),
            patch.object(manager, "_release"),
            patch.object(
                manager,
                "_get_cur_kline",
                side_effect=AssertionError("must not fetch cur kline"),
            ),
            patch.object(manager, "_fetch_history", return_value=hist) as fetch_history,
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="1d", interval="1m")
        fetch_history.assert_called_once()
        self.assertEqual(meta["moomoo_method"], "history_kline")
        self.assertEqual(float(df["Close"].iloc[-1]), 5.5)

    def test_rejects_non_us_symbol(self):
        manager = self._manager()
        with self.assertRaises(ValueError):
            manager.fetch_ohlcv_with_meta("BTC-USD", period="1mo", interval="1d")


class SubscriptionTests(unittest.TestCase):
    def test_lru_only_evicts_idle_entries_past_62s_cooldown(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()
        manager._ctx = _FakeCtx()
        manager._settings = {
            **mk.get_moomoo_settings(),
            "autype": "qfq",
            "session": "eth",
            "max_subs": 5,
            "kline_enabled": True,
            "stream": True,
        }
        now = 1000.0
        with manager._lock:
            for i in range(5):
                manager._subs[(f"US.S{i}", "K_1M", "RTH")] = {
                    "code": f"US.S{i}",
                    "subtype_attr": "K_1M",
                    "session_key": "RTH",
                    "ref_count": 0,
                    "subscribed_at": now - 120,
                    "last_used": float(i),
                }
        with patch.object(mk.time, "monotonic", return_value=now):
            manager._evict_lru_locked(now)
        self.assertEqual(len(manager._subs), 4)
        self.assertEqual(len(manager._ctx.unsubscribed), 1)

    def test_lru_does_not_unsubscribe_before_60s(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()
        manager._ctx = _FakeCtx()
        manager._settings = {
            **mk.get_moomoo_settings(),
            "autype": "qfq",
            "session": "eth",
            "max_subs": 5,
            "kline_enabled": True,
            "stream": True,
        }
        now = 1000.0
        with manager._lock:
            for i in range(5):
                manager._subs[(f"US.S{i}", "K_1M", "RTH")] = {
                    "code": f"US.S{i}",
                    "subtype_attr": "K_1M",
                    "session_key": "RTH",
                    "ref_count": 0,
                    "subscribed_at": now - 10,
                    "last_used": 0.0,
                }
        manager._evict_lru_locked(now)
        self.assertEqual(len(manager._subs), 5)
        self.assertEqual(manager._ctx.unsubscribed, [])


class PushHubTests(unittest.TestCase):
    def test_push_updates_live_bars_and_dispatches_resampled_event(self):
        manager = mk.MoomooKlineManager()
        queue: asyncio.Queue = asyncio.Queue(maxsize=4)
        manager._listeners[1] = {
            "symbol": "NVDA",
            "code": "US.NVDA",
            "interval": "2m",
            "prepost": False,
            "loop": _FakeLoop(),
            "queue": queue,
            "base_interval": "1m",
            "resample_rule": "2min",
            "is_intraday": True,
            "session_ok": True,
        }
        push = pd.DataFrame(
            [
                {
                    "code": "US.NVDA",
                    "time_key": "2026-12-09 09:31:00",
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.5,
                    "close": 100.8,
                    "volume": 1234,
                    "k_type": "K_1M",
                }
            ]
        )
        manager._handle_push(push)
        self.assertIn(("US.NVDA", "1m"), manager._live_bars)
        event = queue.get_nowait()
        expected = int(pd.Timestamp("2026-12-09 14:30:00", tz="UTC").timestamp())
        self.assertEqual(event["time"], expected)
        self.assertAlmostEqual(event["close"], 100.8)
        self.assertIn("updated_at_utc", event)

    def test_two_minute_listener_aggregates_both_one_minute_bars(self):
        manager = mk.MoomooKlineManager()
        queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        manager._listeners[1] = {
            "symbol": "NVDA",
            "code": "US.NVDA",
            "interval": "2m",
            "prepost": False,
            "loop": _FakeLoop(),
            "queue": queue,
            "base_interval": "1m",
            "resample_rule": "2min",
            "is_intraday": True,
            "session_ok": True,
        }

        def _push(ts, o, h, l, c, v):
            manager._handle_push(
                pd.DataFrame(
                    [
                        {
                            "code": "US.NVDA",
                            "time_key": ts,
                            "open": o,
                            "high": h,
                            "low": l,
                            "close": c,
                            "volume": v,
                            "k_type": "K_1M",
                        }
                    ]
                )
            )

        _push("2026-12-09 09:30:00", 100.0, 101.0, 99.0, 100.5, 100)
        _push("2026-12-09 09:31:00", 100.5, 102.0, 100.0, 101.0, 200)
        queue.get_nowait()  # first push (single 1m bar
        event = queue.get_nowait()  # second push (aggregated 2m bucket)
        self.assertAlmostEqual(event["open"], 100.0)
        self.assertAlmostEqual(event["high"], 102.0)
        self.assertAlmostEqual(event["low"], 99.0)
        self.assertAlmostEqual(event["close"], 101.0)
        self.assertAlmostEqual(event["volume"], 300.0)
        expected = int(pd.Timestamp("2026-12-09 14:30:00", tz="UTC").timestamp())
        self.assertEqual(event["time"], expected)

    def test_full_queue_drops_oldest_without_blocking(self):
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        queue.put_nowait({"time": 1})
        mk.MoomooKlineManager._push_event(queue, {"time": 2})
        self.assertEqual(queue.get_nowait()["time"], 2)

    def test_add_and_remove_listener_manages_ref_count(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()
        manager._ctx = _FakeCtx()
        manager._settings = {
            **mk.get_moomoo_settings(),
            "autype": "qfq",
            "session": "eth",
            "max_subs": 40,
            "kline_enabled": True,
            "stream": True,
        }
        loop = asyncio.new_event_loop()
        try:
            with patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx):
                token = manager.add_stream_listener(
                    "NVDA", "1m", False, loop, asyncio.Queue(maxsize=4)
                )
            key = ("US.NVDA", "K_1M", "RTH")
            self.assertEqual(manager._subs[key]["ref_count"], 1)
            manager.remove_stream_listener(token)
            self.assertEqual(manager._subs[key]["ref_count"], 0)
        finally:
            loop.close()


class StatusAndTestTests(unittest.TestCase):
    def test_status_reports_disabled_when_unavailable(self):
        manager = mk.MoomooKlineManager()
        with patch.object(manager, "is_available", return_value=False):
            status = manager.status(refresh_quota=False)
        self.assertFalse(status["available"])
        self.assertFalse(status["connected"])
        self.assertIn("max_subs", status)

    def test_test_uses_cur_kline_and_returns_message(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()
        manager._ctx = _FakeCtx()
        manager._qot_right = "LV2"
        manager._realtime_capable = True
        manager._user_info_at = float("inf")
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(manager, "_get_cur_kline", return_value=_raw_bars(20)),
        ):
            result = manager.test("SPY", "15m")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["method"], "cur_kline")
        self.assertIn("message", result)

    def test_test_reports_errors(self):
        manager = mk.MoomooKlineManager()
        with patch.object(manager, "_ensure_connected_locked", side_effect=RuntimeError("boom")):
            result = manager.test("SPY", "15m")
        self.assertFalse(result["ok"])
        self.assertIn("boom", result["error"])

    def test_refresh_quotas_preserves_zero_values(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()

        class _QuotaCtx:
            def query_subscription(self, is_all_conn=True):
                return 0, {"total_used": 0, "remain": 40}

            def get_history_kl_quota(self, get_detail=False):
                return 0, (0, 100, [])

        manager._ctx = _QuotaCtx()
        manager._refresh_quotas_locked(True)
        self.assertEqual(manager._sub_used, 0)
        self.assertEqual(manager._sub_remain, 40)
        self.assertEqual(manager._history_used, 0)
        self.assertEqual(manager._history_remain, 100)

    def test_test_moomoo_kline_returns_extended_fields(self):
        manager = mk.MoomooKlineManager()
        manager._module = _make_sdk_module()
        manager._qot_right = "LV2"
        manager._realtime_capable = True
        manager._user_info_at = float("inf")

        class _QuotaCtx:
            def query_subscription(self, is_all_conn=True):
                return 0, {"total_used": 0, "remain": 40}

            def get_history_kl_quota(self, get_detail=False):
                return 0, (0, 100, [])

        manager._ctx = _QuotaCtx()
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=manager._ctx),
            patch.object(manager, "_acquire", return_value=(None, True)),
            patch.object(manager, "_release"),
            patch.object(manager, "_get_cur_kline", return_value=_raw_bars(20)),
            patch.object(mk, "get_moomoo_kline_manager", return_value=manager),
        ):
            result = mk.test_moomoo_kline("SPY", "15m")
        for key in (
            "us_qot_right",
            "realtime_capable",
            "sub_used",
            "sub_remain",
            "history_used",
            "history_remain",
            "latency_ms",
        ):
            self.assertIn(key, result)
        self.assertEqual(result["us_qot_right"], "LV2")
        self.assertTrue(result["realtime_capable"])
        self.assertEqual(result["sub_used"], 0)
        self.assertEqual(result["history_used"], 0)
        self.assertIsInstance(result["latency_ms"], float)

    def test_singleton_and_close(self):
        mk.close_moomoo_kline_manager()
        first = mk.get_moomoo_kline_manager()
        second = mk.get_moomoo_kline_manager()
        self.assertIs(first, second)
        mk.close_moomoo_kline_manager()
        self.assertIsNot(mk.get_moomoo_kline_manager(), first)


class RateLimiterTests(unittest.TestCase):
    def test_sliding_window_waits_when_full(self):
        clock = {"now": 0.0}
        sleeps: list[float] = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        limiter = mk._SlidingWindowLimiter(
            max_calls=2,
            window_seconds=10,
            clock_fn=lambda: clock["now"],
            sleep_fn=sleep,
        )
        limiter.wait()
        limiter.wait()
        limiter.wait()
        self.assertTrue(sleeps)
        self.assertGreaterEqual(clock["now"], 10)


if __name__ == "__main__":
    unittest.main()


class MarketDataRoutingTests(unittest.TestCase):
    def setUp(self):
        from tvdot import market_data

        self.market_data = market_data
        market_data.clear_ohlcv_cache()
        self.df = pd.DataFrame(
            {
                "Open": [1.0, 2.0],
                "High": [2.0, 3.0],
                "Low": [0.5, 1.5],
                "Close": [1.5, 2.5],
                "Volume": [10, 20],
            },
            index=pd.DatetimeIndex([pd.Timestamp("2026-12-08"), pd.Timestamp("2026-12-09")]),
        )

    def tearDown(self):
        self.market_data.clear_ohlcv_cache()

    def test_data_source_settings_defaults_and_validation(self):
        with patch.dict(
            os.environ,
            {
                "DATA_SOURCE": "moomoo",
                "MOOMOO_KLINE_ENABLED": "false",
                "MOOMOO_KLINE_AUTYPE": "bad",
                "MOOMOO_KLINE_SESSION": "bad",
                "MOOMOO_KLINE_MAX_SUBS": "999",
                "MOOMOO_KLINE_STREAM": "0",
            },
            clear=True,
        ):
            cfg = self.market_data.get_data_source_settings()
        self.assertEqual(cfg["source"], "moomoo")
        self.assertFalse(cfg["moomoo_kline_enabled"])
        self.assertEqual(cfg["moomoo_kline_autype"], "qfq")
        self.assertEqual(cfg["moomoo_kline_session"], "eth")
        self.assertEqual(cfg["moomoo_kline_max_subs"], 200)
        self.assertFalse(cfg["moomoo_kline_stream"])

    def test_batch_always_bypasses_moomoo_even_when_selected(self):
        with (
            patch.dict(
                os.environ,
                {"DATA_SOURCE": "moomoo", "ALPACA_API_KEY": "", "ALPACA_API_SECRET": ""},
                clear=True,
            ),
            patch.object(self.market_data, "_fetch_yfinance_ohlcv", return_value=(self.df, "6mo")) as yf,
            patch.object(self.market_data, "_moomoo_result", side_effect=AssertionError("moomoo must be bypassed")),
        ):
            df, meta = self.market_data.fetch_ohlcv_with_meta(
                "NVDA", period="6mo", interval="1d", usage="batch"
            )
        self.assertEqual(meta["source_used"], "yfinance")
        yf.assert_called_once()

    def test_batch_prefers_alpaca_when_configured(self):
        with (
            patch.dict(
                os.environ,
                {"DATA_SOURCE": "auto", "ALPACA_API_KEY": "k", "ALPACA_API_SECRET": "s", "MOOMOO_KLINE_ENABLED": "true"},
                clear=True,
            ),
            patch.object(self.market_data, "_fetch_alpaca_ohlcv", return_value=self.df) as alpaca,
            patch.object(self.market_data, "_fetch_yfinance_ohlcv") as yf,
        ):
            _, meta = self.market_data.fetch_ohlcv_with_meta("NVDA", usage="batch")
        self.assertEqual(meta["source_used"], "alpaca")
        alpaca.assert_called_once()
        yf.assert_not_called()

    def test_moomoo_strict_failure_raises_clear_error(self):
        with (
            patch.dict(os.environ, {"DATA_SOURCE": "moomoo"}, clear=True),
            patch.object(self.market_data, "_moomoo_result", side_effect=RuntimeError("OpenD down")),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self.market_data.fetch_ohlcv_with_meta("NVDA", source="moomoo")
        self.assertIn("Moomoo OpenD K 线不可用", str(ctx.exception))

    def test_auto_moomoo_failure_falls_back_with_reason(self):
        with (
            patch.dict(os.environ, {"DATA_SOURCE": "auto", "MOOMOO_KLINE_ENABLED": "true"}, clear=True),
            patch.object(self.market_data, "_moomoo_available", return_value=True),
            patch.object(self.market_data, "_moomoo_result", side_effect=RuntimeError("quota")),
            patch.object(self.market_data, "_fetch_yfinance_ohlcv", return_value=(self.df, "6mo")),
        ):
            _, meta = self.market_data.fetch_ohlcv_with_meta("NVDA")
        self.assertEqual(meta["source_used"], "yfinance")
        self.assertIn("quota", meta["fallback_reason"])

    def test_non_us_symbol_bypasses_moomoo_with_reason(self):
        with (
            patch.dict(os.environ, {"DATA_SOURCE": "moomoo"}, clear=True),
            patch.object(self.market_data, "_fetch_yfinance_ohlcv", return_value=(self.df, "1mo")),
            patch.object(self.market_data, "_moomoo_result", side_effect=AssertionError("must bypass")),
        ):
            _, meta = self.market_data.fetch_ohlcv_with_meta("BTC-USD", period="1mo")
        self.assertEqual(meta["source_used"], "yfinance")
        self.assertIn("不属于美股正股/ETF", meta["fallback_reason"])

    def test_usage_cache_isolation(self):
        calls = []

        def fake_alpaca(*args, **kwargs):
            calls.append(kwargs.get("period"))
            return self.df

        with (
            patch.dict(
                os.environ,
                {"DATA_SOURCE": "alpaca", "ALPACA_API_KEY": "k", "ALPACA_API_SECRET": "s"},
                clear=True,
            ),
            patch.object(self.market_data, "_fetch_alpaca_ohlcv", side_effect=fake_alpaca),
        ):
            self.market_data.fetch_ohlcv_with_meta("NVDA", usage="interactive")
            self.market_data.fetch_ohlcv_with_meta("NVDA", usage="interactive")
            self.market_data.fetch_ohlcv_with_meta("NVDA", usage="batch")
        self.assertEqual(len(calls), 2)

    def test_fetch_ohlcv_defaults_to_interactive_usage(self):
        with patch.object(
            self.market_data, "fetch_ohlcv_with_meta", return_value=(self.df, {"source_used": "yfinance"})
        ) as fetch:
            self.market_data.fetch_ohlcv("NVDA", period="30d", interval="15m")
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["usage"], "interactive")


class ScreenerAndAlertUsageTests(unittest.TestCase):
    def test_screener_scan_one_uses_batch_usage(self):
        from tvdot import screener

        rows = 40
        df = pd.DataFrame(
            {
                "Open": [100 + i for i in range(rows)],
                "High": [101 + i for i in range(rows)],
                "Low": [99 + i for i in range(rows)],
                "Close": [100.5 + i for i in range(rows)],
                "Volume": [1000 + i for i in range(rows)],
            },
            index=pd.date_range("2025-01-01", periods=rows, freq="D"),
        )
        with patch.object(screener, "fetch_ohlcv", return_value=df) as fetch:
            screener._scan_one("NVDA", "6mo", "1d", "all", None)
        self.assertEqual(fetch.call_args.kwargs["usage"], "batch")

    def test_screen_us_stocks_adds_moomoo_guard_note(self):
        from tvdot import screener

        with (
            patch.object(
                screener,
                "get_data_source_settings",
                return_value={"source": "auto", "moomoo_kline_enabled": True},
            ),
            patch.object(screener, "resolve_symbols", return_value=[]),
        ):
            payload = screener.screen_us_stocks()
        self.assertIn("批量选股已自动绕开 Moomoo OpenD", payload["note"])

    def test_screen_us_stocks_preserves_existing_note(self):
        from tvdot import screener

        with (
            patch.object(
                screener,
                "get_data_source_settings",
                return_value={"source": "moomoo", "moomoo_kline_enabled": True},
            ),
            patch.object(screener, "resolve_symbols", return_value=[]),
        ):
            payload = screener.screen_us_stocks(source="tvscreener")
        self.assertIn("tvscreener", payload["note"])
        self.assertIn("批量选股已自动绕开 Moomoo OpenD", payload["note"])

    def test_alert_evaluation_uses_alert_usage(self):
        from tvdot import alerts

        empty = pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        rule = {"symbol": "NVDA", "interval": "15m", "condition": "rsi_below", "threshold": 35}
        with patch.object(alerts, "fetch_ohlcv", return_value=empty) as fetch:
            alerts._evaluate_rule(rule)
        self.assertEqual(fetch.call_args.kwargs["usage"], "alert")


with patch("dotenv.load_dotenv"):
    from tvdot import web_server


class WebKlineApiTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from fastapi.testclient import TestClient

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_path = os.path.join(self.tmp.name, ".env")
        self.enter = patch.object(web_server, "ENV_PATH", __import__("pathlib").Path(self.env_path))
        self.enter.start()
        self.addCleanup(self.enter.stop)
        self.env_patch = patch.dict(os.environ, {}, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def test_data_source_get_includes_moomoo_fields(self):
        response = self.client.get("/api/data-source/config")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        for key in (
            "moomoo_kline_enabled",
            "moomoo_kline_autype",
            "moomoo_kline_session",
            "moomoo_kline_max_subs",
            "moomoo_kline_stream",
            "moomoo_sdk_installed",
        ):
            self.assertIn(key, body)

    def test_data_source_post_persists_moomoo_config(self):
        with patch.object(web_server.get_moomoo_kline_manager(), "reset_settings") as reset:
            response = self.client.post(
                "/api/data-source/config",
                json={
                    "source": "moomoo",
                    "moomoo_kline_enabled": False,
                    "moomoo_kline_autype": "hfq",
                    "moomoo_kline_session": "all",
                    "moomoo_kline_max_subs": 77,
                    "moomoo_kline_stream": False,
                },
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["source"], "moomoo")
        self.assertFalse(body["moomoo_kline_enabled"])
        self.assertEqual(body["moomoo_kline_autype"], "hfq")
        self.assertEqual(body["moomoo_kline_session"], "all")
        self.assertEqual(body["moomoo_kline_max_subs"], 77)
        self.assertFalse(body["moomoo_kline_stream"])
        reset.assert_called_once()

    def test_data_source_post_validates_ranges(self):
        bad = self.client.post("/api/data-source/config", json={"moomoo_kline_max_subs": 3})
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post("/api/data-source/config", json={"moomoo_kline_autype": "bad"})
        self.assertEqual(bad.status_code, 400)

    def test_data_source_test_provider_moomoo(self):
        fake = {"ok": True, "source": "moomoo", "bars": 10, "message": "ok"}
        with patch.object(web_server, "test_moomoo_kline", return_value=fake) as test_fn:
            response = self.client.post("/api/data-source/test", json={"provider": "moomoo"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), fake)
        test_fn.assert_called_once()

    def test_data_source_test_alpaca_message(self):
        df = pd.DataFrame(
            {
                "Open": [1.0],
                "High": [1.0],
                "Low": [1.0],
                "Close": [1.0],
                "Volume": [1],
            },
            index=pd.DatetimeIndex([pd.Timestamp("2026-12-09 14:30")]),
        )
        with (
            patch.dict(
                os.environ,
                {"ALPACA_API_KEY": "k", "ALPACA_API_SECRET": "s", "ALPACA_DATA_FEED": "iex"},
                clear=True,
            ),
            patch.object(web_server, "_fetch_alpaca_ohlcv", return_value=df),
        ):
            response = self.client.post("/api/data-source/test", json={"provider": "alpaca"})
        self.assertTrue(response.json()["ok"])
        self.assertIn("SPY 15m", response.json()["message"])

    def test_moomoo_kline_status_endpoint(self):
        fake = {"available": True, "connected": True, "realtime_capable": True, "us_qot_right": "LV2"}
        with patch.object(web_server, "get_moomoo_kline_status", return_value=fake) as status:
            response = self.client.get("/api/moomoo/kline/status?refresh=true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), fake)
        status.assert_called_once_with(refresh_quota=True)

    def test_chart_data_passes_realtime_meta(self):
        rows = 60
        df = pd.DataFrame(
            {
                "Open": [100 + i for i in range(rows)],
                "High": [101 + i for i in range(rows)],
                "Low": [99 + i for i in range(rows)],
                "Close": [100.5 + i for i in range(rows)],
                "Volume": [1000 + i for i in range(rows)],
            },
            index=pd.date_range("2025-01-01", periods=rows, freq="D"),
        )
        meta = {
            "source_used": "moomoo",
            "feed": "opend:LV2",
            "realtime_capable": True,
            "moomoo_method": "cur_kline",
            "requested_period": "6mo",
            "effective_period": "6mo",
            "clamped": False,
            "fallback_reason": None,
        }
        with (
            patch.object(web_server, "fetch_ohlcv_with_meta", return_value=(df, meta)),
            patch.object(web_server, "get_fundamentals", return_value={}),
        ):
            response = self.client.get("/api/chart-data?symbol=NVDA&period=6mo&interval=1d")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["source_used"], "moomoo")
        self.assertTrue(body["realtime_capable"])
        self.assertEqual(body["moomoo_method"], "cur_kline")

    def test_chart_stream_disabled_returns_polling_status(self):
        with patch.object(
            web_server,
            "get_data_source_settings",
            return_value={
                "source": "yfinance",
                "moomoo_kline_stream": True,
            },
        ):
            response = self.client.get("/api/chart-stream?symbol=NVDA&interval=1m")
        self.assertEqual(response.status_code, 200)
        self.assertIn('"connected": false', response.text)
        self.assertIn('"mode": "polling"', response.text)

    def test_chart_stream_without_realtime_permission_stops_stream(self):
        fake_manager = type(
            "FakeManager",
            (),
            {
                "status": lambda self, refresh=False: {
                    "available": True,
                    "connected": True,
                    "realtime_capable": False,
                    "us_qot_right": "LV0",
                }
            },
        )()
        with (
            patch.object(
                web_server,
                "get_data_source_settings",
                return_value={"source": "auto", "moomoo_kline_stream": True},
            ),
            patch.object(web_server, "get_moomoo_kline_manager", return_value=fake_manager),
        ):
            response = self.client.get("/api/chart-stream?symbol=NVDA&interval=1m")
        self.assertEqual(response.status_code, 200)
        self.assertIn('"connected": false', response.text)
        self.assertIn("us_qot_right=LV0", response.text)


class WebUiStaticTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path

        self.ui = Path(web_server.WEB_UI_DIR)

    def test_datasource_panel_has_moomoo_controls(self):
        html = (self.ui / "index.html").read_text(encoding="utf-8")
        for dom_id in (
            "ds-moomoo-enabled",
            "ds-moomoo-stream",
            "ds-moomoo-autype",
            "ds-moomoo-session",
            "ds-moomoo-max-subs",
            "ds-moomoo-status-box",
            "ds-moomoo-test-btn",
            "ds-open-opend-btn",
        ):
            self.assertIn(f'id="{dom_id}"', html)
        self.assertIn('<option value="moomoo">', html)
        self.assertIn("批量选股自动绕开 Moomoo", html)

    def test_app_js_wires_sse_stream_and_cleanup(self):
        js = (self.ui / "app.js").read_text(encoding="utf-8")
        for token in (
            "connectKlineStream",
            "closeKlineStream",
            "EventSource",
            "/api/chart-stream",
            "candleSeries.update",
            "beforeunload",
            "klineStreamConnected",
            "userHoveringChart",
        ):
            self.assertIn(token, js)

    def test_styles_include_stream_and_moomoo_status(self):
        css = (self.ui / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".live-tick-pill.streaming", css)
        self.assertIn(".ds-moomoo-status", css)
        self.assertIn("livePulse", css)


class CliSourceFlagTests(unittest.TestCase):
    def test_chart_and_indicators_accept_source_and_prepost(self):
        from tvdot import cli

        parser = cli.build_parser()
        chart_args = parser.parse_args(
            ["chart", "NVDA", "--source", "moomoo", "--prepost", "--format", "html"]
        )
        self.assertEqual(chart_args.source, "moomoo")
        self.assertTrue(chart_args.prepost)
        ind_args = parser.parse_args(["indicators", "SPY", "--source", "alpaca", "--prepost"])
        self.assertEqual(ind_args.source, "alpaca")
        self.assertTrue(ind_args.prepost)

    def test_chart_command_forwards_source_and_prepost(self):
        from tvdot import cli

        rows = 30
        df = pd.DataFrame(
            {
                "Open": [100 + i for i in range(rows)],
                "High": [101 + i for i in range(rows)],
                "Low": [99 + i for i in range(rows)],
                "Close": [100.5 + i for i in range(rows)],
                "Volume": [1000 + i for i in range(rows)],
            },
            index=pd.date_range("2025-01-01", periods=rows, freq="D"),
        )
        parser = cli.build_parser()
        args = parser.parse_args(
            ["chart", "NVDA", "--source", "moomoo", "--prepost", "--format", "html"]
        )
        with (
            patch.object(cli, "fetch_ohlcv", return_value=df) as fetch,
            patch.object(cli, "render_lightweight_html", return_value="out.html"),
            patch("pathlib.Path.mkdir"),
        ):
            cli._cmd_chart(args)
        self.assertEqual(fetch.call_args.kwargs["source"], "moomoo")
        self.assertTrue(fetch.call_args.kwargs["prepost"])


class ConnectionRetryTests(unittest.TestCase):
    def test_reconnects_once_after_connection_error(self):
        manager = mk.MoomooKlineManager()
        frame = mk._normalize_bars(_raw_bars(20), True)
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=object()),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "close") as close,
            patch.object(
                manager,
                "_collect_bars",
                side_effect=[RuntimeError("connection reset by peer"), (frame, "cur_kline")],
            ) as collect,
        ):
            df, meta = manager.fetch_ohlcv_with_meta("NVDA", period="5d", interval="15m")
        self.assertEqual(collect.call_count, 2)
        close.assert_called_once()
        self.assertEqual(meta["moomoo_method"], "cur_kline")
        self.assertFalse(df.empty)

    def test_non_connection_error_is_not_retried(self):
        manager = mk.MoomooKlineManager()
        with (
            patch.object(manager, "_ensure_connected_locked", return_value=object()),
            patch.object(manager, "_realtime_flag", return_value=True),
            patch.object(manager, "close") as close,
            patch.object(manager, "_collect_bars", side_effect=RuntimeError("no permission")) as collect,
        ):
            with self.assertRaises(RuntimeError):
                manager.fetch_ohlcv_with_meta("NVDA", period="5d", interval="15m")
        self.assertEqual(collect.call_count, 1)
        close.assert_not_called()
