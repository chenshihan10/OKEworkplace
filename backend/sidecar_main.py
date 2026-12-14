"""Electron 桌面壳的无窗口后端入口。

与 entry_exe.py 共用 app.main，不复制任何业务逻辑；只承担进程级职责：
- 单实例命名互斥（与旧 pywebview 壳同名，保证两套壳之间也互斥）；
- 父进程看护（Electron 主进程崩溃后 sidecar 自行退出，不留孤儿）；
- 端口检查、日志、优雅退出。
"""

from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
elif hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
elif hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_backend_dir = Path(__file__).resolve().parent
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))

HOST = "127.0.0.1"
PORT = int(os.getenv("OKE_PORT", "8000"))
MUTEX_NAME = os.getenv("OKE_MUTEX_NAME") or "Local\\OKEworkplace_SingleInstance"
EXIT_ALREADY_RUNNING = 3
EXIT_PORT_IN_USE = 4

LOCAL_TOKEN = os.getenv("OKE_LOCAL_TOKEN") or secrets.token_urlsafe(18)
os.environ["OKE_LOCAL_TOKEN"] = LOCAL_TOKEN
os.environ.setdefault("OKE_DESKTOP", "1")

_MUTEX_HANDLE = None
_LOGGER = logging.getLogger("oke.sidecar")


def _app_version() -> str:
    try:
        from app.core.config import APP_VERSION
        return APP_VERSION
    except Exception:
        return "unknown"


APP_TITLE = f"OKEworkplace v{_app_version()} - 交易分析终端"
_DATA_DIR = Path(os.getenv("OKE_DATA_DIR") or (_backend_dir / "data"))


def _log_dir() -> Path:
    """sidecar 日志固定放运行数据目录，避免开发态污染 backend/。"""
    return _DATA_DIR / "logs"


def _setup_logging() -> None:
    try:
        log_dir = _log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.TimedRotatingFileHandler(
            log_dir / "app.log", when="midnight", backupCount=14, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        try:
            from app.core.redact import redact_filter
            handler.addFilter(redact_filter)
        except Exception:
            pass
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        if not any(isinstance(h, logging.handlers.TimedRotatingFileHandler)
                   for h in root.handlers):
            root.addHandler(handler)
        logging.getLogger("apscheduler").setLevel(logging.WARNING)
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        try:
            from app.core.diagnostics import install_crash_handlers, log_environment_snapshot
            install_crash_handlers(root)
            log_environment_snapshot(root)
        except Exception:
            pass
    except Exception:
        pass


def _write_fatal(exc: BaseException) -> None:
    try:
        _log_dir().mkdir(parents=True, exist_ok=True)
        with open(_log_dir() / "startup_error.log", "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] sidecar 启动失败:\n")
            fh.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            fh.write("\n")
    except Exception:
        pass


def _acquire_single_instance() -> bool:
    """同一登录会话只允许一个后端实例（旧 pywebview 壳也使用同名互斥体）。"""
    global _MUTEX_HANDLE
    if not sys.platform.startswith("win"):
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not _MUTEX_HANDLE:
            return True
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _focus_existing_window() -> bool:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, APP_TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex((HOST, port)) == 0


def _start_parent_watchdog(server) -> None:
    """Electron 主进程退出/崩溃后，触发 uvicorn 优雅退出并兜底强杀自己。"""
    raw = os.getenv("OKE_PARENT_PID", "")
    if not raw:
        return
    try:
        parent_pid = int(raw)
    except ValueError:
        return
    if not sys.platform.startswith("win"):
        return
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, parent_pid)  # SYNCHRONIZE
    except Exception:
        return
    if not handle:
        _LOGGER.warning("父进程 %s 不存在，sidecar 立即退出", parent_pid)
        server.should_exit = True
        return

    def _watch() -> None:
        while True:
            result = kernel32.WaitForSingleObject(handle, 2000)
            if result == 0:  # WAIT_OBJECT_0：父进程已退出
                _LOGGER.warning("Electron 主进程 %s 已退出，sidecar 自动停止", parent_pid)
                server.should_exit = True
                time.sleep(5)
                os._exit(0)
            elif result == 0xFFFFFFFF:
                return

    threading.Thread(target=_watch, name="oke-parent-watchdog", daemon=True).start()
    _LOGGER.info("父进程看护已启动 parent_pid=%s", parent_pid)


def _wait_for_health(port: int, timeout: float = 30.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    started = time.time()
    while time.time() - started < timeout:
        try:
            with opener.open(f"http://{HOST}:{port}/health", timeout=2) as resp:
                if json.loads(resp.read()).get("status") == "ok":
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    global _DATA_DIR

    # 必须在任何数据迁移之前判断，避免第二个实例搬动正在写入的数据。
    if not _acquire_single_instance():
        focused = _focus_existing_window()
        _LOGGER.warning("检测到已有实例，本次启动退出（聚焦窗口=%s）", focused)
        return EXIT_ALREADY_RUNNING

    from app.services.storage_location_service import apply_pending_location_migrations

    apply_pending_location_migrations()

    from app.core import paths

    _DATA_DIR = Path(os.getenv("OKE_DATA_DIR") or paths.DATA_DIR)
    _setup_logging()

    migration = paths.migrate_legacy_data()
    if migration["files"] or migration["dirs"]:
        _LOGGER.info("运行数据已迁移到 %s", _DATA_DIR)

    if _port_in_use(PORT):
        _LOGGER.error("端口 %s 已被占用，sidecar 启动中止", PORT)
        return EXIT_PORT_IN_USE

    import uvicorn
    from app.main import app

    config = uvicorn.Config(
        app,
        host=HOST,
        port=PORT,
        reload=False,
        log_config=None,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    _start_parent_watchdog(server)

    _LOGGER.info("sidecar 启动 port=%s data_dir=%s install_root=%s",
                 PORT, _DATA_DIR, os.getenv("OKE_INSTALL_ROOT", ""))
    server.run()
    _LOGGER.info("sidecar 已退出 port=%s", PORT)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        _write_fatal(exc)
        code = 1
    sys.exit(code)
