"""统一路径：开发态用 backend/data，打包态用 %LOCALAPPDATA%\\OKEworkplace\\data。

设计取舍：
- 打包后运行数据与程序目录分离，安装/升级/重装都不会覆盖用户数据；
- 首次从旧「exe 同级数据」升级时做一次性迁移（移动，不复制，避免双份占空间）；
- 开发模式保持原路径，避免影响本地调试与测试。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

LEGACY_FILES = (
    "signals.db", "signals.db-wal", "signals.db-shm",
    "user_trades.db", "user_trades.db-wal", "user_trades.db-shm",
    "live_account.db", "live_account.db-wal", "live_account.db-shm",
    "watchlist.json",
)
LEGACY_DIRS = ("backups", "logs")


def user_root() -> Path:
    """用户级根目录：%LOCALAPPDATA%\\OKEworkplace（默认凭证也在这里）。"""
    base = os.getenv("OKE_LOCALAPPDATA") or os.getenv("LOCALAPPDATA")
    if not base:
        base = str(Path.home() / "AppData" / "Local")
    return Path(base) / "OKEworkplace"


def settings_file() -> Path:
    """用户位置配置：记录自定义的数据 / 凭证 / 诊断包目录。"""
    return user_root() / "settings.json"


def read_settings() -> Dict[str, str]:
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_settings(data: Dict[str, str]) -> None:
    target = settings_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def write_setting(key: str, value: str) -> None:
    """原子写入单个位置配置，避免半截 JSON。"""
    current = read_settings()
    current[key] = value
    _write_settings(current)


def remove_setting(key: str) -> None:
    """删除单个位置配置；不存在时保持原文件不动。"""
    current = read_settings()
    if key not in current:
        return
    current.pop(key, None)
    _write_settings(current)


def app_dir() -> Path:
    """程序目录：打包态为 exe 所在目录，开发态为仓库根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def default_data_dir() -> Path:
    if getattr(sys, "frozen", False):
        return user_root() / "data"
    return Path(__file__).resolve().parents[2] / "data"


def resolve_data_dir() -> Path:
    """运行数据目录：环境变量 > 用户配置 > 默认。

    配置在启动时读取一次；更改位置后需要重启才生效。
    """
    override = os.getenv("OKE_DATA_DIR")
    if override:
        return Path(override)
    configured = read_settings().get("data_dir")
    if configured:
        return Path(configured)
    return default_data_dir()


def default_credentials_root() -> Path:
    return user_root()


def resolve_credentials_root() -> Path:
    """凭证目录：默认 user_root，允许用户迁移到其他磁盘。"""
    configured = read_settings().get("credentials_dir")
    if configured:
        return Path(configured)
    return default_credentials_root()


DATA_DIR = resolve_data_dir()
CREDENTIALS_ROOT = resolve_credentials_root()


def diagnostics_dir() -> Path:
    """诊断包保存目录：默认在数据目录下，可单独指定。"""
    configured = read_settings().get("diagnostics_dir")
    if configured:
        return Path(configured)
    return DATA_DIR / "diagnostics"


def default_diagnostics_dir() -> Path:
    return DATA_DIR / "diagnostics"


def migrate_legacy_data() -> Dict[str, List[str]]:
    """把旧版「exe 同级」的数据一次性搬到 DATA_DIR。

    只在打包态执行；目标已存在的文件不覆盖（先到先得，避免半途升级覆盖新数据）。
    返回实际迁移的文件/目录名，供启动日志记录。
    """
    result: Dict[str, List[str]] = {"files": [], "dirs": [], "from": [], "to": [str(DATA_DIR)]}
    if not getattr(sys, "frozen", False):
        return result

    legacy = Path(sys.executable).resolve().parent
    if legacy == DATA_DIR:
        return result

    target = DATA_DIR
    target.mkdir(parents=True, exist_ok=True)

    for name in LEGACY_FILES:
        src = legacy / name
        dst = target / name
        if not src.is_file() or dst.exists():
            continue
        try:
            shutil.move(str(src), str(dst))
            result["files"].append(name)
        except OSError as exc:
            logger.warning("迁移数据文件失败 %s: %s", name, exc)

    for name in LEGACY_DIRS:
        src_dir = legacy / name
        if not src_dir.is_dir():
            continue
        dst_dir = target / name
        dst_dir.mkdir(parents=True, exist_ok=True)
        moved = False
        for item in src_dir.iterdir():
            dst = dst_dir / item.name
            if dst.exists():
                continue
            try:
                shutil.move(str(item), str(dst))
                moved = True
            except OSError as exc:
                logger.warning("迁移目录项失败 %s/%s: %s", name, item.name, exc)
        if moved:
            result["dirs"].append(name)
        try:
            src_dir.rmdir()  # 仅当已搬空
        except OSError:
            pass

    if result["files"] or result["dirs"]:
        result["from"].append(str(legacy))
        logger.info("已迁移旧数据：%s -> %s", legacy, target)
    return result
