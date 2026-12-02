"""存储位置：数据目录 / 凭证目录 / 诊断包目录的查看、迁移与系统目录选择。

设计取舍：
- 位置配置写在 user_root()/settings.json，与数据本身分离，迁移后仍能从默认位置读到；
- 迁移采用「先复制、校验大小、再写配置」；失败只清理目标目录，源目录始终不动；
- 数据目录迁移前暂停调度器并 checkpoint 数据库，减少 WAL 未落盘导致的副本不一致；
- 新位置在下次启动时生效（data / credentials），诊断包目录即时生效。
"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Optional

from app.core.paths import (
    CREDENTIALS_ROOT,
    DATA_DIR,
    app_dir,
    default_credentials_root,
    default_data_dir,
    default_diagnostics_dir,
    diagnostics_dir,
    read_settings,
    resolve_credentials_root,
    write_setting,
)

logger = logging.getLogger(__name__)

_MIGRATION_LOCK = threading.Lock()
_SKIP_SUFFIXES = (".db-wal", ".db-shm")
_SKIP_NAMES = ("settings.json",)

KIND_SETTING = {
    "data": "data_dir",
    "credentials": "credentials_dir",
    "diagnostics": "diagnostics_dir",
}


class StorageLocationError(RuntimeError):
    """迁移或校验失败；消息可直接展示给用户。"""


def _current_source(kind: str) -> Path:
    if kind == "data":
        return Path(DATA_DIR)
    if kind == "credentials":
        return Path(CREDENTIALS_ROOT)
    if kind == "diagnostics":
        return Path(diagnostics_dir())
    raise StorageLocationError(f"未知的存储类型：{kind}")


def _default_for(kind: str) -> Path:
    if kind == "data":
        return default_data_dir()
    if kind == "credentials":
        return default_credentials_root()
    if kind == "diagnostics":
        return default_diagnostics_dir()
    raise StorageLocationError(f"未知的存储类型：{kind}")


def _pending_restart(setting_key: str, current: Path) -> bool:
    configured = read_settings().get(setting_key)
    if not configured:
        return False
    try:
        return Path(configured).resolve() != current.resolve()
    except OSError:
        return True


def get_locations() -> Dict[str, object]:
    """当前生效位置、默认位置与「已切换但待重启」状态。"""
    return {
        "app_dir": str(app_dir()),
        "data_dir": str(DATA_DIR),
        "data_default": str(default_data_dir()),
        "data_pending_restart": _pending_restart("data_dir", Path(DATA_DIR)),
        "credentials_dir": str(CREDENTIALS_ROOT),
        "credentials_default": str(default_credentials_root()),
        "credentials_pending_restart": _pending_restart("credentials_dir", Path(CREDENTIALS_ROOT)),
        "diagnostics_dir": str(diagnostics_dir()),
        "diagnostics_default": str(default_diagnostics_dir()),
    }


def _iter_entries(kind: str, source: Path):
    """迁移源文件清单。

    凭证目录默认就是 %LOCALAPPDATA%\\OKEworkplace，同目录下还有数据与 settings.json，
    因此凭证只迁移已知的凭证文件，绝不整目录复制或删除；其余类型只跳过 settings.json
    与 WAL/SHM 临时文件（checkpoint 后由主库承载）。
    """
    if not source.is_dir():
        return
    if kind == "credentials":
        for name in ("profiles.json", "prefs.json"):
            item = source / name
            if item.is_file():
                yield item
        cred_dir = source / "credentials"
        if cred_dir.is_dir():
            for item in sorted(cred_dir.glob("*.bin")):
                if item.is_file():
                    yield item
        return
    for item in source.rglob("*"):
        if not item.is_file():
            continue
        if item.name in _SKIP_NAMES or item.name.endswith(_SKIP_SUFFIXES):
            continue
        yield item


def _measure(kind: str, source: Path) -> tuple[int, int]:
    count = 0
    total = 0
    for item in _iter_entries(kind, source):
        count += 1
        try:
            total += item.stat().st_size
        except OSError:
            pass
    return count, total


def _validate_target(kind: str, source: Path, target: Path) -> None:
    if not target.is_absolute():
        raise StorageLocationError("请选择绝对路径（从盘符开始）")
    if target.exists() and not target.is_dir():
        raise StorageLocationError("目标位置不是文件夹")
    try:
        source_abs = source.resolve()
        target_abs = target.resolve()
    except OSError as exc:
        raise StorageLocationError(f"路径无法解析：{exc}") from exc
    if target_abs == source_abs:
        raise StorageLocationError("目标位置与当前位置相同")
    if source_abs in target_abs.parents or target_abs in source_abs.parents:
        raise StorageLocationError("目标位置不能位于当前位置内部，也不能包含当前位置")
    if target.exists() and any(target.iterdir()):
        raise StorageLocationError("目标文件夹不是空目录，请先清空或换一个文件夹")

    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".oke_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise StorageLocationError(f"目标文件夹不可写：{exc}") from exc

    if source.exists():
        _, need = _measure(kind, source)
        if need:
            free = shutil.disk_usage(target).free
            if free < need * 1.05:
                raise StorageLocationError(
                    f"目标磁盘可用空间不足（需要约 {need // (1024 * 1024)} MB）"
                )


def _copy_tree(kind: str, source: Path, target: Path) -> tuple[int, int, list]:
    count = 0
    total = 0
    copied = []
    for item in _iter_entries(kind, source):
        rel = item.relative_to(source)
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dst)
        copied.append(rel)
        count += 1
        try:
            total += dst.stat().st_size
        except OSError:
            pass
    return count, total, copied


def _verify_copy(target: Path, expected_count: int, expected_bytes: int) -> None:
    count = 0
    total = 0
    for item in target.rglob("*"):
        if item.is_file():
            count += 1
            total += item.stat().st_size
    if count != expected_count:
        raise StorageLocationError(f"复制校验失败：文件数不一致（{count}/{expected_count}）")
    if expected_bytes and total < expected_bytes:
        raise StorageLocationError("复制校验失败：文件大小不一致")


def _verify_databases(target: Path) -> None:
    """删除旧数据前的最后一道检查：关键库能在新位置打开且通过 quick_check。"""
    for name in ("signals.db", "user_trades.db", "live_account.db"):
        path = target / name
        if not path.is_file():
            continue
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise StorageLocationError(f"新位置的 {name} 无法打开：{exc}") from exc
        try:
            result = conn.execute("PRAGMA quick_check").fetchone()
        except sqlite3.Error as exc:
            raise StorageLocationError(f"新位置的 {name} 校验失败：{exc}") from exc
        finally:
            conn.close()
        if not result or str(result[0]).lower() != "ok":
            raise StorageLocationError(f"新位置的 {name} 校验未通过：{result}")


def _verify_credentials(target: Path) -> None:
    """凭证副本必须可解析且能解密密文，否则不能删除旧凭证。"""
    import json

    meta = target / "profiles.json"
    if meta.is_file():
        try:
            json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StorageLocationError(f"新位置的凭证元数据无法读取：{exc}") from exc
    elif (target / "credentials").is_dir():
        raise StorageLocationError("新位置缺少 profiles.json")

    if os.name != "nt":
        return
    from app.services.credential_service import dpapi_unprotect

    for blob in sorted((target / "credentials").glob("*.bin")):
        try:
            dpapi_unprotect(blob.read_bytes())
        except Exception as exc:  # noqa: BLE001 —— 解密失败即视为副本不可用
            raise StorageLocationError(f"新位置的凭证 {blob.name} 无法解密：{exc}") from exc


def _verify_target(kind: str, target: Path) -> None:
    if kind == "data":
        _verify_databases(target)
    elif kind == "credentials":
        _verify_credentials(target)


def _delete_source(source: Path, copied: list) -> list:
    """删除旧位置里已成功迁移的文件，再自底向上清理空目录。

    只删本次复制过的文件：settings.json、迁移期间新产生的文件都会保留，
    凭证目录与数据目录共用父目录时也不会误删。
    """
    failed = []
    for rel in copied:
        path = source / rel
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            failed.append(f"{rel}（{exc}）")

    dirs = sorted({(source / rel).parent for rel in copied}, key=lambda p: len(p.parts), reverse=True)
    for directory in dirs:
        while directory != source and source in directory.parents:
            try:
                directory.rmdir()
            except OSError:
                break
            directory = directory.parent
    return failed


def _cleanup_target(target: Path, created: bool) -> None:
    try:
        if created:
            shutil.rmtree(target, ignore_errors=True)
        elif target.is_dir():
            for child in target.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("清理迁移目标失败 %s: %s", target, exc)


def _pause_scheduler() -> bool:
    try:
        from app.core.scheduler import scheduler

        if scheduler.running:
            scheduler.pause()
            return True
    except Exception as exc:  # noqa: BLE001 —— 迁移失败不应因调度器状态中止
        logger.warning("暂停调度器失败: %s", exc)
    return False


def _resume_scheduler(paused: bool) -> None:
    if not paused:
        return
    try:
        from app.core.scheduler import scheduler

        if scheduler.running:
            scheduler.resume()
    except Exception as exc:  # noqa: BLE001
        logger.warning("恢复调度器失败: %s", exc)


def _checkpoint_databases(directory: Path) -> None:
    for name in ("signals.db", "user_trades.db", "live_account.db"):
        path = directory / name
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(str(path), timeout=10) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("数据库 checkpoint 失败 %s: %s", path, exc)


def migrate_location(kind: str, target_value: str) -> Dict[str, object]:
    """把某类存储迁移到新目录，校验通过后删除旧副本。

    顺序：校验目标 → 暂停写入并 checkpoint → 复制 → 数量/大小校验 →
    关键文件可用性校验（库可打开、凭证可解密）→ 写配置 → 删除旧文件。
    复制或校验失败时清理目标、保留旧数据；删除失败时新位置已生效，旧数据保留并提示。
    """
    if kind not in KIND_SETTING:
        raise StorageLocationError(f"未知的存储类型：{kind}")
    if not target_value or not target_value.strip():
        raise StorageLocationError("目标路径为空")

    target = Path(target_value.strip().strip('"'))
    source = _current_source(kind)
    setting_key = KIND_SETTING[kind]

    with _MIGRATION_LOCK:
        created = not target.exists()
        _validate_target(kind, source, target)
        paused = False
        copied: list = []
        count = 0
        total = 0
        try:
            if kind == "data":
                paused = _pause_scheduler()
                _checkpoint_databases(source)
            if source.is_dir():
                expected_count, expected_bytes = _measure(kind, source)
                count, total, copied = _copy_tree(kind, source, target)
                if count != expected_count:
                    raise StorageLocationError("复制中断，文件数不完整")
                _verify_copy(target, expected_count, expected_bytes)
            _verify_target(kind, target)
            write_setting(setting_key, str(target.resolve()))
        except Exception as exc:
            _cleanup_target(target, created)
            if isinstance(exc, StorageLocationError):
                raise
            raise StorageLocationError(f"迁移失败：{exc}") from exc
        finally:
            _resume_scheduler(paused)

        # 新位置已生效；删除旧副本失败不会影响可用性，保留旧数据并回报
        failed = _delete_source(source, copied) if copied else []
        skipped = (source / "settings.json").is_file() and kind == "credentials"

    logger.info("存储位置已切换 %s: %s -> %s（删除旧副本 %s）", kind, source, target,
                "失败" if failed else "完成")
    return {
        "kind": kind,
        "from": str(source),
        "to": str(target.resolve()),
        "files": count,
        "bytes": total,
        "source_removed": not failed,
        "source_kept_files": failed[:10],
        "kept_settings": skipped,
        # 数据 / 凭证目录在启动时确定，需重启；诊断包目录即时生效
        "need_restart": kind in ("data", "credentials"),
    }


def pick_directory(title: str = "选择文件夹") -> str:
    """调用 Windows 原生文件夹选择框；取消返回空字符串。"""
    if os.name != "nt":
        raise StorageLocationError("当前系统不支持原生文件夹选择")

    import ctypes
    from ctypes import wintypes

    BIF_RETURNONLYFSDIRS = 0x0001
    BIF_NEWDIALOGSTYLE = 0x0040
    BIF_EDITBOX = 0x0010

    class BROWSEINFO(ctypes.Structure):
        _fields_ = [
            ("hwndOwner", wintypes.HWND),
            ("pidlRoot", ctypes.c_void_p),
            ("pszDisplayName", wintypes.LPWSTR),
            ("lpszTitle", wintypes.LPCWSTR),
            ("ulFlags", wintypes.UINT),
            ("lpfn", ctypes.c_void_p),
            ("lParam", wintypes.LPARAM),
            ("iImage", ctypes.c_int),
        ]

    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    user32 = ctypes.windll.user32
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFO)]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

    ole32.CoInitialize(None)
    try:
        name_buf = ctypes.create_unicode_buffer(260)
        info = BROWSEINFO()
        info.hwndOwner = user32.GetForegroundWindow()
        info.pszDisplayName = ctypes.cast(name_buf, wintypes.LPWSTR)
        info.lpszTitle = title
        info.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
        if not pidl:
            return ""
        path_buf = ctypes.create_unicode_buffer(1024)
        shell32.SHGetPathFromIDListW(pidl, path_buf)
        ole32.CoTaskMemFree(pidl)
        return path_buf.value
    finally:
        ole32.CoUninitialize()


def open_directory(path_value: str) -> None:
    """只允许打开界面里展示过的程序 / 数据 / 凭证 / 诊断目录。"""
    if os.name != "nt":
        raise StorageLocationError("当前系统不支持打开文件夹")
    allowed = {
        str(app_dir()).lower(),
        str(DATA_DIR).lower(),
        str(CREDENTIALS_ROOT).lower(),
        str(resolve_credentials_root()).lower(),
        str(diagnostics_dir()).lower(),
    }
    target = Path(path_value.strip().strip('"'))
    try:
        key = str(target.resolve()).lower()
    except OSError as exc:
        raise StorageLocationError(f"路径无法解析：{exc}") from exc
    if key not in allowed:
        raise StorageLocationError("只能打开程序已展示的目录")
    if not target.exists():
        raise StorageLocationError("目录不存在")
    os.startfile(str(target))  # noqa: S606 —— 已通过白名单校验
