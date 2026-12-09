"""Local Moomoo OpenD discovery, configuration, process supervision and SDK install.

Security notes:
- Moomoo credentials are never read, stored or forwarded.  Login remains inside
  the official OpenD GUI (QR code / cached login state).
- ``start_opend`` only executes a validated regular executable whose filename
  contains ``OpenD`` and always uses ``shell=False``.
- ``stop_opend`` only terminates the PID recorded by this service after
  verifying that ``/proc/<pid>/cmdline`` mentions ``OpenD``.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from tvdot.moomoo_sync import detect_moomoo_sdks, get_moomoo_settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OPEND_DIR = PROJECT_ROOT / "outputs" / "moomoo_opend"
OPEND_XML_PATH = OPEND_DIR / "OpenD.xml"
OPEND_PID_PATH = OPEND_DIR / "opend.pid"
OPEND_LOG_PATH = OPEND_DIR / "opend.log"
LOGIN_CACHE_DIR = Path.home() / ".com.moomoo.OpenD" / "F3CNN"
DEFAULT_SEARCH_DIRS = (
    "~/Downloads/moomoo-opend",
    "~/Downloads",
    "~/Applications",
    "/opt",
)
MAX_SEARCH_DEPTH = 3
MAX_LOG_LINES = 20
_MANAGE_LOCK = Lock()
_INSTALL_LOCK = Lock()
_ALLOWED_SDK_PACKAGES = {
    "moomoo": "moomoo-api>=8.0.0",
    "futu": "futu-api>=8.0.0",
}


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = text.encode("utf-8")
    temp_path: Path | None = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, delete=False) as temp:
            temp.write(encoded)
            temp.flush()
            os.fsync(temp.fileno())
            temp_path = Path(temp.name)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _classify_opend_binary(name: str) -> str | None:
    low = name.lower()
    if low.endswith(".appimage") and "opend" in low and "gui" in low:
        return "gui"
    if "opend-gui" in low:
        return "gui"
    if low in {"opend", "futuopend"}:
        return "cli"
    return None


def _iter_files(root: Path, max_depth: int = MAX_SEARCH_DEPTH):
    root = Path(root)
    if root.is_file():
        yield root
        return
    if not root.is_dir():
        return
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < max_depth:
                        stack.append((Path(entry.path), depth + 1))
                elif entry.is_file(follow_symlinks=True):
                    yield Path(entry.path)
            except OSError:
                continue


def _discovery_roots(custom_path: str = "") -> list[Path]:
    roots: list[Path] = []
    raw_custom = str(custom_path or "").strip()
    env_path = str(os.getenv("MOOMOO_OPEND_PATH", "") or "").strip()
    explicit = [item for item in (raw_custom, env_path) if item]
    for item in explicit:
        for part in item.split(os.pathsep):
            part = part.strip()
            if part:
                roots.append(Path(part).expanduser())
    for item in DEFAULT_SEARCH_DIRS:
        roots.append(Path(item).expanduser())
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root)
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def discover_opend_binaries(custom_path: str = "") -> list[dict[str, str]]:
    """Discover runnable OpenD binaries, GUI variants first."""

    found: dict[str, dict[str, str]] = {}
    for root in _discovery_roots(custom_path):
        for candidate in _iter_files(root):
            try:
                if not candidate.is_file() or not os.access(candidate, os.X_OK):
                    continue
                resolved = candidate.resolve()
            except OSError:
                continue
            mode = _classify_opend_binary(candidate.name)
            if mode is None:
                continue
            key = str(resolved)
            if key in found:
                continue
            found[key] = {
                "path": str(resolved),
                "name": candidate.name,
                "mode": mode,
            }

    ordered = sorted(
        found.values(),
        key=lambda item: (0 if item["mode"] == "gui" else 1, item["path"].lower()),
    )
    return ordered


def generate_opend_xml(
    host: str = "127.0.0.1",
    port: int = 11111,
    lang: str = "chs",
    output_path: Path | None = None,
) -> Path:
    """Write a Moomoo OpenD v10.11 XML config without any credential fields."""

    clean_host = str(host or "").strip() or "127.0.0.1"
    try:
        clean_port = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"OpenD 端口须为 1..65535 的整数: {port!r}") from exc
    if not 1 <= clean_port <= 65535:
        raise ValueError(f"OpenD 端口须为 1..65535 的整数: {clean_port}")
    clean_lang = str(lang or "chs").strip().lower()
    if clean_lang not in {"chs", "en"}:
        clean_lang = "chs"

    destination = Path(output_path) if output_path is not None else OPEND_XML_PATH
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<moomoo_opend>\n"
        f"  <ip>{xml_escape(clean_host)}</ip>\n"
        f"  <api_port>{clean_port}</api_port>\n"
        f"  <lang>{clean_lang}</lang>\n"
        "  <log_level>info</log_level>\n"
        "  <push_proto_type>0</push_proto_type>\n"
        "  <auto_hold_quote_right>1</auto_hold_quote_right>\n"
        "</moomoo_opend>\n"
    )
    _atomic_write_text(destination, body)
    return destination


def _read_pid() -> int | None:
    try:
        raw = OPEND_PID_PATH.read_text(encoding="utf-8").strip()
        pid = int(raw.splitlines()[0].strip())
        return pid if pid > 0 else None
    except (OSError, ValueError, IndexError):
        return None


def _write_pid(pid: int) -> None:
    _atomic_write_text(OPEND_PID_PATH, f"{int(pid)}\n")


def _remove_pid() -> None:
    try:
        OPEND_PID_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_proc_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()


def _mode_from_path(binary_path: str) -> str:
    name = Path(binary_path).name.lower()
    if name.endswith(".appimage") or "gui" in name:
        return "gui"
    return "cli"


def _managed_process_info() -> tuple[bool, int | None, str, str]:
    pid = _read_pid()
    if pid is None or not _pid_alive(pid):
        return False, None, "", ""
    cmdline = _read_proc_cmdline(pid)
    if not cmdline or "OpenD" not in cmdline:
        return False, None, "", ""
    binary = cmdline.split()[0] if cmdline.split() else ""
    return True, pid, _mode_from_path(binary), binary


def _probe_tcp(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def _tail_log(limit: int = MAX_LOG_LINES) -> list[str]:
    try:
        lines = OPEND_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-limit:]


def _validate_opend_binary(binary_path: str) -> Path:
    raw = str(binary_path or "").strip()
    if not raw:
        raise ValueError("未选择 OpenD 可执行文件。")
    candidate = Path(raw).expanduser()
    try:
        st = candidate.lstat()
    except OSError as exc:
        raise ValueError(f"OpenD 路径不存在或不可访问: {candidate}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"OpenD 路径必须是普通可执行文件: {candidate}")
    if "opend" not in candidate.name.lower():
        raise ValueError(f"OpenD 文件名必须包含 OpenD（忽略大小写）: {candidate.name}")
    if not os.access(candidate, os.X_OK):
        raise ValueError(f"OpenD 文件不可执行: {candidate}")
    return candidate.resolve()


def get_opend_status(
    host: str | None = None,
    port: int | None = None,
    custom_path: str = "",
) -> dict[str, Any]:
    """Return a read-only snapshot of SDK, binaries, gateway and managed process."""

    settings = get_moomoo_settings()
    effective_host = str(host or settings["host"]).strip() or "127.0.0.1"
    try:
        effective_port = int(port if port is not None else settings["port"])
    except (TypeError, ValueError):
        effective_port = settings["port"]
    effective_custom = str(custom_path or settings.get("opend_path") or "").strip()

    managed_running, managed_pid, managed_mode, active_binary = _managed_process_info()
    return {
        "tcp_ready": _probe_tcp(effective_host, effective_port),
        "host": effective_host,
        "port": effective_port,
        "managed_running": managed_running,
        "managed_pid": managed_pid,
        "managed_mode": managed_mode,
        "active_binary": active_binary,
        "detected_binaries": discover_opend_binaries(effective_custom),
        "sdk_installed": detect_moomoo_sdks(),
        "has_login_cache": LOGIN_CACHE_DIR.exists(),
        "log_tail": _tail_log(),
    }


def _status_response(
    *,
    ok: bool,
    status: str,
    host: str | None = None,
    port: int | None = None,
    custom_path: str = "",
    **extra: Any,
) -> dict[str, Any]:
    snapshot = get_opend_status(host=host, port=port, custom_path=custom_path)
    return {"ok": ok, "status": status, **extra, **snapshot}


def start_opend(
    *,
    binary_path: str = "",
    mode: str = "auto",
    host: str = "127.0.0.1",
    port: int = 11111,
) -> dict[str, Any]:
    """Start a validated OpenD binary and record its PID for managed shutdown."""

    settings = get_moomoo_settings()
    effective_host = str(host or settings["host"]).strip() or "127.0.0.1"
    try:
        effective_port = int(port)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "status": "invalid_port",
            "error": f"OpenD 端口须为 1..65535 的整数: {port!r}",
        }
    if not 1 <= effective_port <= 65535:
        return {
            "ok": False,
            "status": "invalid_port",
            "error": f"OpenD 端口须为 1..65535 的整数: {effective_port}",
        }

    requested_mode = str(mode or "auto").strip().lower()
    if requested_mode not in {"auto", "gui", "cli"}:
        return {"ok": False, "status": "invalid_mode", "error": "OpenD 模式仅支持 gui / cli / auto。"}

    with _MANAGE_LOCK:
        managed_running, managed_pid, managed_mode, active_binary = _managed_process_info()
        if _probe_tcp(effective_host, effective_port):
            return _status_response(
                ok=True,
                status="already_running",
                host=effective_host,
                port=effective_port,
                message=f"OpenD 网关已在 {effective_host}:{effective_port} 运行。",
                pid=managed_pid,
                binary_path=active_binary,
                mode=managed_mode,
            )
        if managed_running:
            return _status_response(
                ok=True,
                status="already_running",
                host=effective_host,
                port=effective_port,
                message=(
                    f"受管 OpenD 进程已启动 (PID {managed_pid})，但网关尚未就绪。"
                    "请在桌面 OpenD 窗口完成扫码/登录。"
                ),
                pid=managed_pid,
                binary_path=active_binary,
                mode=managed_mode,
            )

        custom_path = str(settings.get("opend_path") or "").strip()
        selected = str(binary_path or "").strip()
        if not selected:
            binaries = discover_opend_binaries(custom_path)
            if not binaries:
                return _status_response(
                    ok=False,
                    status="binary_not_found",
                    host=effective_host,
                    port=effective_port,
                    custom_path=custom_path,
                    error=(
                        "未找到 Moomoo OpenD 可执行文件。请先下载 OpenD，"
                        "或在高级设置中填写 OpenD 路径。"
                    ),
                )
            selected = binaries[0]["path"]

        try:
            binary = _validate_opend_binary(selected)
        except ValueError as exc:
            return _status_response(
                ok=False,
                status="invalid_binary",
                host=effective_host,
                port=effective_port,
                custom_path=custom_path,
                error=str(exc),
            )

        effective_mode = requested_mode
        if effective_mode == "auto":
            effective_mode = _mode_from_path(str(binary))

        try:
            generate_opend_xml(effective_host, effective_port)
        except Exception as exc:
            return _status_response(
                ok=False,
                status="config_error",
                host=effective_host,
                port=effective_port,
                custom_path=custom_path,
                error=f"生成 OpenD.xml 失败: {exc}",
            )

        OPEND_DIR.mkdir(parents=True, exist_ok=True)
        Path(OPEND_LOG_PATH).parent.mkdir(parents=True, exist_ok=True)
        command = [str(binary)]
        env = dict(os.environ)
        kwargs: dict[str, Any] = {
            "cwd": str(binary.parent),
            "stdin": subprocess.DEVNULL,
            "env": env,
        }
        if effective_mode == "cli":
            current_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = (
                f"{binary.parent}{os.pathsep}{current_ld}" if current_ld else str(binary.parent)
            )
        else:
            # GUI AppImage mode inherits the live desktop session env unchanged.
            kwargs["start_new_session"] = True

        try:
            with open(OPEND_LOG_PATH, "ab") as log_handle:
                process = subprocess.Popen(
                    command,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    shell=False,
                    **kwargs,
                )
        except Exception as exc:
            return _status_response(
                ok=False,
                status="launch_failed",
                host=effective_host,
                port=effective_port,
                custom_path=custom_path,
                error=f"启动 OpenD 失败: {exc}",
            )

        _write_pid(process.pid)
        time.sleep(0.8)
        exit_code = process.poll()
        if exit_code is not None:
            _remove_pid()
            log_hint = "\n".join(_tail_log()) or "（无日志输出）"
            return _status_response(
                ok=False,
                status="exited",
                host=effective_host,
                port=effective_port,
                custom_path=custom_path,
                error=f"OpenD 启动后立即退出 (exit code {exit_code})。最近日志:\n{log_hint}",
                pid=process.pid,
                binary_path=str(binary),
                mode=effective_mode,
            )

        return _status_response(
            ok=True,
            status="started",
            host=effective_host,
            port=effective_port,
            custom_path=custom_path,
            message=(
                "OpenD 进程已启动。GUI 模式请在桌面窗口完成扫码/登录；"
                "登录成功后网关端口会自动就绪。"
            ),
            pid=process.pid,
            binary_path=str(binary),
            mode=effective_mode,
        )


def stop_opend() -> dict[str, Any]:
    """Stop only the PID this service previously started and recorded."""

    with _MANAGE_LOCK:
        pid = _read_pid()
        if pid is None:
            return _status_response(ok=True, status="not_running", message="未发现受管 OpenD 进程。")
        if not _pid_alive(pid):
            _remove_pid()
            return _status_response(ok=True, status="stale", message="受管 OpenD 进程已不存在，已清理 PID 记录。")

        cmdline = _read_proc_cmdline(pid)
        if "OpenD" not in cmdline:
            _remove_pid()
            return _status_response(
                ok=False,
                status="unsafe_pid",
                error="PID 记录与 OpenD 进程不匹配，已拒绝终止并清理 PID 文件。",
            )

        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            _remove_pid()
            return _status_response(ok=True, status="stale", message="受管 OpenD 进程已退出。")
        except OSError as exc:
            _remove_pid()
            return _status_response(ok=False, status="stop_failed", error=f"终止 OpenD 失败: {exc}")

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
        else:
            try:
                os.kill(pid, 9)
            except OSError:
                pass

        _remove_pid()
        return _status_response(
            ok=True,
            status="stopped",
            message=f"已停止受管 OpenD 进程 (PID {pid})。",
            pid=pid,
        )


def install_moomoo_sdk(sdk: str = "moomoo") -> dict[str, Any]:
    """Install a whitelisted Moomoo/Futu SDK package into the current interpreter."""

    name = str(sdk or "moomoo").strip().lower()
    if name not in _ALLOWED_SDK_PACKAGES:
        return {
            "ok": False,
            "package": name,
            "output": "",
            "error": "仅支持安装 moomoo-api 或 futu-api。",
            "sdk_installed": detect_moomoo_sdks(),
        }
    package = _ALLOWED_SDK_PACKAGES[name]

    with _INSTALL_LOCK:
        try:
            process = subprocess.run(
                [sys.executable, "-m", "pip", "install", package],
                capture_output=True,
                text=True,
                timeout=300,
                shell=False,
            )
            output = f"{process.stdout or ''}{process.stderr or ''}"[-8000:]
            return_code = process.returncode
        except Exception as exc:
            output = str(exc)
            return_code = -1

        importlib.invalidate_caches()
        installed = detect_moomoo_sdks()
        ok = return_code == 0 and bool(installed.get(name))
        result: dict[str, Any] = {
            "ok": ok,
            "package": package,
            "output": output,
            "sdk_installed": installed,
        }
        if not ok:
            result["error"] = (
                "pip 安装完成但未能导入 SDK，请检查网络或手动重试。"
                if return_code == 0
                else f"pip 安装失败 (exit code {return_code})。"
            )
        return result


def format_opend_status_markdown(status: dict[str, Any]) -> str:
    """Render an OpenD diagnostic summary for the AI Copilot."""

    if not isinstance(status, dict):
        return "### Moomoo OpenD 诊断\n- 状态读取失败。"
    installed = status.get("sdk_installed") or {}
    sdk_ok = bool(installed.get("moomoo") or installed.get("futu"))
    binaries = status.get("detected_binaries") or []
    tcp_ready = bool(status.get("tcp_ready"))
    managed = bool(status.get("managed_running"))
    login_cache = bool(status.get("has_login_cache"))

    lines = [
        "### Moomoo OpenD 环境诊断",
        f"- SDK: {'已安装 (' + ' / '.join(k for k, v in installed.items() if v) + ')' if sdk_ok else '未安装 moomoo-api'}",
        f"- OpenD 程序: {len(binaries)} 个已探测"
        + (f"（首选 {binaries[0].get('mode', '').upper()} · {binaries[0].get('path', '')}）" if binaries else ""),
        f"- 网关: {status.get('host')}:{status.get('port')} · {'在线 🟢' if tcp_ready else '未启动 🔴'}",
        f"- 受管进程: {'运行中 (PID ' + str(status.get('managed_pid')) + ')' if managed else '无'}",
        f"- 登录缓存: {'检测到' if login_cache else '未检测到'}",
    ]
    if not sdk_ok:
        lines.append("- 下一步: 在「设置 → Moomoo OpenD」点击「一键安装 moomoo-api」。")
    elif not binaries:
        lines.append("- 下一步: 下载并解压 Moomoo OpenD，或在高级设置中填写可执行文件路径。")
    elif not tcp_ready:
        lines.append("- 下一步: 在向导中点击「一键启动 Moomoo OpenD」，并在桌面窗口完成扫码/登录。")
    else:
        lines.append("- 下一步: 点击「测试连接 / 刷新分组」，勾选分组后一键同步自选股。")

    log_tail = status.get("log_tail") or []
    if log_tail:
        lines.append("- 最近日志: " + " | ".join(str(line) for line in log_tail[-3:]))
    return "\n".join(lines)
