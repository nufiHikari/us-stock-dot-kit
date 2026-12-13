import asyncio
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.util
from io import StringIO
import json
import os
import sys
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import pandas as pd

from fastapi.testclient import TestClient

from tvdot import cli, local_agents, market_data, moomoo_sync, watchlist

with patch("dotenv.load_dotenv"):
    from tvdot import web_server


class WatchlistNormalizeTests(unittest.TestCase):
    def test_us_prefixed_codes_are_normalized(self):
        self.assertEqual(watchlist.normalize_moomoo_code("US.NVDA"), ("NVDA", "US", None))
        self.assertEqual(watchlist.normalize_moomoo_code("US.BRK.B"), ("BRK-B", "US", None))
        self.assertEqual(watchlist.normalize_moomoo_code(" brk.b "), ("BRK-B", "US", None))

    def test_non_us_and_invalid_codes_are_skipped(self):
        self.assertEqual(watchlist.normalize_moomoo_code("HK.00700"), (None, "HK", "non_us"))
        self.assertEqual(watchlist.normalize_moomoo_code("US..SPX"), (None, "US", "invalid"))
        self.assertEqual(watchlist.normalize_moomoo_code("US..DJI"), (None, "US", "invalid"))
        self.assertEqual(watchlist.normalize_moomoo_code("   "), (None, None, "invalid"))

    def test_non_equity_codes_are_skipped(self):
        self.assertEqual(
            watchlist.normalize_moomoo_code("US.SPX", stock_type="IDX"),
            (None, "US", "non_equity"),
        )
        self.assertEqual(
            watchlist.normalize_moomoo_code("US.AAPL261218C00250000"),
            (None, "US", "non_equity"),
        )
        self.assertEqual(
            watchlist.normalize_moomoo_code("US.NVDA", stock_type="OPTION"),
            (None, "US", "non_equity"),
        )
        self.assertEqual(
            watchlist.normalize_moomoo_code("US.NVDA", stock_type="STOCK"),
            ("NVDA", "US", None),
        )
        self.assertEqual(
            watchlist.normalize_moomoo_code("US.SPY", stock_type="etf"),
            ("SPY", "US", None),
        )

    def test_filter_flags_can_include_non_us_and_derivatives(self):
        self.assertEqual(
            watchlist.normalize_moomoo_code("HK.00700", us_only=False),
            ("00700", "HK", None),
        )
        self.assertEqual(
            watchlist.normalize_moomoo_code(
                "US.AAPL261218C00250000", equities_only=False
            ),
            ("AAPL261218C00250000", "US", None),
        )


class WatchlistParseTests(unittest.TestCase):
    def test_parse_mixed_separators_and_dedupe(self):
        items = watchlist.parse_manual_symbols(
            "NVDA, US.BRK.B\nspy;AAPL MSFT\nbrk-b\nNVDA\n"
        )
        self.assertEqual([item["symbol"] for item in items], ["NVDA", "BRK-B", "SPY", "AAPL", "MSFT"])
        self.assertEqual(items[0]["market"], "US")
        self.assertEqual(items[0]["stock_type"], "UNKNOWN")
        self.assertEqual(items[0]["raw_code"], "NVDA")

    def test_parse_csv_with_symbol_header(self):
        text = "symbol,name\nNVDA,英伟达\nBRK.B,伯克希尔\n"
        items = watchlist.parse_manual_symbols(text)
        self.assertEqual([item["symbol"] for item in items], ["NVDA", "BRK-B"])

    def test_parse_csv_without_header_uses_first_column(self):
        items = watchlist.parse_manual_symbols("NVDA,英伟达\nSPY,标普500 ETF\n")
        self.assertEqual([item["symbol"] for item in items], ["NVDA", "SPY"])

    def test_parse_skips_options_and_invalid(self):
        items = watchlist.parse_manual_symbols("AAPL261218C00250000 US..SPX OK")
        self.assertEqual([item["symbol"] for item in items], ["OK"])


class WatchlistStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store_path = self.directory / "outputs" / "watchlists.json"

    def _groups(self, symbols, group_type="CUSTOM"):
        return {
            "美股核心": {
                "group_type": group_type,
                "source": "moomoo",
                "items": [
                    {
                        "symbol": symbol,
                        "raw_code": f"US.{symbol}",
                        "name": symbol,
                        "market": "US",
                        "stock_type": "STOCK",
                    }
                    for symbol in symbols
                ],
            }
        }

    def test_missing_or_broken_store_returns_empty_structure(self):
        empty = watchlist.load_watchlist(self.store_path)
        self.assertEqual(empty["version"], 1)
        self.assertEqual(empty["active_group"], "ALL")
        self.assertEqual(empty["groups"], {})
        self.assertEqual(watchlist.get_watchlist_symbols(store_path=self.store_path), [])

        self.store_path.parent.mkdir(parents=True)
        self.store_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(watchlist.load_watchlist(self.store_path)["groups"], {})

    def test_save_sync_computes_diff_and_writes_json(self):
        first = watchlist.save_synced_watchlist(
            self._groups(["NVDA", "INTC"]),
            sync_meta={"source": "moomoo", "host": "127.0.0.1", "port": 11111,
                       "skipped": {"non_us": 1}, "warnings": ["w"]},
            store_path=self.store_path,
        )
        self.assertEqual(first["last_sync"]["added"], ["NVDA", "INTC"])
        self.assertEqual(first["last_sync"]["removed"], [])
        self.assertEqual(first["last_sync"]["skipped"]["non_us"], 1)
        self.assertEqual(first["last_sync"]["warnings"], ["w"])

        second = watchlist.save_synced_watchlist(
            self._groups(["PLTR", "NVDA"]),
            sync_meta={"source": "moomoo"},
            store_path=self.store_path,
        )
        self.assertEqual(second["last_sync"]["added"], ["PLTR"])
        self.assertEqual(second["last_sync"]["removed"], ["INTC"])
        self.assertEqual(watchlist.get_watchlist_symbols(store_path=self.store_path), ["PLTR", "NVDA"])

        stored = json.loads(self.store_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["version"], 1)
        self.assertEqual(stored["groups"]["美股核心"]["source"], "moomoo")

    def test_save_sync_append_keeps_other_groups(self):
        watchlist.save_synced_watchlist(self._groups(["NVDA"]), sync_meta={}, store_path=self.store_path)
        watchlist.save_synced_watchlist(
            self._groups(["AMD"]),
            sync_meta={},
            replace=False,
            store_path=self.store_path,
        )
        self.assertEqual(watchlist.get_watchlist_symbols(store_path=self.store_path), ["NVDA", "AMD"])

    def test_snapshot_aggregates_groups_and_active_group(self):
        watchlist.save_synced_watchlist(self._groups(["NVDA", "AMD"]), sync_meta={}, store_path=self.store_path)
        watchlist.import_manual_watchlist("手动自选", "PLTR, AMD", store_path=self.store_path)
        snapshot = watchlist.get_watchlist_snapshot(store_path=self.store_path)
        self.assertEqual(snapshot["group_names"], ["美股核心", "手动自选"])
        self.assertEqual(snapshot["all_symbols"], ["NVDA", "AMD", "PLTR"])
        self.assertEqual(snapshot["counts"], {"groups": 2, "symbols": 3, "active": 3})

        snapshot = watchlist.get_watchlist_snapshot(store_path=self.store_path, group="手动自选")
        self.assertEqual(snapshot["active_symbols"], ["PLTR", "AMD"])

    def test_import_merges_or_replaces_group(self):
        watchlist.import_manual_watchlist("手动自选", "NVDA,AMD", store_path=self.store_path)
        watchlist.import_manual_watchlist("手动自选", "AMD,PLTR", store_path=self.store_path)
        self.assertEqual(
            watchlist.get_watchlist_symbols("手动自选", self.store_path), ["NVDA", "AMD", "PLTR"]
        )
        watchlist.import_manual_watchlist(
            "手动自选", "SPY", replace=True, store_path=self.store_path
        )
        self.assertEqual(watchlist.get_watchlist_symbols("手动自选", self.store_path), ["SPY"])

    def test_default_manual_group_name(self):
        watchlist.import_manual_watchlist("", "NVDA", store_path=self.store_path)
        self.assertIn(watchlist.DEFAULT_MANUAL_GROUP, watchlist.load_watchlist(self.store_path)["groups"])

    def test_set_active_group_validates_and_persists(self):
        watchlist.import_manual_watchlist("手动自选", "NVDA", store_path=self.store_path)
        payload = watchlist.set_active_group("手动自选", store_path=self.store_path)
        self.assertEqual(payload["active_group"], "手动自选")
        self.assertEqual(watchlist.load_watchlist(self.store_path)["active_group"], "手动自选")
        watchlist.set_active_group("ALL", store_path=self.store_path)
        self.assertEqual(watchlist.load_watchlist(self.store_path)["active_group"], "ALL")
        with self.assertRaises(ValueError):
            watchlist.set_active_group("不存在", store_path=self.store_path)

    def test_symbols_group_filter_unknown_returns_empty(self):
        watchlist.save_synced_watchlist(self._groups(["NVDA"]), sync_meta={}, store_path=self.store_path)
        self.assertEqual(watchlist.get_watchlist_symbols("不存在", self.store_path), [])
        self.assertEqual(watchlist.get_watchlist_symbols("ALL", self.store_path), ["NVDA"])
        snapshot = watchlist.get_watchlist_snapshot(store_path=self.store_path, group="不存在")
        self.assertEqual(snapshot["active_symbols"], [])


