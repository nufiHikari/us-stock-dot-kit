import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient

from tvdot import local_agents, moomoo_opend

with patch("dotenv.load_dotenv"):
    from tvdot import web_server


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class _FakeProcess:
    def __init__(self, pid: int = 4321, exit_code: int | None = None):
        self.pid = pid
        self._exit_code = exit_code

    def poll(self):
        return self._exit_code


class OpendDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(moomoo_opend, "DEFAULT_SEARCH_DIRS", ()))

    def test_discovers_gui_and_cli_executables_with_gui_first(self):
        gui = _make_executable(
            self.directory / "gui" / "moomoo_OpenD-GUI_10.11.7108_Ubuntu18.04.AppImage"
        )
        cli = _make_executable(self.directory / "cli" / "OpenD")
        futu = _make_executable(self.directory / "cli" / "FutuOpenD")
        _make_executable(self.directory / "cli" / "UnrelatedTool")
        ignored = self.directory / "cli" / "OpenD-nonexec"
        ignored.write_text("not executable", encoding="utf-8")

        found = moomoo_opend.discover_opend_binaries(str(self.directory))
        paths = [item["path"] for item in found]
        self.assertEqual(found[0]["path"], str(gui.resolve()))
        self.assertEqual(found[0]["mode"], "gui")
        self.assertIn(str(cli.resolve()), paths)
        self.assertIn(str(futu.resolve()), paths)
        self.assertNotIn(str(ignored.resolve()), paths)
        self.assertTrue(all(item["mode"] in {"gui", "cli"} for item in found))

    def test_respects_recursion_depth(self):
        shallow = _make_executable(self.directory / "a" / "b" / "OpenD")
        deep = _make_executable(self.directory / "a" / "b" / "c" / "d" / "OpenD")
        found = moomoo_opend.discover_opend_binaries(str(self.directory))
        paths = [item["path"] for item in found]
        self.assertIn(str(shallow.resolve()), paths)
        self.assertNotIn(str(deep.resolve()), paths)

    def test_custom_file_and_env_path_are_scanned(self):
        custom = _make_executable(self.directory / "custom" / "OpenD")
        env_binary = _make_executable(self.directory / "envdir" / "FutuOpenD")
        with patch.dict(os.environ, {"MOOMOO_OPEND_PATH": str(env_binary.parent)}):
            found = moomoo_opend.discover_opend_binaries(str(custom))
        paths = [item["path"] for item in found]
        self.assertIn(str(custom.resolve()), paths)
        self.assertIn(str(env_binary.resolve()), paths)


class OpendXmlTests(unittest.TestCase):
    def test_generate_xml_is_valid_and_contains_no_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested" / "OpenD.xml"
            result = moomoo_opend.generate_opend_xml("127.0.0.1", 11111, "chs", output)
            self.assertEqual(result, output)
            root = ET.fromstring(output.read_text(encoding="utf-8"))
            self.assertEqual(root.tag, "moomoo_opend")
            self.assertEqual(root.findtext("ip"), "127.0.0.1")
            self.assertEqual(root.findtext("api_port"), "11111")
            self.assertEqual(root.findtext("lang"), "chs")
            self.assertEqual(root.findtext("log_level"), "info")
            self.assertEqual(root.findtext("push_proto_type"), "0")
            self.assertEqual(root.findtext("auto_hold_quote_right"), "1")
            text = output.read_text(encoding="utf-8").lower()
            for forbidden in ("password", "pwd", "account", "credential", "passwd"):
                self.assertNotIn(forbidden, text)

    def test_generate_xml_validates_port_and_lang(self):
        with self.assertRaises(ValueError):
            moomoo_opend.generate_opend_xml(port=0)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "OpenD.xml"
            moomoo_opend.generate_opend_xml(port=22222, lang="xx", output_path=output)
            root = ET.fromstring(output.read_text(encoding="utf-8"))
            self.assertEqual(root.findtext("api_port"), "22222")
            self.assertEqual(root.findtext("lang"), "chs")


class OpendProcessTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.opend_dir = self.directory / "moomoo_opend"
        self.opend_dir.mkdir()
        self.pid_path = self.opend_dir / "opend.pid"
        self.log_path = self.opend_dir / "opend.log"
        self.xml_path = self.opend_dir / "OpenD.xml"
        self.login_cache = self.directory / "login" / "F3CNN"
        self.binary = _make_executable(self.directory / "moomoo-opend" / "OpenD")
        self.gui = _make_executable(self.directory / "moomoo-opend" / "OpenD-GUI.AppImage")

        self.enterContext(patch.object(moomoo_opend, "OPEND_DIR", self.opend_dir))
        self.enterContext(patch.object(moomoo_opend, "OPEND_PID_PATH", self.pid_path))
        self.enterContext(patch.object(moomoo_opend, "OPEND_LOG_PATH", self.log_path))
        self.enterContext(patch.object(moomoo_opend, "OPEND_XML_PATH", self.xml_path))
        self.enterContext(patch.object(moomoo_opend, "LOGIN_CACHE_DIR", self.login_cache))
        self.enterContext(patch.object(moomoo_opend, "DEFAULT_SEARCH_DIRS", ()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def _status_patches(self, *, cmdline: str = "", alive: bool = True):
        return (
            patch.object(moomoo_opend, "_probe_tcp", return_value=False),
            patch.object(moomoo_opend, "_pid_alive", return_value=alive),
            patch.object(moomoo_opend, "_read_proc_cmdline", return_value=cmdline),
            patch.object(moomoo_opend.time, "sleep"),
        )

    def test_start_rejects_non_executable_missing_and_wrong_names(self):
        not_exec = self.directory / "OpenD-not-exec"
        not_exec.write_text("x", encoding="utf-8")
        wrong_name = _make_executable(self.directory / "random-tool")
        directory_named_opend = self.directory / "OpenD"
        directory_named_opend.mkdir()
        missing = self.directory / "OpenD-missing"

        with (
            patch.object(moomoo_opend, "_probe_tcp", return_value=False),
            patch.object(moomoo_opend, "subprocess") as subprocess_module,
        ):
            for candidate in (missing, not_exec, wrong_name, directory_named_opend):
                with self.subTest(candidate=candidate):
                    result = moomoo_opend.start_opend(binary_path=str(candidate), mode="cli")
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["status"], "invalid_binary")
            subprocess_module.Popen.assert_not_called()

    def test_start_cli_sets_cwd_library_path_and_records_pid(self):
        process = _FakeProcess(pid=4321)
        with (
            patch.object(moomoo_opend, "_probe_tcp", return_value=False),
            patch.object(moomoo_opend, "_pid_alive", return_value=True),
            patch.object(moomoo_opend, "_read_proc_cmdline", return_value=f"{self.binary}"),
            patch.object(moomoo_opend.time, "sleep"),
            patch.object(moomoo_opend.subprocess, "Popen", return_value=process) as popen,
            patch.dict(os.environ, {"LD_LIBRARY_PATH": "/old/libs"}),
        ):
            result = moomoo_opend.start_opend(
                binary_path=str(self.binary), mode="cli", host="127.0.0.1", port=11111
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "started")
        self.assertEqual(result["pid"], 4321)
        self.assertTrue(self.pid_path.exists())
        self.assertEqual(self.pid_path.read_text(encoding="utf-8").strip(), "4321")
        self.assertTrue(self.xml_path.exists())

        args, kwargs = popen.call_args
        self.assertEqual(args[0], [str(self.binary.resolve())])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["cwd"], str(self.binary.resolve().parent))
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(
            kwargs["env"]["LD_LIBRARY_PATH"],
            f"{self.binary.resolve().parent}{os.pathsep}/old/libs",
        )
        self.assertNotIn("start_new_session", kwargs)

    def test_start_gui_inherits_desktop_env_and_new_session(self):
        process = _FakeProcess(pid=1234)
        desktop_env = {
            "DISPLAY": ":0",
            "WAYLAND_DISPLAY": "wayland-0",
            "XAUTHORITY": "/run/user/1000/Xauthority",
        }
        with (
            patch.object(moomoo_opend, "_probe_tcp", return_value=False),
            patch.object(moomoo_opend, "_pid_alive", return_value=True),
            patch.object(moomoo_opend, "_read_proc_cmdline", return_value=f"{self.gui}"),
            patch.object(moomoo_opend.time, "sleep"),
            patch.object(moomoo_opend.subprocess, "Popen", return_value=process) as popen,
            patch.dict(os.environ, desktop_env, clear=True),
        ):
            result = moomoo_opend.start_opend(binary_path=str(self.gui), mode="gui")
        self.assertTrue(result["ok"])
        args, kwargs = popen.call_args
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertFalse(kwargs["shell"])
        for key, value in desktop_env.items():
            self.assertEqual(kwargs["env"][key], value)
        self.assertNotIn("LD_LIBRARY_PATH", kwargs["env"])

    def test_start_short_circuits_when_gateway_already_running(self):
        with (
            patch.object(moomoo_opend, "_probe_tcp", return_value=True),
            patch.object(moomoo_opend.subprocess, "Popen") as popen,
        ):
            result = moomoo_opend.start_opend(binary_path=str(self.binary))
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "already_running")
        popen.assert_not_called()

    def test_start_reports_immediate_exit_and_cleans_pid(self):
        process = _FakeProcess(pid=5555, exit_code=1)
        with (
            patch.object(moomoo_opend, "_probe_tcp", return_value=False),
            patch.object(moomoo_opend.time, "sleep"),
            patch.object(moomoo_opend.subprocess, "Popen", return_value=process),
        ):
            result = moomoo_opend.start_opend(binary_path=str(self.binary), mode="cli")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "exited")
        self.assertFalse(self.pid_path.exists())

    def test_stop_only_kills_verified_managed_process(self):
        self.pid_path.write_text("987\n", encoding="utf-8")
        with (
            patch.object(moomoo_opend, "_pid_alive", side_effect=[True, False]),
            patch.object(moomoo_opend, "_read_proc_cmdline", return_value=f"{self.binary}"),
            patch.object(moomoo_opend.os, "kill") as kill,
        ):
            result = moomoo_opend.stop_opend()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "stopped")
        kill.assert_called_once_with(987, 15)
        self.assertFalse(self.pid_path.exists())

    def test_stop_refuses_pid_when_cmdline_is_not_opend(self):
        self.pid_path.write_text("987\n", encoding="utf-8")
        with (
            patch.object(moomoo_opend, "_pid_alive", return_value=True),
            patch.object(moomoo_opend, "_read_proc_cmdline", return_value="python tvdot web"),
            patch.object(moomoo_opend.os, "kill") as kill,
        ):
            result = moomoo_opend.stop_opend()
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unsafe_pid")
        kill.assert_not_called()
        self.assertFalse(self.pid_path.exists())

    def test_stop_handles_missing_and_stale_pid(self):
        result = moomoo_opend.stop_opend()
        self.assertEqual(result["status"], "not_running")

        self.pid_path.write_text("987\n", encoding="utf-8")
        with patch.object(moomoo_opend, "_pid_alive", return_value=False):
            result = moomoo_opend.stop_opend()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "stale")
        self.assertFalse(self.pid_path.exists())

    def test_status_reports_all_required_fields_and_log_tail(self):
        self.login_cache.mkdir(parents=True)
        self.log_path.write_text("\n".join(f"line-{i}" for i in range(30)), encoding="utf-8")
        with (
            patch.object(moomoo_opend, "_probe_tcp", return_value=True),
            patch.object(
                moomoo_opend,
                "_managed_process_info",
                return_value=(True, 321, "cli", str(self.binary)),
            ),
            patch.object(
                moomoo_opend,
                "discover_opend_binaries",
                return_value=[{"path": str(self.binary), "name": "OpenD", "mode": "cli"}],
            ),
            patch.object(
                moomoo_opend,
                "detect_moomoo_sdks",
                return_value={"moomoo": True, "futu": False},
            ),
            patch.object(
                moomoo_opend,
                "get_moomoo_settings",
                return_value={
                    "host": "127.0.0.1",
                    "port": 11111,
                    "opend_path": "",
                },
            ),
        ):
            status = moomoo_opend.get_opend_status()
        for key in (
            "tcp_ready",
            "host",
            "port",
            "managed_running",
            "managed_pid",
            "managed_mode",
            "active_binary",
            "detected_binaries",
            "sdk_installed",
            "has_login_cache",
            "log_tail",
        ):
            self.assertIn(key, status)
        self.assertTrue(status["tcp_ready"])
        self.assertTrue(status["managed_running"])
        self.assertTrue(status["has_login_cache"])
        self.assertEqual(len(status["log_tail"]), 20)
        self.assertEqual(status["log_tail"][-1], "line-29")

    def test_install_sdk_whitelist_and_pip_invocation(self):
        with patch.object(moomoo_opend.subprocess, "run") as run:
            result = moomoo_opend.install_moomoo_sdk("requests")
        self.assertFalse(result["ok"])
        run.assert_not_called()

        completed = SimpleNamespace(returncode=0, stdout="installed", stderr="")
        with (
            patch.object(moomoo_opend.subprocess, "run", return_value=completed) as run,
            patch.object(
                moomoo_opend,
                "detect_moomoo_sdks",
                return_value={"moomoo": True, "futu": False},
            ),
        ):
            result = moomoo_opend.install_moomoo_sdk("moomoo")
        self.assertTrue(result["ok"])
        self.assertEqual(result["package"], "moomoo-api>=8.0.0")
        run.assert_called_once_with(
            [sys.executable, "-m", "pip", "install", "moomoo-api>=8.0.0"],
            capture_output=True,
            text=True,
            timeout=300,
            shell=False,
        )

    def test_install_sdk_reports_pip_failure(self):
        completed = SimpleNamespace(returncode=1, stdout="boom", stderr="network")
        with (
            patch.object(moomoo_opend.subprocess, "run", return_value=completed),
            patch.object(
                moomoo_opend,
                "detect_moomoo_sdks",
                return_value={"moomoo": False, "futu": False},
            ),
        ):
            result = moomoo_opend.install_moomoo_sdk("futu")
        self.assertFalse(result["ok"])
        self.assertEqual(result["package"], "futu-api>=8.0.0")
        self.assertIn("network", result["output"])
        self.assertIn("error", result)


class OpendApiTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env_path = directory / ".env"
        self.env_path.write_bytes(b"# test env\n")
        self.enterContext(patch.object(web_server, "ENV_PATH", self.env_path))
        self.enterContext(
            patch.object(web_server, "WATCHLIST_PATH", directory / "watchlists.json")
        )
        self.enterContext(
            patch.object(web_server, "CHAT_SESSIONS_PATH", directory / "copilot_sessions.json")
        )
        self.enterContext(patch.dict(os.environ, clear=True))
        self.enterContext(patch.object(local_agents.shutil, "which", return_value=None))
        self.client = TestClient(web_server.app)
        self.addCleanup(self.client.close)

    def _status(self):
        return {
            "tcp_ready": False,
            "host": "127.0.0.1",
            "port": 11111,
            "managed_running": False,
            "managed_pid": None,
            "managed_mode": "",
            "active_binary": "",
            "detected_binaries": [
                {"path": "/tmp/OpenD", "name": "OpenD", "mode": "cli"}
            ],
            "sdk_installed": {"moomoo": False, "futu": False},
            "has_login_cache": False,
            "log_tail": [],
        }

    def test_status_endpoint(self):
        with patch.object(web_server, "get_opend_status", return_value=self._status()) as status:
            response = self.client.get("/api/moomoo/opend/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["port"], 11111)
        status.assert_called_once_with()

    def test_start_endpoint_passes_whitelisted_arguments(self):
        expected = {**self._status(), "ok": True, "status": "started", "pid": 123}
        with patch.object(web_server, "start_opend", return_value=expected) as start:
            response = self.client.post(
                "/api/moomoo/opend/start",
                json={
                    "binary_path": "/tmp/OpenD",
                    "mode": "cli",
                    "host": "127.0.0.1",
                    "port": 11111,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(start.call_args.kwargs["binary_path"], "/tmp/OpenD")
        self.assertEqual(start.call_args.kwargs["mode"], "cli")
        self.assertEqual(start.call_args.kwargs["port"], 11111)

    def test_start_endpoint_validates_port_and_mode(self):
        self.assertEqual(
            self.client.post("/api/moomoo/opend/start", json={"port": 0}).status_code, 400
        )
        self.assertEqual(
            self.client.post("/api/moomoo/opend/start", json={"mode": "bad"}).status_code, 400
        )

    def test_stop_endpoint(self):
        expected = {**self._status(), "ok": True, "status": "not_running"}
        with patch.object(web_server, "stop_opend", return_value=expected) as stop:
            response = self.client.post("/api/moomoo/opend/stop")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "not_running")
        stop.assert_called_once_with()

    def test_install_sdk_endpoint_whitelist(self):
        expected = {
            "ok": True,
            "package": "moomoo-api>=8.0.0",
            "output": "ok",
            "sdk_installed": {"moomoo": True, "futu": False},
        }
        with patch.object(web_server, "install_moomoo_sdk", return_value=expected) as install:
            response = self.client.post("/api/moomoo/install-sdk", json={"sdk": "moomoo"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        install.assert_called_once_with("moomoo")
        self.assertEqual(
            self.client.post("/api/moomoo/install-sdk", json={"sdk": "requests"}).status_code,
            400,
        )

    def test_config_endpoint_persists_opend_fields(self):
        response = self.client.post(
            "/api/moomoo/config",
            json={
                "host": "127.0.0.1",
                "port": 11111,
                "sdk": "moomoo",
                "groups": "美股核心",
                "opend_path": "/tmp/OpenD",
                "opend_mode": "cli",
                "us_only": True,
                "equities_only": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        config = response.json()
        self.assertEqual(config["opend_path"], "/tmp/OpenD")
        self.assertEqual(config["opend_mode"], "cli")
        env_text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("MOOMOO_OPEND_PATH=/tmp/OpenD", env_text)
        self.assertIn("MOOMOO_OPEND_MODE=cli", env_text)

        invalid = self.client.post(
            "/api/moomoo/config", json={"port": 11111, "opend_mode": "bad"}
        )
        self.assertEqual(invalid.status_code, 400)

    def test_copilot_opend_intent_is_injected(self):
        self.assertTrue(web_server._detect_opend_intent("检查 Moomoo OpenD 状态"))
        self.assertTrue(web_server._detect_opend_intent("如何启动 opend？"))
        self.assertFalse(web_server._detect_opend_intent("分析 NVDA"))
        self.assertFalse(web_server._detect_opend_intent("检查预警状态"))

        status = self._status()
        with (
            patch.object(web_server, "analyze_symbol", return_value={}),
            patch.object(web_server, "format_analysis_markdown", return_value="规则报告"),
            patch.object(web_server, "get_opend_status", return_value=status),
        ):
            response = self.client.post(
                "/api/agent/chat",
                json={"message": "检查 Moomoo OpenD 状态", "symbol": "NVDA"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Moomoo OpenD 环境诊断", response.text)
        self.assertIn("一键安装 moomoo-api", response.text)
        self.assertIn("done", response.text)


if __name__ == "__main__":
    unittest.main()
