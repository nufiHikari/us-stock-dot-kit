from contextlib import redirect_stderr, redirect_stdout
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

        with (
            patch.object(moomoo_sync, "check_opend_tcp"),
            patch.object(moomoo_sync, "load_quote_sdk", return_value=("moomoo", FakeModule)),
            patch.object(moomoo_sync.time, "sleep") as sleep,
        ):
            result = moomoo_sync.fetch_moomoo_watchlist(host="127.0.0.1", port=11111)

        self.assertEqual(context.security_calls, ["美股核心", "失败组"])
        sleep.assert_called_once_with(0.25)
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