if __name__ == "__main__":
    unittest.main()


class _FakeGroupType:
    ALL = "ALL"


class _FakeModule:
    RET_OK = 0
    UserSecurityGroupType = _FakeGroupType


class _FakeContext:
    def __init__(self):
        self.closed = False
        self.group_calls = []
        self.security_calls = []

    def get_user_security_group(self, group_type=None):
        return 0, pd.DataFrame(
            [
                {"group_name": "美股核心", "group_type": "CUSTOM"},
                {"group_name": "失败组", "group_type": "SYSTEM"},
            ]
        )

    def get_user_security(self, group_name):
        self.security_calls.append(group_name)
        if group_name == "失败组":
            raise RuntimeError("group denied")
        return 0, pd.DataFrame(
            [
                {"code": "US.NVDA", "name": "英伟达", "stock_type": "STOCK"},
                {"code": "US.BRK.B", "name": "伯克希尔-B", "stock_type": "STOCK"},
                {"code": "US.AAPL261218C00250000", "name": "期权", "stock_type": "OPTION"},
                {"code": "HK.00700", "name": "腾讯", "stock_type": "STOCK"},
                {"code": "US..SPX", "name": "指数", "stock_type": "IDX"},
                {"code": "US.NVDA", "name": "重复", "stock_type": "STOCK"},
            ]
        )

    def close(self):
        self.closed = True


class MoomooSyncDetectionTests(unittest.TestCase):
    def test_detect_sdks_uses_find_spec_without_import(self):
        def fake_find_spec(name):
            return object() if name == "moomoo" else None

        with patch.object(moomoo_sync.importlib.util, "find_spec", side_effect=fake_find_spec):
            self.assertEqual(moomoo_sync.detect_moomoo_sdks(), {"moomoo": True, "futu": False})

    def test_settings_defaults_and_parsing(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = moomoo_sync.get_moomoo_settings()
        self.assertEqual(settings["host"], "127.0.0.1")
        self.assertEqual(settings["port"], 11111)
        self.assertEqual(settings["sdk"], "moomoo")
        self.assertEqual(settings["groups"], [])
        self.assertTrue(settings["us_only"])
        self.assertTrue(settings["equities_only"])

        with patch.dict(
            os.environ,
            {
                "MOOMOO_HOST": "192.168.1.9",
                "MOOMOO_PORT": "12345",
                "MOOMOO_SDK": "auto",
                "MOOMOO_GROUPS": "美股核心, 手动自选",
                "MOOMOO_US_ONLY": "false",
                "MOOMOO_EQUITIES_ONLY": "0",
            },
            clear=True,
        ):
            settings = moomoo_sync.get_moomoo_settings()
        self.assertEqual(settings["host"], "192.168.1.9")
        self.assertEqual(settings["port"], 12345)
        self.assertEqual(settings["sdk"], "auto")
        self.assertEqual(settings["groups"], ["美股核心", "手动自选"])
        self.assertFalse(settings["us_only"])
        self.assertFalse(settings["equities_only"])

    def test_load_sdk_is_lazy_and_reports_install_hint(self):
        with patch.object(moomoo_sync.importlib, "import_module", side_effect=ImportError("missing")):
            with self.assertRaises(RuntimeError) as ctx:
                moomoo_sync.load_quote_sdk("moomoo")
        self.assertIn("moomoo-api", str(ctx.exception))

        fake_futu = object()
        calls = []

        def fake_import(name):
            calls.append(name)
            if name == "moomoo":
                raise ImportError("missing")
            return fake_futu

        with patch.object(moomoo_sync.importlib, "import_module", side_effect=fake_import):
            self.assertEqual(moomoo_sync.load_quote_sdk("auto"), ("futu", fake_futu))
        self.assertEqual(calls, ["moomoo", "futu"])

    def test_tcp_precheck_fails_fast_with_chinese_hint(self):
        with patch.object(moomoo_sync.socket, "create_connection", side_effect=OSError("refused")) as connect:
            with self.assertRaises(ConnectionError) as ctx:
                moomoo_sync.check_opend_tcp("127.0.0.1", 11111)
        self.assertIn("Moomoo OpenD", str(ctx.exception))
        connect.assert_called_once_with(("127.0.0.1", 11111), timeout=2.0)

        with patch.object(moomoo_sync.socket, "create_connection") as connect:
            moomoo_sync.check_opend_tcp("127.0.0.1", 11111)
        connect.return_value.__enter__.assert_called_once()
        connect.return_value.__exit__.assert_called_once()

    def test_invalid_port_rejected(self):
        with self.assertRaises(ValueError):
            moomoo_sync.check_opend_tcp("127.0.0.1", 0)
        with self.assertRaises(ValueError):
            moomoo_sync.check_opend_tcp("127.0.0.1", 70000)


class MoomooSyncConnectionTests(unittest.TestCase):
    def test_connection_returns_groups_and_closes_context(self):
        context = _FakeContext()

        class FakeModule:
            RET_OK = 0
            UserSecurityGroupType = _FakeGroupType

            @staticmethod
            def OpenQuoteContext(host, port):
                self.assertEqual((host, port), ("127.0.0.1", 11111))
                return context

        with (
            patch.object(moomoo_sync, "check_opend_tcp") as tcp,
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", FakeModule)),
        ):
            result = moomoo_sync.test_moomoo_connection(host="127.0.0.1", port=11111, sdk="moomoo")
        tcp.assert_called_once_with("127.0.0.1", 11111)
        self.assertTrue(result["ok"])
        self.assertEqual(result["sdk_used"], "moomoo")
        self.assertEqual(
            result["groups"],
            [
                {"group_name": "美股核心", "group_type": "CUSTOM"},
                {"group_name": "失败组", "group_type": "SYSTEM"},
            ],
        )
        self.assertTrue(context.closed)
        self.assertGreaterEqual(result["latency_ms"], 0)

    def test_connection_error_still_closes_context(self):
        context = _FakeContext()
        context.get_user_security_group = lambda group_type=None: (1, "access denied")

        class FakeModule:
            RET_OK = 0
            UserSecurityGroupType = _FakeGroupType

            @staticmethod
            def OpenQuoteContext(host, port):
                return context

        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", FakeModule)),
        ):
            result = moomoo_sync.test_moomoo_connection()
        self.assertFalse(result["ok"])
        self.assertIn("access denied", result["error"])
        self.assertTrue(context.closed)

    def test_connection_tcp_failure_returns_ok_false(self):
        with (
            patch.object(moomoo_sync, "check_opend_tcp", side_effect=ConnectionError("无法连接 Moomoo OpenD")),
            patch.object(moomoo_sync, "load_quote_sdk") as load,
        ):
            result = moomoo_sync.test_moomoo_connection()
        self.assertFalse(result["ok"])
        self.assertIn("OpenD", result["error"])
        load.assert_not_called()


