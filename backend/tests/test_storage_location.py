"""存储位置：配置读写、目录校验、重启后迁移、成功/部分完成/失败与白名单打开。

全部使用临时目录，不触碰真实 %LOCALAPPDATA%；不启动调度器。
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import paths  # noqa: E402
from app.services import storage_location_service as sls  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_path_globals():
    """迁移成功会更新模块级 DATA_DIR / CREDENTIALS_ROOT，测试结束后恢复。"""
    snapshot = (
        sls.DATA_DIR,
        sls.CREDENTIALS_ROOT,
        paths.DATA_DIR,
        paths.CREDENTIALS_ROOT,
    )
    yield
    sls.DATA_DIR, sls.CREDENTIALS_ROOT, paths.DATA_DIR, paths.CREDENTIALS_ROOT = snapshot


@pytest.fixture()
def user_root(tmp_path, monkeypatch):
    base = tmp_path / "user"
    monkeypatch.setenv("OKE_LOCALAPPDATA", str(base))
    monkeypatch.delenv("OKE_DATA_DIR", raising=False)
    # user_root() 会在基目录下再拼 OKEworkplace；测试必须落在同一层，
    # 否则会误读工作区外真实的 %LOCALAPPDATA%\OKEworkplace。
    root = paths.user_root()
    root.mkdir(parents=True)
    assert str(root).startswith(str(tmp_path))
    return root


def _make_db(path, rows=3):
    with sqlite3.connect(str(path)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        conn.executemany("INSERT INTO t (v) VALUES (?)", [("x",)] * rows)
        conn.commit()


def _make_source(tmp_path):
    source = tmp_path / "src"
    (source / "logs").mkdir(parents=True)
    _make_db(source / "signals.db")
    (source / "signals.db-wal").write_bytes(b"wal")
    (source / "watchlist.json").write_text("[]", encoding="utf-8")
    (source / "logs" / "app.log").write_text("hello", encoding="utf-8")
    return source


def test_settings_roundtrip(user_root):
    paths.write_setting("data_dir", str(user_root / "mydata"))
    assert paths.read_settings()["data_dir"] == str(user_root / "mydata")
    assert paths.resolve_data_dir() == user_root / "mydata"
    paths.remove_setting("data_dir")
    assert "data_dir" not in paths.read_settings()


def test_resolve_data_dir_env_override(user_root, monkeypatch):
    paths.write_setting("data_dir", str(user_root / "mydata"))
    monkeypatch.setenv("OKE_DATA_DIR", str(user_root / "override"))
    assert paths.resolve_data_dir() == user_root / "override"


def test_data_migration_is_registered_then_applied_on_next_start(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    target = tmp_path / "dst"
    monkeypatch.setattr(sls, "DATA_DIR", source)

    result = sls.migrate_location("data", str(target))

    # 只登记，不搬动；运行中的数据不会被复制到两处
    assert result["status"] == "pending_restart"
    assert result["need_restart"] is True
    assert (source / "signals.db").is_file()
    assert not (target / "signals.db").exists()
    assert paths.read_settings()["data_dir_pending"] == str(target.resolve())
    loc = sls.get_locations()
    assert loc["data_pending_restart"] is True
    assert loc["data_pending_target"] == str(target.resolve())

    applied = sls.apply_pending_location_migrations()

    assert applied and applied[0]["status"] == "completed"
    assert applied[0]["source_removed"] is True
    assert (target / "signals.db").is_file()
    assert (target / "logs" / "app.log").read_text(encoding="utf-8") == "hello"
    assert not (target / "signals.db-wal").exists()
    assert not (source / "signals.db").exists()
    assert not (source / "logs").exists()
    assert paths.read_settings()["data_dir"] == str(target.resolve())
    assert "data_dir_pending" not in paths.read_settings()
    assert sls.DATA_DIR == target
    loc = sls.get_locations()
    assert loc["data_pending_restart"] is False
    assert loc["last_migration"]["status"] == "completed"


def test_migrate_rejects_non_empty_target(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    target = tmp_path / "dst"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(sls, "DATA_DIR", source)

    with pytest.raises(sls.StorageLocationError, match="空目录"):
        sls.migrate_location("data", str(target))

    assert (target / "keep.txt").exists()
    assert (source / "signals.db").exists()
    assert "data_dir" not in paths.read_settings()


def test_migrate_rejects_nested_target(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    monkeypatch.setattr(sls, "DATA_DIR", source)

    with pytest.raises(sls.StorageLocationError, match="内部"):
        sls.migrate_location("data", str(source / "logs"))

    with pytest.raises(sls.StorageLocationError, match="相同"):
        sls.migrate_location("data", str(source))


def test_migrate_rejects_second_pending(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    monkeypatch.setattr(sls, "DATA_DIR", source)
    sls.migrate_location("data", str(tmp_path / "dst1"))

    with pytest.raises(sls.StorageLocationError, match="待重启"):
        sls.migrate_location("data", str(tmp_path / "dst2"))


def test_apply_rolls_back_on_copy_error(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    target = tmp_path / "dst"
    monkeypatch.setattr(sls, "DATA_DIR", source)
    sls.migrate_location("data", str(target))

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(sls.shutil, "copy2", boom)

    result = sls.apply_pending_location_migrations()[0]

    assert result["status"] == "failed"
    assert "disk full" in result["message"]
    assert not target.exists() or not any(target.iterdir())
    assert (source / "signals.db").is_file()
    assert "data_dir" not in paths.read_settings()
    assert "data_dir_pending" not in paths.read_settings()
    assert sls.get_locations()["last_migration"]["status"] == "failed"


def test_apply_keeps_source_when_new_db_unreadable(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    target = tmp_path / "dst"
    monkeypatch.setattr(sls, "DATA_DIR", source)
    sls.migrate_location("data", str(target))

    def broken_verify(path):
        raise sls.StorageLocationError("新位置的 signals.db 校验未通过")

    monkeypatch.setattr(sls, "_verify_databases", broken_verify)

    result = sls.apply_pending_location_migrations()[0]

    assert result["status"] == "failed"
    assert not target.exists() or not any(target.iterdir())
    assert (source / "signals.db").is_file()
    assert "data_dir" not in paths.read_settings()


def test_apply_reports_partial_with_reasons(tmp_path, user_root, monkeypatch):
    source = _make_source(tmp_path)
    target = tmp_path / "dst"
    monkeypatch.setattr(sls, "DATA_DIR", source)
    sls.migrate_location("data", str(target))
    monkeypatch.setattr(sls, "_delete_source", lambda src, copied: [
        {"path": "logs/app.log", "reason": "locked", "detail": "文件正被其他进程占用"},
    ])

    result = sls.apply_pending_location_migrations()[0]

    assert result["status"] == "partial"
    assert result["source_removed"] is False
    assert result["source_kept_files"][0]["path"] == "logs/app.log"
    assert result["source_kept_files"][0]["reason"] == "locked"
    assert (target / "signals.db").is_file()
    assert (source / "signals.db").is_file()
    assert paths.read_settings()["data_dir"] == str(target.resolve())


def test_delete_reason_classification():
    assert sls._delete_reason(OSError(32, "in use"))["reason"] == "locked"
    denied = PermissionError(13, "denied")
    denied.winerror = 5
    assert sls._delete_reason(denied)["reason"] == "permission"


def test_credentials_migration_only_touches_credential_files(tmp_path, user_root, monkeypatch):
    root = user_root
    (root / "credentials").mkdir()
    (root / "profiles.json").write_text('{"version": 1, "profiles": []}', encoding="utf-8")
    (root / "prefs.json").write_text('{"disclaimer": {}}', encoding="utf-8")
    (root / "credentials" / "a.bin").write_bytes(b"blob")
    paths.write_setting("credentials_dir", str(root))
    data_dir = root / "data"
    data_dir.mkdir()
    _make_db(data_dir / "signals.db")

    target = tmp_path / "creds"
    # 工作区外的真实凭证目录不能被测试碰到
    monkeypatch.setattr(sls, "CREDENTIALS_ROOT", root)

    import app.services.credential_service as cs

    original = cs.dpapi_unprotect
    cs.dpapi_unprotect = lambda blob: b"{}"
    try:
        pending = sls.migrate_location("credentials", str(target))
        assert pending["status"] == "pending_restart"
        result = sls.apply_pending_location_migrations()[0]
    finally:
        cs.dpapi_unprotect = original

    assert result["status"] == "completed"
    assert result["files"] == 3
    assert (target / "credentials" / "a.bin").is_file()
    # 旧凭证已删除，但同目录的数据、位置配置必须保留
    assert not (root / "profiles.json").exists()
    assert not (root / "credentials").exists()
    assert (root / "settings.json").is_file()
    assert (data_dir / "signals.db").is_file()
    assert result["kept_settings"] is True


def test_diagnostics_migration_takes_effect_immediately(tmp_path, user_root, monkeypatch):
    source = tmp_path / "diag"
    source.mkdir()
    (source / "oke_diagnostics_1.zip").write_bytes(b"zip")
    target = tmp_path / "diag2"
    monkeypatch.setattr(sls, "diagnostics_dir", lambda: source)

    result = sls.migrate_location("diagnostics", str(target))

    assert result["status"] == "completed"
    assert result["need_restart"] is False
    assert (target / "oke_diagnostics_1.zip").exists()
    assert not (source / "oke_diagnostics_1.zip").exists()
    assert paths.read_settings()["diagnostics_dir"] == str(target.resolve())


def test_open_directory_whitelist(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(sls, "DATA_DIR", data_dir)
    opened = []
    monkeypatch.setattr(sls.os, "startfile", lambda p: opened.append(p), raising=False)

    sls.open_directory(str(data_dir))
    assert opened == [str(data_dir)]

    with pytest.raises(sls.StorageLocationError, match="只能打开"):
        sls.open_directory(str(tmp_path / "other"))
