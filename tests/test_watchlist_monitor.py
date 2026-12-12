from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

from tvdot.watchlist import import_manual_watchlist, save_synced_watchlist
from tvdot.watchlist_monitor import format_watchlist_monitor, monitor_watchlist


class WatchlistMonitorTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name) / "watchlists.json"
        self.state = Path(directory.name) / "monitor.sqlite3"
        import_manual_watchlist("核心", "NVDA,AMD", store_path=self.store)
        save_synced_watchlist(
            {"海外": {"items": [{"symbol": "0700", "raw_code": "HK.00700", "market": "HK"}]}},
            sync_meta={},
            replace=False,
            store_path=self.store,
        )

    def run_scan(self, at, **kwargs):
        return monitor_watchlist(
            now=datetime.fromisoformat(at),
            store_path=self.store,
            state_path=self.state,
            strategy="all",
            expr="CLOSE > 90",
            **kwargs,
        )

    @staticmethod
    def bars(symbol, **kwargs):
        if symbol == "AMD":
            return pd.DataFrame(), {}
        previous = pd.date_range("2026-11-25 14:30", periods=26, freq="15min")
        today = pd.date_range("2026-11-27 14:30", periods=17, freq="15min")
        prices = [100.0] * len(previous) + [100.0] * 6 + [20.0] * 11
        return (
            pd.DataFrame(
                {"Open": prices, "High": prices, "Low": prices, "Close": prices, "Volume": 100},
                index=previous.append(today),
            ),
            {"source_used": "yfinance"},
        )

    @patch("tvdot.watchlist_monitor.fetch_ohlcv_with_meta")
    def test_holiday_early_close_and_incomplete_first_bar_skip_fetch(self, fetch):
        times = {
            "2026-11-26T12:00:00-05:00": "market_closed",
            "2026-11-27T13:00:00-05:00": "market_closed",
            "2026-11-27T09:44:59-05:00": "awaiting_first_bar",
            "2026-07-06T09:20:00-04:00": "market_closed",
        }
        for at, status in times.items():
            with self.subTest(at=at):
                report = self.run_scan(at)
                self.assertEqual(report["status"], status)
                self.assertTrue(format_watchlist_monitor(report).startswith("NO_WATCHLIST_ALERTS"))
        fetch.assert_not_called()

    def test_closed_bars_group_and_concurrent_deduplication(self):
        at = "2026-11-27T11:05:00-05:00"
        with patch("tvdot.watchlist_monitor.fetch_ohlcv_with_meta", side_effect=self.bars) as fetch:
            preview = self.run_scan(at, group="核心", preview=True)
            self.assertFalse(self.state.exists())
            self.assertEqual(preview["alerts"][0]["bar_end_et"], "2026-11-27T11:00:00-05:00")
            self.assertEqual(preview["alerts"][0]["close"], 100)
            self.assertEqual(preview["alerts"][0]["source"], "yfinance")
            self.assertEqual(set(preview["skipped"]), {"AMD"})
            with ThreadPoolExecutor(max_workers=2) as pool:
                reports = list(pool.map(self.run_scan, [at, at]))
            self.assertEqual(sum(len(report["alerts"]) for report in reports), 1)
            self.assertEqual({call.args[0] for call in fetch.call_args_list}, {"NVDA", "AMD"})
            self.assertTrue(all(call.kwargs["usage"] == "batch" for call in fetch.call_args_list))

    def test_cooldown_on_new_bar_and_same_bar_dedup(self):
        with patch("tvdot.watchlist_monitor.fetch_ohlcv_with_meta", side_effect=self.bars):
            self.assertEqual(len(self.run_scan("2026-11-27T10:35:00-05:00")["alerts"]), 1)
            during_cooldown = self.run_scan("2026-11-27T10:52:00-05:00")
            self.assertEqual(during_cooldown["matched"], 1)
            self.assertEqual(during_cooldown["alerts"], [])
            after_cooldown = self.run_scan("2026-11-27T10:52:00-05:00", cooldown_minutes=0)
            self.assertEqual(len(after_cooldown["alerts"]), 1)
            same_bar = self.run_scan("2026-11-27T10:54:00-05:00", cooldown_minutes=0)
            self.assertEqual(same_bar["alerts"], [])

    @patch("tvdot.watchlist_monitor.fetch_ohlcv_with_meta")
    def test_data_failure_and_invalid_expression_are_distinct_from_no_match(self, fetch):
        at = "2026-11-27T11:00:00-05:00"
        with self.assertRaisesRegex(ValueError, "Unknown filter variable"):
            monitor_watchlist(expr="True or TYPO > 1", now=datetime.fromisoformat(at))
        fetch.assert_not_called()
        fetch.return_value = pd.DataFrame(), {}
        report = self.run_scan(at)
        self.assertEqual(report["status"], "data_unavailable")
        self.assertTrue(format_watchlist_monitor(report).startswith("WATCHLIST_SCAN_FAILED"))
        self.assertFalse(self.state.exists())