class MoomooSyncFetchTests(unittest.TestCase):
    def test_fetch_normalizes_filters_and_tolerates_group_failure(self):
        context = _FakeContext()

        class FakeModule:
            RET_OK = 0
            UserSecurityGroupType = _FakeGroupType

            @staticmethod
            def OpenQuoteContext(host, port):
                return context

        sleeps = []
        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", FakeModule)),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                host="127.0.0.1",
                port=11111,
                groups=["美股核心", "失败组"],
                sleep_fn=sleeps.append,
            )

        self.assertEqual(context.security_calls, ["美股核心", "失败组"])
        self.assertEqual(sleeps, [0.25])
        self.assertTrue(context.closed)
        self.assertEqual(result["skipped"], {"non_us": 1, "non_equity": 1, "invalid": 1})
        self.assertEqual(result["group_count"], 1)
        items = result["groups"]["美股核心"]["items"]
        self.assertEqual([item["symbol"] for item in items], ["NVDA", "BRK-B"])
        self.assertEqual(items[0]["raw_code"], "US.NVDA")
        self.assertEqual(items[1]["name"], "伯克希尔-B")
        self.assertTrue(any("分组 失败组 拉取失败" in warning for warning in result["warnings"]))
        self.assertEqual(result["source"], "moomoo")

    def test_fetch_filters_requested_groups_and_warns_missing(self):
        context = _FakeContext()

        class FakeModule:
            RET_OK = 0
            UserSecurityGroupType = _FakeGroupType

            @staticmethod
            def OpenQuoteContext(host, port):
                return context

        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", FakeModule)),
            patch.object(moomoo_sync.time, "sleep"),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(groups=["美股核心", "不存在"])
        self.assertEqual(context.security_calls, ["美股核心"])
        self.assertIn("美股核心", result["groups"])
        self.assertTrue(any("未找到分组 不存在" in warning for warning in result["warnings"]))

    def test_fetch_can_include_non_us_and_derivatives(self):
        context = _FakeContext()

        class FakeModule:
            RET_OK = 0
            UserSecurityGroupType = _FakeGroupType

            @staticmethod
            def OpenQuoteContext(host, port):
                return context

        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", FakeModule)),
            patch.object(moomoo_sync.time, "sleep"),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                groups=["美股核心"], us_only=False, equities_only=False
            )
        symbols = [item["symbol"] for item in result["groups"]["美股核心"]["items"]]
        self.assertIn("00700", symbols)
        self.assertIn("AAPL261218C00250000", symbols)
        self.assertEqual(result["skipped"]["non_us"], 0)


class WatchlistResolveTests(unittest.TestCase):
    def test_watchlist_universe_uses_local_symbols_and_preserves_group_case(self):
        with patch.object(
            market_data, "get_watchlist_symbols", return_value=["NVDA", "AMD"]
        ) as symbols:
            self.assertEqual(market_data.resolve_symbols("watchlist"), ["NVDA", "AMD"])
            symbols.assert_called_with(None)
            self.assertEqual(
                market_data.resolve_symbols("watchlist:美股核心"), ["NVDA", "AMD"]
            )
            symbols.assert_called_with("美股核心")
            self.assertEqual(
                market_data.resolve_symbols("WATCHLIST"), ["NVDA", "AMD"]
            )

    def test_empty_watchlist_raises_friendly_error(self):
        with patch.object(market_data, "get_watchlist_symbols", return_value=[]):
            with self.assertRaises(ValueError) as ctx:
                market_data.resolve_symbols("watchlist")
        self.assertIn("本地自选股列表为空", str(ctx.exception))


class WebMoomooApiTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env_path = directory / ".env"
        self.env_path.write_bytes(b"# Moomoo config\n")
        self.watchlist_path = directory / "watchlists.json"
        self.chat_sessions_path = directory / "copilot_sessions.json"
        self.enterContext(patch.object(web_server, "ENV_PATH", self.env_path))
        self.enterContext(patch.object(web_server, "WATCHLIST_PATH", self.watchlist_path))
        self.enterContext(patch.object(web_server, "CHAT_SESSIONS_PATH", self.chat_sessions_path))
        self.enterContext(patch.dict(os.environ, clear=True))
        self.enterContext(patch.object(local_agents.shutil, "which", return_value=None))
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def _groups(self, symbols=("NVDA", "AMD")):
        return {
            "美股核心": {
                "group_type": "CUSTOM",
                "source": "moomoo",
                "items": [
                    {
                        "symbol": symbol,
                        "raw_code": f"US.{symbol}",
                        "name": symbol,
                        "market": "US",
                        "stock_type": "STOCK",
                    }
                    for symbol in symbols
                ],
            }
        }

    def test_config_get_validation_and_persist(self):
        cfg = self.client.get("/api/moomoo/config").json()
        self.assertEqual(cfg["host"], "127.0.0.1")
        self.assertEqual(cfg["port"], 11111)
        self.assertEqual(cfg["sdk"], "moomoo")
        self.assertIn("moomoo", cfg["sdk_installed"])
        self.assertIn("futu", cfg["sdk_installed"])

        self.assertEqual(
            self.client.post("/api/moomoo/config", json={"port": 0}).status_code, 400
        )
        self.assertEqual(
            self.client.post("/api/moomoo/config", json={"sdk": "bad"}).status_code, 400
        )

        response = self.client.post(
            "/api/moomoo/config",
            json={
                "host": " 192.168.1.8 ",
                "port": 12345,
                "sdk": "auto",
                "groups": "美股核心, 手动自选",
                "us_only": False,
                "equities_only": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        cfg = response.json()
        self.assertEqual(cfg["host"], "192.168.1.8")
        self.assertEqual(cfg["port"], 12345)
        self.assertEqual(cfg["sdk"], "auto")
        self.assertEqual(cfg["groups"], ["美股核心", "手动自选"])
        self.assertFalse(cfg["us_only"])
        env_text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("MOOMOO_HOST=192.168.1.8", env_text)
        self.assertIn("MOOMOO_PORT=12345", env_text)
        self.assertIn("MOOMOO_GROUPS=美股核心,手动自选", env_text)

    def test_connection_test_uses_unsaved_form_values(self):
        result = {"ok": True, "sdk_used": "moomoo", "groups": [], "latency_ms": 3}
        with patch.object(web_server, "test_moomoo_connection", return_value=result) as probe:
            response = self.client.post(
                "/api/moomoo/test", json={"host": "10.0.0.2", "port": 22222, "sdk": "auto"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        probe.assert_called_once_with(host="10.0.0.2", port=22222, sdk="auto")
        self.assertEqual(self.client.post("/api/moomoo/test", json={"port": 0}).status_code, 400)
        self.assertEqual(
            self.client.post("/api/moomoo/test", json={"sdk": "x"}).status_code, 400
        )

    def test_watchlist_import_and_active_group(self):
        empty = self.client.post(
            "/api/watchlist/import", json={"group_name": "手动自选", "text": "  "}
        )
        self.assertEqual(empty.status_code, 400)

        response = self.client.post(
            "/api/watchlist/import",
            json={"group_name": "手动自选", "text": "NVDA, US.BRK.B\nAAPL"},
        )
        self.assertEqual(response.status_code, 200)
        snapshot = response.json()
        self.assertEqual(snapshot["all_symbols"], ["NVDA", "BRK-B", "AAPL"])
        self.assertEqual(snapshot["counts"]["groups"], 1)

        response = self.client.post(
            "/api/watchlist/import",
            json={"group_name": "第二组", "text": "SPY"},
        )
        self.assertEqual(response.json()["counts"]["groups"], 2)

        response = self.client.post("/api/watchlist/active-group", json={"group_name": "第二组"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["active_group"], "第二组")
        self.assertEqual(response.json()["active_symbols"], ["SPY"])
        self.assertEqual(
            self.client.post("/api/watchlist/active-group", json={"group_name": "不存在"}).status_code,
            400,
        )
        self.assertEqual(self.client.get("/api/watchlist").json()["active_group"], "第二组")

    def test_opend_group_whitespace_in_switch_and_screen(self):
        groups = {"Semi ": self._groups(["AMD"])["美股核心"]}
        watchlist.save_synced_watchlist(groups, sync_meta={}, store_path=self.watchlist_path)
        for name in ("Semi ", "Semi"):
            response = self.client.post("/api/watchlist/active-group", json={"group_name": name})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["active_group"], "Semi ")
            self.assertEqual(response.json()["active_symbols"], ["AMD"])

        groups["Semi"] = self._groups(["NVDA"])["美股核心"]
        watchlist.save_synced_watchlist(groups, sync_meta={}, store_path=self.watchlist_path)
        self.assertEqual(self.client.get("/api/watchlist").json()["active_symbols"], ["AMD"])
        with (
            patch.object(
                market_data, "get_watchlist_symbols",
                side_effect=lambda name: watchlist.get_watchlist_symbols(name, self.watchlist_path),
            ),
            patch("tvdot.screener._scan_one", return_value=None) as scan,
        ):
            for name, symbol in (("Semi ", "AMD"), ("Semi", "NVDA")):
                scan.reset_mock()
                response = self.client.get("/api/screen", params={"universe": f"watchlist:{name}"})
                self.assertEqual(response.status_code, 200)
                scan.assert_called_once()
                self.assertEqual(scan.call_args.args[0], symbol)
            response = self.client.get("/api/screen", params={"universe": "watchlist: Semi"})
            self.assertEqual(response.status_code, 400)
            self.assertIn("不唯一", response.json()["detail"])

    def test_sync_saves_snapshot_and_returns_diff(self):
        fetched = {
            "source": "moomoo",
            "host": "127.0.0.1",
            "port": 11111,
            "synced_at_utc": "2026-12-09T03:00:00Z",
            "groups": self._groups(),
            "skipped": {"non_us": 2, "non_equity": 1, "invalid": 0},
            "warnings": ["分组 失败组 拉取失败: denied"],
        }
        with patch.object(web_server, "fetch_moomoo_watchlist", return_value=fetched) as fetch:
            response = self.client.post("/api/watchlist/sync", json={"groups": ["美股核心"]})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["snapshot"]["all_symbols"], ["NVDA", "AMD"])
        self.assertEqual(payload["sync"]["added"], ["NVDA", "AMD"])
        self.assertEqual(payload["sync"]["skipped"]["non_us"], 2)
        self.assertEqual(payload["sync"]["warnings"], ["分组 失败组 拉取失败: denied"])
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["groups"], ["美股核心"])
        self.assertTrue(callable(fetch.call_args.kwargs["progress_cb"]))
        progress = self.client.get("/api/watchlist/sync/progress").json()
        self.assertFalse(progress["running"])
        self.assertEqual(progress["phase"], "done")
        self.assertTrue(self.watchlist_path.exists())

    def test_sync_connection_error_returns_400(self):
        with patch.object(
            web_server,
            "fetch_moomoo_watchlist",
            side_effect=ConnectionError("无法连接 Moomoo OpenD (127.0.0.1:11111)"),
        ):
            response = self.client.post("/api/watchlist/sync", json={})
        self.assertEqual(response.status_code, 400)
        self.assertIn("OpenD", response.json()["detail"])

    def test_screen_accepts_watchlist_universe(self):
        payload = {
            "universe": "watchlist",
            "strategy": "all",
            "expr": None,
            "scanned": 0,
            "matched": 0,
            "note": None,
            "results": [],
        }
        with patch.object(web_server, "screen_us_stocks", return_value=payload) as screen:
            response = self.client.get("/api/screen?universe=watchlist&strategy=all")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(screen.call_args.kwargs["universe"], "watchlist")

        with patch.object(
            web_server,
            "screen_us_stocks",
            side_effect=ValueError("本地自选股列表为空，请先同步 Moomoo 自选股或手动导入代码。"),
        ):
            response = self.client.get("/api/screen?universe=watchlist")
        self.assertEqual(response.status_code, 400)
        self.assertIn("本地自选股列表为空", response.json()["detail"])

    def test_copilot_watchlist_intent_detection(self):
        self.assertEqual(
            web_server._detect_screen_intent("帮我看看我的 Moomoo 自选股表现"),
            (True, "watchlist", "all"),
        )
        self.assertEqual(
            web_server._detect_screen_intent("扫描我的自选股布林带收口"),
            (True, "watchlist", "bb_squeeze"),
        )
        self.assertEqual(
            web_server._detect_screen_intent("在 semis 扫描超卖反弹"),
            (True, "semis", "oversold_bounce"),
        )

    def test_copilot_empty_watchlist_does_not_break_stream(self):
        with (
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "screen_us_stocks") as screen,
        ):
            response = self.client.post(
                "/api/agent/chat",
                json={"message": "帮我看看我的 Moomoo 自选股表现", "symbol": "NVDA"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("本地自选股列表为空", response.text)
        self.assertIn("Moomoo 自选股为空", response.text)
        screen.assert_not_called()
        self.assertIn("done", response.text)

    def test_copilot_non_empty_watchlist_runs_screen(self):
        watchlist.import_manual_watchlist(
            "手动自选", "NVDA,AMD", store_path=self.watchlist_path
        )
        payload = {
            "universe": "watchlist",
            "strategy": "all",
            "expr": None,
            "scanned": 2,
            "matched": 0,
            "note": None,
            "results": [],
        }
        with (
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "screen_us_stocks", return_value=payload) as screen,
        ):
            response = self.client.post(
                "/api/agent/chat",
                json={"message": "扫描我的 Moomoo 自选股", "symbol": "NVDA"},
            )
        self.assertEqual(response.status_code, 200)
        screen.assert_called_once()
        self.assertEqual(screen.call_args.kwargs["universe"], "watchlist")
        self.assertNotIn("本地自选股列表为空", response.text)


class WatchlistCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store_path = self.directory / "watchlists.json"
        self.enterContext(
            patch.object(watchlist, "DEFAULT_WATCHLIST_PATH", self.store_path)
        )
        self.enterContext(patch.dict(os.environ, clear=True))

    def _run(self, argv):
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_import_and_list_json(self):
        code, out, _ = self._run(
            [
                "watchlist",
                "import",
                "--group",
                "手动自选",
                "--symbols",
                "NVDA,US.BRK.B,AAPL",
                "--json",
            ]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["all_symbols"], ["NVDA", "BRK-B", "AAPL"])

        code, out, _ = self._run(["watchlist", "list", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["counts"]["symbols"], 3)

        code, out, _ = self._run(["watchlist", "list", "--group", "手动自选"])
        self.assertEqual(code, 0)
        self.assertIn("| NVDA |", out)
        self.assertIn("Moomoo 自选股", out)

    def test_sync_persists_fetched_groups_and_flags(self):
        fetched = {
            "source": "moomoo",
            "host": "127.0.0.1",
            "port": 11111,
            "synced_at_utc": "2026-12-09T03:00:00Z",
            "groups": {
                "美股核心": {
                    "group_type": "CUSTOM",
                    "source": "moomoo",
                    "items": [
                        {
                            "symbol": "NVDA",
                            "raw_code": "US.NVDA",
                            "name": "英伟达",
                            "market": "US",
                            "stock_type": "STOCK",
                        }
                    ],
                }
            },
            "skipped": {"non_us": 0, "non_equity": 0, "invalid": 0},
            "warnings": [],
        }
        with patch.object(cli, "fetch_moomoo_watchlist", return_value=fetched) as fetch:
            code, out, _ = self._run(
                [
                    "watchlist",
                    "sync",
                    "--group",
                    "美股核心",
                    "--all-markets",
                    "--include-derivatives",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["snapshot"]["all_symbols"], ["NVDA"])
        self.assertEqual(payload["sync"]["added"], ["NVDA"])
        self.assertEqual(fetch.call_args.kwargs["groups"], ["美股核心"])
        self.assertFalse(fetch.call_args.kwargs["us_only"])
        self.assertFalse(fetch.call_args.kwargs["equities_only"])

    def test_sync_connection_error_returns_nonzero(self):
        with patch.object(
            cli, "fetch_moomoo_watchlist", side_effect=ConnectionError("无法连接 Moomoo OpenD")
        ):
            code, out, err = self._run(["watchlist", "sync"])
        self.assertEqual(code, 1)
        self.assertIn("同步失败", err)
        self.assertIn("OpenD", err)

    def test_groups_json_and_failure(self):
        result = {
            "ok": True,
            "sdk_used": "moomoo",
            "host": "127.0.0.1",
            "port": 11111,
            "groups": [{"group_name": "美股核心", "group_type": "CUSTOM"}],
            "latency_ms": 5,
            "error": "",
        }
        with patch.object(cli, "test_moomoo_connection", return_value=result):
            code, out, _ = self._run(["watchlist", "groups", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["groups"][0]["group_name"], "美股核心")

        failed = {**result, "ok": False, "error": "refused"}
        with patch.object(cli, "test_moomoo_connection", return_value=failed):
            code, out, err = self._run(["watchlist", "groups"])
        self.assertEqual(code, 1)
        self.assertIn("连接失败", err)

    def test_screen_universe_accepts_watchlist_group(self):
        payload = {
            "universe": "watchlist:美股核心",
            "strategy": "all",
            "expr": None,
            "scanned": 1,
            "matched": 0,
            "note": None,
            "results": [],
        }
        with patch.object(cli, "screen_us_stocks", return_value=payload) as screen:
            code, out, _ = self._run(
                ["screen", "--universe", "watchlist:美股核心", "--json"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(screen.call_args.kwargs["universe"], "watchlist:美股核心")
        self.assertEqual(json.loads(out)["scanned"], 1)

    def test_screen_empty_watchlist_reports_error(self):
        with patch.object(cli, "screen_us_stocks", side_effect=ValueError("本地自选股列表为空")):
            code, out, err = self._run(["screen", "--universe", "watchlist"])
        self.assertEqual(code, 1)
        self.assertIn("本地自选股列表为空", err)


class MoomooMcpToolTests(unittest.TestCase):
    @staticmethod
    def _load_mcp_server_with_stub():
        fake_mcp = types.ModuleType("mcp")
        fake_server = types.ModuleType("mcp.server")
        fake_fastmcp = types.ModuleType("mcp.server.fastmcp")

        class FakeFastMCP:
            def __init__(self, *args, **kwargs):
                pass

            def tool(self):
                return lambda func: func

            def run(self, *args, **kwargs):
                pass

            def streamable_http_app(self):
                return None

            def sse_app(self):
                return None

        fake_fastmcp.FastMCP = FakeFastMCP
        fake_server.fastmcp = fake_fastmcp
        fake_mcp.server = fake_server
        with patch.dict(
            sys.modules,
            {
                "mcp": fake_mcp,
                "mcp.server": fake_server,
                "mcp.server.fastmcp": fake_fastmcp,
            },
        ):
            return importlib.import_module("tvdot.mcp_server")

    def test_mcp_watchlist_list_and_sync(self):
        mcp_server = self._load_mcp_server_with_stub()

        snapshot = {
            "version": 1,
            "active_group": "ALL",
            "last_sync": {"source": "moomoo", "synced_at_utc": "2026-12-09T03:00:00Z"},
            "groups": {
                "美股核心": {
                    "group_type": "CUSTOM",
                    "source": "moomoo",
                    "items": [
                        {
                            "symbol": "NVDA",
                            "raw_code": "US.NVDA",
                            "name": "英伟达",
                            "market": "US",
                            "stock_type": "STOCK",
                        }
                    ],
                }
            },
            "group_names": ["美股核心"],
            "all_symbols": ["NVDA"],
            "active_symbols": ["NVDA"],
            "counts": {"groups": 1, "symbols": 1, "active": 1},
        }
        with patch.object(mcp_server, "get_watchlist_snapshot", return_value=snapshot) as get:
            text = mcp_server.us_stock_watchlist("list", "美股核心")
        self.assertIn("Moomoo 自选股", text)
        self.assertIn("| NVDA |", text)
        get.assert_called_once_with(group="美股核心")

        fetched = {
            "source": "moomoo",
            "host": "127.0.0.1",
            "port": 11111,
            "synced_at_utc": "2026-12-09T03:00:00Z",
            "groups": snapshot["groups"],
            "skipped": {"non_us": 0, "non_equity": 0, "invalid": 0},
            "warnings": [],
        }
        with (
            patch.object(mcp_server, "get_moomoo_settings", return_value={
                "groups": [], "us_only": True, "equities_only": True
            }),
            patch.object(mcp_server, "fetch_moomoo_watchlist", return_value=fetched) as fetch,
            patch.object(mcp_server, "save_synced_watchlist") as save,
            patch.object(mcp_server, "get_watchlist_snapshot", return_value=snapshot),
        ):
            text = mcp_server.us_stock_watchlist("sync")
        self.assertIn("同步完成", text)
        fetch.assert_called_once_with(groups=[], us_only=True, equities_only=True)
        save.assert_called_once()

    def test_mcp_watchlist_sync_error_is_friendly(self):
        mcp_server = self._load_mcp_server_with_stub()

        with (
            patch.object(mcp_server, "get_moomoo_settings", return_value={
                "groups": [], "us_only": True, "equities_only": True
            }),
            patch.object(
                mcp_server,
                "fetch_moomoo_watchlist",
                side_effect=ConnectionError("无法连接 Moomoo OpenD"),
            ),
        ):
            text = mcp_server.us_stock_watchlist("sync")
        self.assertIn("同步失败", text)
        self.assertIn("OpenD", text)


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class _StaticContext:
    def __init__(self, group_rows, items_by_group, rate_error_group=None, rate_error_times=0):
        self.group_rows = group_rows
        self.items_by_group = items_by_group
        self.rate_error_group = rate_error_group
        self.rate_error_times = rate_error_times
        self.rate_errors_left = rate_error_times
        self.security_calls = []
        self.closed = False

    def get_user_security_group(self, group_type=None):
        return 0, pd.DataFrame(self.group_rows)

    def get_user_security(self, group_name):
        self.security_calls.append(group_name)
        if self.rate_error_group == group_name and self.rate_errors_left > 0:
            self.rate_errors_left -= 1
            return 1, "获取自选股分组频率太高，请求失败，每30秒最多10次。"
        return 0, pd.DataFrame(self.items_by_group.get(group_name, []))

    def close(self):
        self.closed = True


def _static_module(context):
    class FakeModule:
        RET_OK = 0
        UserSecurityGroupType = _FakeGroupType

        @staticmethod
        def OpenQuoteContext(host, port):
            return context

    return FakeModule


def _item(symbol):
    return {"code": f"US.{symbol}", "name": symbol, "stock_type": "STOCK"}


class MoomooSyncRateLimitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_more_than_nine_groups_triggers_sliding_window_wait(self):
        group_rows = [
            {"group_name": f"G{i}", "group_type": "CUSTOM"}
            for i in range(10)
        ]
        items = {f"G{i}": [_item(f"A{i}")] for i in range(10)}
        context = _StaticContext(group_rows, items)
        clock = _Clock()
        progress = []

        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", _static_module(context))),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                include_system_groups=False,
                progress_cb=progress.append,
                sleep_fn=clock.sleep,
                clock_fn=clock.time,
                rate_limit_max_calls=9,
                rate_limit_window_seconds=31.0,
            )

        self.assertEqual(context.security_calls, [f"G{i}" for i in range(10)])
        self.assertEqual(sorted(result["groups"]), [f"G{i}" for i in range(10)])
        self.assertTrue(any(seconds >= 28.0 for seconds in clock.sleeps), clock.sleeps)
        waits = [entry for entry in progress if entry.get("phase") == "rate_limit"]
        self.assertTrue(waits)
        self.assertGreaterEqual(waits[0]["wait_seconds"], 1)
        self.assertIn("限频", waits[0]["message"])
        self.assertEqual(progress[-1]["phase"], "done")
        self.assertTrue(context.closed)

    def test_rate_limit_error_retries_after_cooldown(self):
        context = _StaticContext(
            [{"group_name": "Robotics", "group_type": "CUSTOM"}],
            {"Robotics": [_item("NVDA")]},
            rate_error_group="Robotics",
            rate_error_times=1,
        )
        clock = _Clock()
        progress = []

        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", _static_module(context))),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                include_system_groups=False,
                progress_cb=progress.append,
                sleep_fn=clock.sleep,
                clock_fn=clock.time,
            )

        self.assertEqual(context.security_calls, ["Robotics", "Robotics"])
        self.assertIn("Robotics", result["groups"])
        self.assertEqual(result["groups"]["Robotics"]["items"][0]["symbol"], "NVDA")
        self.assertTrue(any(seconds >= 31.0 for seconds in clock.sleeps), clock.sleeps)
        self.assertTrue(any("冷却" in entry.get("message", "") for entry in progress))
        self.assertEqual(result["warnings"], [])


class MoomooSyncGroupSelectionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def _context(self):
        rows = [
            {"group_name": "美股", "group_type": "SYSTEM"},
            {"group_name": "期权", "group_type": "SYSTEM"},
            {"group_name": "Robotics", "group_type": "CUSTOM"},
            {"group_name": "Power", "group_type": "CUSTOM"},
            {"group_name": "Semi ", "group_type": "CUSTOM"},
            {"group_name": "全部", "group_type": "SYSTEM"},
        ]
        items = {
            "美股": [],
            "期权": [_item("SPY")],
            "Robotics": [_item("NVDA")],
            "Power": [],
            "Semi ": [_item("AMD")],
            "全部": [_item("QQQ")],
        }
        return _StaticContext(rows, items)

    def test_default_mode_custom_first_and_single_us_fallback(self):
        context = self._context()
        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", _static_module(context))),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                groups=None,
                include_system_groups=False,
                sleep_fn=lambda _seconds: None,
            )

        self.assertEqual(context.security_calls, ["Robotics", "Power", "Semi ", "美股"])
        self.assertEqual(list(result["groups"]), ["Robotics", "Power", "Semi "])
        self.assertEqual(result["groups"]["Robotics"]["group_type"], "CUSTOM")
        self.assertEqual(result["groups"]["Power"]["items"], [])
        self.assertNotIn("美股", result["groups"])
        self.assertNotIn("期权", result["groups"])
        self.assertNotIn("全部", result["groups"])

    def test_include_system_groups_keeps_all_system_groups(self):
        context = self._context()
        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", _static_module(context))),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                groups=None,
                include_system_groups=True,
                sleep_fn=lambda _seconds: None,
            )
        self.assertEqual(
            context.security_calls,
            ["Robotics", "Power", "Semi ", "美股", "期权", "全部"],
        )
        self.assertEqual(
            list(result["groups"]),
            ["Robotics", "Power", "Semi ", "期权", "全部"],
        )
        self.assertEqual(result["groups"]["期权"]["group_type"], "SYSTEM")

    def test_requested_group_name_with_whitespace_is_fuzzy_matched(self):
        context = self._context()
        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", _static_module(context))),
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(
                groups=["Semi"], sleep_fn=lambda _seconds: None
            )
        self.assertEqual(context.security_calls, ["Semi "])
        self.assertIn("Semi ", result["groups"])
        self.assertEqual(result["groups"]["Semi "]["items"][0]["symbol"], "AMD")


class WebMoomooProgressGroupTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env_path = directory / ".env"
        self.env_path.write_bytes(b"# test env\n")
        self.watchlist_path = directory / "watchlists.json"
        self.enterContext(patch.object(web_server, "ENV_PATH", self.env_path))
        self.enterContext(patch.object(web_server, "WATCHLIST_PATH", self.watchlist_path))
        self.enterContext(
            patch.object(web_server, "CHAT_SESSIONS_PATH", directory / "copilot_sessions.json")
        )
        self.enterContext(patch.dict(os.environ, clear=True))
        self.enterContext(patch.object(local_agents.shutil, "which", return_value=None))
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def test_progress_endpoint_returns_expected_structure(self):
        response = self.client.get("/api/watchlist/sync/progress")
        self.assertEqual(response.status_code, 200)
        progress = response.json()
        for key in (
            "running",
            "phase",
            "current",
            "total",
            "current_group",
            "synced_groups",
            "failed_groups",
            "wait_seconds",
            "message",
            "updated_at_utc",
        ):
            self.assertIn(key, progress)

    def test_progress_callback_updates_shared_state(self):
        web_server._update_watchlist_sync_progress(
            {
                "running": True,
                "phase": "rate_limit",
                "current": 9,
                "total": 18,
                "current_group": "Robotics",
                "wait_seconds": 24,
                "message": "等待限频恢复 (24s)...",
            }
        )
        progress = self.client.get("/api/watchlist/sync/progress").json()
        self.assertTrue(progress["running"])
        self.assertEqual(progress["phase"], "rate_limit")
        self.assertEqual(progress["current_group"], "Robotics")
        self.assertEqual(progress["wait_seconds"], 24)
        web_server._update_watchlist_sync_progress(
            {"running": False, "phase": "idle", "wait_seconds": 0}
        )

    def test_copilot_matches_custom_group_name_case_insensitively(self):
        watchlist.save_synced_watchlist(
            {
                "Robotics": {
                    "group_type": "CUSTOM",
                    "source": "moomoo",
                    "items": [
                        {
                            "symbol": "NVDA",
                            "raw_code": "US.NVDA",
                            "name": "英伟达",
                            "market": "US",
                            "stock_type": "STOCK",
                        }
                    ],
                },
                "系统分组": {
                    "group_type": "SYSTEM",
                    "source": "moomoo",
                    "items": [
                        {
                            "symbol": "SPY",
                            "raw_code": "US.SPY",
                            "name": "SPY",
                            "market": "US",
                            "stock_type": "ETF",
                        }
                    ],
                },
            },
            sync_meta={},
            store_path=self.watchlist_path,
        )
        payload = {
            "universe": "watchlist:Robotics",
            "strategy": "all",
            "expr": None,
            "scanned": 1,
            "matched": 0,
            "note": None,
            "results": [],
        }
        with (
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "screen_us_stocks", return_value=payload) as screen,
        ):
            response = self.client.post(
                "/api/agent/chat",
                json={"message": "扫描我的自选股 robotics 分组", "symbol": "NVDA"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(screen.call_args.kwargs["universe"], "watchlist:Robotics")
        self.assertIn("识别到自选分组", response.text)

    def test_config_persists_include_system_groups(self):
        response = self.client.post(
            "/api/moomoo/config",
            json={
                "host": "127.0.0.1",
                "port": 11111,
                "sdk": "moomoo",
                "include_system_groups": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["include_system_groups"])
        self.assertIn(
            "MOOMOO_INCLUDE_SYSTEM_GROUPS=true",
            self.env_path.read_text(encoding="utf-8"),
        )


class WatchlistAutoSyncTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env_path = directory / ".env"
        self.env_path.write_bytes(b"# auto sync test env\n")
        self.watchlist_path = directory / "watchlists.json"
        self.enterContext(patch.object(web_server, "ENV_PATH", self.env_path))
        self.enterContext(patch.object(web_server, "WATCHLIST_PATH", self.watchlist_path))
        self.enterContext(
            patch.object(web_server, "CHAT_SESSIONS_PATH", directory / "copilot_sessions.json")
        )
        self.enterContext(patch.dict(os.environ, clear=True))
        self.enterContext(patch.object(local_agents.shutil, "which", return_value=None))
        self.enterContext(
            patch.dict(
                web_server._WATCHLIST_SCHEDULER_STATE,
                {
                    "enabled": True,
                    "interval_minutes": 15,
                    "running": False,
                    "last_run_utc": None,
                    "last_attempt_utc": None,
                    "last_status": "idle",
                    "last_error": "",
                    "last_trigger": "",
                    "next_run_utc": None,
                },
                clear=True,
            )
        )
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def _fetched(self):
        return {
            "source": "moomoo",
            "host": "127.0.0.1",
            "port": 11111,
            "synced_at_utc": "2026-12-10T00:00:00Z",
            "groups": {
                "美股核心": {
                    "group_type": "CUSTOM",
                    "source": "moomoo",
                    "items": [
                        {
                            "symbol": "NVDA",
                            "raw_code": "US.NVDA",
                            "name": "英伟达",
                            "market": "US",
                            "stock_type": "STOCK",
                        }
                    ],
                }
            },
            "skipped": {"non_us": 0, "non_equity": 0, "invalid": 0},
            "warnings": [],
        }

    def test_settings_auto_sync_defaults_and_clamp(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = moomoo_sync.get_moomoo_settings()
        self.assertTrue(settings["auto_sync_enabled"])
        self.assertEqual(settings["auto_sync_interval_minutes"], 15)
        for key in (
            "host",
            "port",
            "sdk",
            "groups",
            "us_only",
            "equities_only",
            "opend_path",
            "opend_mode",
            "include_system_groups",
        ):
            self.assertIn(key, settings)

        with patch.dict(
            os.environ,
            {
                "MOOMOO_WATCHLIST_AUTO_SYNC": "false",
                "MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES": "0",
            },
            clear=True,
        ):
            settings = moomoo_sync.get_moomoo_settings()
        self.assertFalse(settings["auto_sync_enabled"])
        self.assertEqual(settings["auto_sync_interval_minutes"], 1)

        with patch.dict(
            os.environ,
            {"MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES": "9999"},
            clear=True,
        ):
            settings = moomoo_sync.get_moomoo_settings()
        self.assertEqual(settings["auto_sync_interval_minutes"], 1440)

        with patch.dict(
            os.environ,
            {
                "MOOMOO_WATCHLIST_AUTO_SYNC": "yes",
                "MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES": "abc",
            },
            clear=True,
        ):
            settings = moomoo_sync.get_moomoo_settings()
        self.assertTrue(settings["auto_sync_enabled"])
        self.assertEqual(settings["auto_sync_interval_minutes"], 15)

    def test_is_due_uses_latest_valid_reference(self):
        now = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            web_server._is_watchlist_sync_due(
                now, {"enabled": False, "interval_minutes": 15}
            ),
            (False, None),
        )
        self.assertEqual(
            web_server._is_watchlist_sync_due(
                now, {"enabled": True, "interval_minutes": 15}
            ),
            (True, now),
        )

        state = {"enabled": True, "interval_minutes": 15}
        state["last_attempt_utc"] = "2026-12-09T23:50:00Z"
        due, next_run = web_server._is_watchlist_sync_due(now, state)
        self.assertFalse(due)
        self.assertEqual(next_run, datetime(2026, 12, 10, 0, 5, tzinfo=timezone.utc))

        state = {
            "enabled": True,
            "interval_minutes": 15,
            "last_run_utc": "2026-12-09T23:00:00Z",
        }
        due, next_run = web_server._is_watchlist_sync_due(
            now, state, "2026-12-09T23:55:00+00:00"
        )
        self.assertFalse(due)
        self.assertEqual(next_run, datetime(2026, 12, 10, 0, 10, tzinfo=timezone.utc))
        due, _next_run = web_server._is_watchlist_sync_due(
            now, state, "2026-12-09T23:40:00Z"
        )
        self.assertTrue(due)

        due, _next_run = web_server._is_watchlist_sync_due(
            now, {"enabled": True, "interval_minutes": 15, "last_run_utc": "bad"}
        )
        self.assertTrue(due)

    def test_scheduled_once_skips_without_sdk(self):
        with (
            patch.object(
                web_server,
                "detect_moomoo_sdks",
                return_value={"moomoo": False, "futu": False},
            ),
            patch.object(web_server, "check_opend_tcp") as tcp,
            patch.object(web_server, "fetch_moomoo_watchlist") as fetch,
        ):
            result = asyncio.run(
                web_server._run_scheduled_watchlist_sync_once(force=True)
            )
        self.assertEqual(result["status"], "skipped")
        self.assertIn("SDK", result["reason"])
        tcp.assert_not_called()
        fetch.assert_not_called()
        state = web_server._WATCHLIST_SCHEDULER_STATE
        self.assertEqual(state["last_status"], "skipped")
        self.assertEqual(state["last_trigger"], "scheduled")
        self.assertTrue(state["last_attempt_utc"])
        self.assertIn("SDK", state["last_error"])

    def test_scheduled_once_waits_for_cached_sync_interval(self):
        synced_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        self.watchlist_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "active_group": "ALL",
                    "last_sync": {"synced_at_utc": synced_at},
                    "groups": {},
                }
            ),
            encoding="utf-8",
        )
        with (
            patch.object(web_server, "detect_moomoo_sdks") as detect,
            patch.object(web_server, "check_opend_tcp") as tcp,
            patch.object(web_server, "fetch_moomoo_watchlist") as fetch,
        ):
            result = asyncio.run(web_server._run_scheduled_watchlist_sync_once())
        self.assertEqual(result["status"], "not_due")
        detect.assert_not_called()
        tcp.assert_not_called()
        fetch.assert_not_called()

    def test_scheduled_once_skips_when_opend_unreachable(self):
        with (
            patch.object(
                web_server,
                "detect_moomoo_sdks",
                return_value={"moomoo": True, "futu": False},
            ),
            patch.object(
                web_server,
                "check_opend_tcp",
                side_effect=ConnectionError("connection refused"),
            ),
            patch.object(web_server, "fetch_moomoo_watchlist") as fetch,
        ):
            result = asyncio.run(
                web_server._run_scheduled_watchlist_sync_once(force=True)
            )
        self.assertEqual(result["status"], "skipped")
        self.assertIn("OpenD", result["reason"])
        fetch.assert_not_called()
        state = web_server._WATCHLIST_SCHEDULER_STATE
        self.assertEqual(state["last_status"], "skipped")
        self.assertIn("OpenD", state["last_error"])

    def test_scheduled_once_syncs_and_updates_state(self):
        fetched = self._fetched()
        saved = {"last_sync": {"added": ["NVDA"], "removed": []}}
        snapshot = {"all_symbols": ["NVDA"], "counts": {"groups": 1, "symbols": 1}}
        with (
            patch.object(
                web_server,
                "detect_moomoo_sdks",
                return_value={"moomoo": True, "futu": False},
            ),
            patch.object(web_server, "check_opend_tcp") as tcp,
            patch.object(
                web_server, "fetch_moomoo_watchlist", return_value=fetched
            ) as fetch,
            patch.object(
                web_server, "save_synced_watchlist", return_value=saved
            ) as save,
            patch.object(
                web_server, "get_watchlist_snapshot", return_value=snapshot
            ),
        ):
            result = asyncio.run(
                web_server._run_scheduled_watchlist_sync_once(force=True)
            )
        self.assertEqual(result["status"], "ok")
        tcp.assert_called_once_with("127.0.0.1", 11111, timeout=1.0)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["groups"], [])
        self.assertTrue(fetch.call_args.kwargs["us_only"])
        self.assertTrue(fetch.call_args.kwargs["equities_only"])
        self.assertFalse(fetch.call_args.kwargs["include_system_groups"])
        self.assertIsNone(fetch.call_args.kwargs["progress_cb"])
        self.assertTrue(save.call_args.kwargs["replace"])
        state = web_server._WATCHLIST_SCHEDULER_STATE
        self.assertEqual(state["last_status"], "ok")
        self.assertEqual(state["last_trigger"], "scheduled")
        self.assertEqual(state["last_error"], "")
        self.assertEqual(state["last_run_utc"], state["last_attempt_utc"])
        self.assertTrue(state["last_run_utc"])

    def test_scheduled_once_skips_when_lock_busy_without_overwriting(self):
        web_server._WATCHLIST_SYNC_EXEC_LOCK.acquire()
        try:
            with (
                patch.object(
                    web_server,
                    "detect_moomoo_sdks",
                    return_value={"moomoo": True, "futu": False},
                ),
                patch.object(web_server, "check_opend_tcp"),
                patch.object(web_server, "fetch_moomoo_watchlist") as fetch,
            ):
                result = asyncio.run(
                    web_server._run_scheduled_watchlist_sync_once(force=True)
                )
        finally:
            web_server._WATCHLIST_SYNC_EXEC_LOCK.release()
        self.assertEqual(result["status"], "busy")
        fetch.assert_not_called()
        state = web_server._WATCHLIST_SCHEDULER_STATE
        self.assertEqual(state["last_status"], "idle")
        self.assertEqual(state["last_trigger"], "")
        self.assertIsNone(state["last_attempt_utc"])

    def test_scheduled_once_error_is_captured_not_raised(self):
        with (
            patch.object(
                web_server,
                "detect_moomoo_sdks",
                return_value={"moomoo": True, "futu": False},
            ),
            patch.object(web_server, "check_opend_tcp"),
            patch.object(
                web_server,
                "fetch_moomoo_watchlist",
                side_effect=RuntimeError("boom"),
            ),
        ):
            result = asyncio.run(
                web_server._run_scheduled_watchlist_sync_once(force=True)
            )
        self.assertEqual(result["status"], "error")
        self.assertIn("boom", result["error"])
        state = web_server._WATCHLIST_SCHEDULER_STATE
        self.assertEqual(state["last_status"], "error")
        self.assertIn("boom", state["last_error"])
        self.assertEqual(state["last_trigger"], "scheduled")
        self.assertTrue(state["last_attempt_utc"])

    def test_watchlist_get_includes_scheduler(self):
        payload = self.client.get("/api/watchlist").json()
        self.assertIn("scheduler", payload)
        scheduler = payload["scheduler"]
        for key in (
            "enabled",
            "interval_minutes",
            "running",
            "last_run_utc",
            "last_attempt_utc",
            "last_status",
            "last_error",
            "last_trigger",
            "next_run_utc",
        ):
            self.assertIn(key, scheduler)
        self.assertTrue(scheduler["enabled"])
        self.assertEqual(scheduler["interval_minutes"], 15)
        self.assertIsNotNone(scheduler["next_run_utc"])

    def test_scheduler_get_and_post_validation_and_persist(self):
        response = self.client.get("/api/watchlist/scheduler")
        self.assertEqual(response.status_code, 200)
        self.assertIn("next_run_utc", response.json())

        self.assertEqual(
            self.client.post(
                "/api/watchlist/scheduler",
                json={"enabled": True, "interval_minutes": 0},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/watchlist/scheduler",
                json={"enabled": True, "interval_minutes": 1441},
            ).status_code,
            400,
        )

        response = self.client.post(
            "/api/watchlist/scheduler",
            json={"enabled": False, "interval_minutes": 30},
        )
        self.assertEqual(response.status_code, 200)
        scheduler = response.json()
        self.assertFalse(scheduler["enabled"])
        self.assertEqual(scheduler["interval_minutes"], 30)
        self.assertIsNone(scheduler["next_run_utc"])
        env_text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("MOOMOO_WATCHLIST_AUTO_SYNC=false", env_text)
        self.assertIn("MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES=30", env_text)

        response = self.client.post(
            "/api/watchlist/scheduler",
            json={"enabled": True, "interval_minutes": 60},
        )
        scheduler = response.json()
        self.assertTrue(scheduler["enabled"])
        self.assertEqual(scheduler["interval_minutes"], 60)
        self.assertIsNotNone(scheduler["next_run_utc"])

    def test_moomoo_config_does_not_overwrite_omitted_auto_sync_fields(self):
        response = self.client.post(
            "/api/moomoo/config",
            json={"auto_sync_enabled": False, "auto_sync_interval_minutes": 30},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(web_server._WATCHLIST_SCHEDULER_STATE["enabled"])
        self.assertEqual(
            web_server._WATCHLIST_SCHEDULER_STATE["interval_minutes"], 30
        )

        response = self.client.post(
            "/api/moomoo/config", json={"host": "127.0.0.1", "port": 11111}
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(web_server._WATCHLIST_SCHEDULER_STATE["enabled"])
        self.assertEqual(
            web_server._WATCHLIST_SCHEDULER_STATE["interval_minutes"], 30
        )
        env_text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("MOOMOO_WATCHLIST_AUTO_SYNC=false", env_text)
        self.assertIn("MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES=30", env_text)

        self.assertEqual(
            self.client.post(
                "/api/moomoo/config",
                json={"auto_sync_interval_minutes": 1441},
            ).status_code,
            400,
        )

        response = self.client.post(
            "/api/moomoo/config",
            json={"auto_sync_enabled": True, "auto_sync_interval_minutes": 60},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(web_server._WATCHLIST_SCHEDULER_STATE["enabled"])
        self.assertEqual(
            web_server._WATCHLIST_SCHEDULER_STATE["interval_minutes"], 60
        )
        env_text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("MOOMOO_WATCHLIST_AUTO_SYNC=true", env_text)
        self.assertIn("MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES=60", env_text)

    def test_manual_sync_returns_409_when_lock_busy(self):
        web_server._WATCHLIST_SYNC_EXEC_LOCK.acquire()
        try:
            response = self.client.post("/api/watchlist/sync", json={})
        finally:
            web_server._WATCHLIST_SYNC_EXEC_LOCK.release()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["detail"], "自选股正在同步中，请稍候完成再试。"
        )

    def test_manual_sync_resets_scheduler_timer(self):
        fetched = self._fetched()
        saved = {"last_sync": {"added": ["NVDA"], "removed": []}}
        snapshot = {"all_symbols": ["NVDA"], "counts": {"groups": 1, "symbols": 1}}
        with (
            patch.object(
                web_server, "fetch_moomoo_watchlist", return_value=fetched
            ),
            patch.object(
                web_server, "save_synced_watchlist", return_value=saved
            ),
            patch.object(
                web_server, "get_watchlist_snapshot", return_value=snapshot
            ),
        ):
            response = self.client.post("/api/watchlist/sync", json={})
        self.assertEqual(response.status_code, 200)
        self.assertIn("scheduler", response.json()["snapshot"])
        state = web_server._WATCHLIST_SCHEDULER_STATE
        self.assertEqual(state["last_status"], "ok")
        self.assertEqual(state["last_trigger"], "manual")
        self.assertTrue(state["last_run_utc"])
        self.assertTrue(state["last_attempt_utc"])

    def test_web_ui_has_scheduler_controls_and_scripts(self):
        ui_dir = Path(__file__).resolve().parent.parent / "tvdot" / "web_ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        for token in (
            'id="wl-sched-enabled"',
            'id="wl-sched-interval"',
            'id="wl-sched-status"',
            'aria-label="自选股定时同步间隔"',
            "定时同步",
        ):
            self.assertIn(token, html)

        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
        for token in (
            "renderWatchlistScheduler",
            "updateWatchlistScheduler",
            "setInterval(loadWatchlist, 60000)",
            "409",
            'id="wl-sched-enabled"'.replace('id="', "getElementById(\""),
        ):
            self.assertIn(token, app_js)

        css = (ui_dir / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".wl-sched-status", css)
