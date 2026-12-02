"""崩溃定位与诊断包：crash.log、环境快照、可导出的脱敏诊断包。"""
from __future__ import annotations

import faulthandler
import json
import logging
import platform
import sys
import threading
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.core.config import APP_VERSION
from app.core.paths import DATA_DIR, app_dir, diagnostics_dir, user_root
from app.core.redact import redact_text

logger = logging.getLogger(__name__)

CRASH_FILE = DATA_DIR / "crash.log"
_fault_file = None

_PACKAGES = ("fastapi", "uvicorn", "requests", "apscheduler", "pydantic", "pyinstaller")


def environment_snapshot() -> dict:
    """启动/崩溃时记录的环境信息；只含版本与路径，不含任何密钥。"""
    packages = {}
    for name in _PACKAGES:
        try:
            from importlib.metadata import version
            packages[name] = version(name)
        except Exception:  # noqa: BLE001
            packages[name] = None
    return {
        "app_version": APP_VERSION,
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_dir": str(app_dir()),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "data_dir": str(DATA_DIR),
        "user_root": str(user_root()),
        "packages": packages,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _append_crash(title: str, text: str, context: str = "") -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(CRASH_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.now(timezone.utc).isoformat()} {title} =====\n")
            f.write(json.dumps(environment_snapshot(), ensure_ascii=False) + "\n")
            if context:
                f.write(f"context: {context}\n")
            f.write(redact_text(text) + "\n")
    except Exception:  # 崩溃记录本身不能再抛异常
        pass


def write_crash(exc_type, exc, tb, context: str = "") -> Optional[Path]:
    """把未捕获异常追加到 crash.log，返回文件路径。"""
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    _append_crash("未捕获异常", text, context)
    return CRASH_FILE


def install_crash_handlers(root_logger: Optional[logging.Logger] = None) -> None:
    """接管主线程/子线程未捕获异常，并开启原生崩溃转储（faulthandler）。"""
    global _fault_file
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _fault_file = open(CRASH_FILE, "a", encoding="utf-8")
        faulthandler.enable(file=_fault_file, all_threads=True)
    except Exception:  # noqa: BLE001
        pass

    sink = root_logger or logging.getLogger()

    def _excepthook(exc_type, exc, tb):
        write_crash(exc_type, exc, tb)
        sink.error("未捕获异常", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    def _thread_hook(args):
        name = args.thread.name if args.thread else "?"
        write_crash(args.exc_type, args.exc_value, args.exc_traceback, context=f"thread={name}")
        sink.error("线程未捕获异常", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = _excepthook
    threading.excepthook = _thread_hook


def log_environment_snapshot(sink: Optional[logging.Logger] = None) -> None:
    (sink or logger).info("启动环境：%s", json.dumps(environment_snapshot(), ensure_ascii=False))


def _config_summary() -> dict:
    """可公开的设置摘要：只有开关、周期与地址，不含任何 Key/Passphrase。"""
    from app.core.config import settings
    keys = (
        "oke_base_url", "private_read_base_url", "private_read_enabled",
        "account_poll_seconds", "account_fills_poll_seconds", "account_config_poll_seconds",
    )
    return {key: getattr(settings, key, None) for key in keys}


def _tail_text(path: Path, limit: int = 2 * 1024 * 1024) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _log_candidates() -> list[Path]:
    """打包态日志在 DATA_DIR，开发态在 backend/logs；以实际 handler 为准再补默认路径。"""
    paths: list[Path] = []
    for handler in logging.getLogger().handlers:
        name = getattr(handler, "baseFilename", None)
        if name:
            paths.append(Path(name))
    paths.extend([DATA_DIR / "logs" / "app.log", DATA_DIR / "startup.log", CRASH_FILE])
    seen, result = set(), []
    for path in paths:
        key = str(path)
        if key not in seen and path.is_file():
            seen.add(key)
            result.append(path)
    return result


def export_diagnostics() -> Path:
    """把环境、配置摘要与最近日志打成 zip；日志再次过一遍脱敏。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = diagnostics_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"oke_diagnostics_{stamp}.zip"

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("environment.json", json.dumps(environment_snapshot(), ensure_ascii=False, indent=2))
        z.writestr("config_summary.json", json.dumps(_config_summary(), ensure_ascii=False, indent=2))
        for candidate in _log_candidates():
            z.writestr(candidate.name, redact_text(_tail_text(candidate)))

    # 只保留最近 10 份，避免诊断包堆积
    for old in sorted(out_dir.glob("oke_diagnostics_*.zip"))[:-10]:
        try:
            old.unlink()
        except OSError:
            pass
    return path
