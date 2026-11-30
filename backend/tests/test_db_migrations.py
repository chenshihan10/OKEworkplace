"""数据库迁移台账、迁移前备份与回滚再升级的离线自证。"""
import os
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.db_store import SignalDB  # noqa: E402

BASELINE = "20261130_001_baseline"


def _make_legacy_db(path):
    """构造一个 2.5.2 之前的旧库：没有 schema_migrations，也缺后续增量列。"""
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE signals (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, "
        "direction TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    conn.execute("INSERT INTO signals(symbol, direction) VALUES ('BTC-USDT', 'LONG')")
    conn.execute(
        "CREATE TABLE predictions (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, "
        "direction TEXT NOT NULL, created_at TEXT NOT NULL, "
        "verify_status TEXT DEFAULT 'pending')"
    )
    conn.execute(
        "INSERT INTO predictions(symbol, direction, created_at) "
        "VALUES ('BTC-USDT', 'LONG', '2026-11-01T00:00:00Z')"
    )
    conn.execute(
        "CREATE TABLE prediction_results (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "prediction_id INTEGER NOT NULL, symbol TEXT NOT NULL, horizon TEXT NOT NULL, "
        "outcome TEXT, verify_status TEXT NOT NULL, verified_at TEXT)"
    )
    conn.commit()
    conn.close()


def _query(path, sql):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_migration_records_ledger_and_backs_up(tmp_path):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    _make_legacy_db(legacy / "signals.db")

    db = SignalDB(str(legacy))

    versions = [row[0] for row in _query(db.db_path, "SELECT version FROM schema_migrations")]
    assert versions == [BASELINE]
    cols = {row[1] for row in _query(db.db_path, "PRAGMA table_info(predictions)")}
    assert {"timeframe", "price_type", "strategy_version", "verifiable", "verify_note"} <= cols
    assert _query(db.db_path, "SELECT COUNT(*) FROM signals")[0][0] == 1
    assert _query(db.db_path, "SELECT verifiable FROM predictions WHERE id=1")[0][0] == 0

    backups = list((legacy / "backups").glob("signals_pre_*.db"))
    assert len(backups) == 1
    # 备份必须是迁移前的旧结构，才能用于回滚
    tables = {row[0] for row in _query(backups[0], "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "schema_migrations" not in tables
    assert "verify_version" not in {row[1] for row in _query(backups[0], "PRAGMA table_info(prediction_results)")}

    # 再次启动不重复迁移、不重复备份
    SignalDB(str(legacy))
    assert len(list((legacy / "backups").glob("signals_pre_*.db"))) == 1


def test_rollback_backup_then_upgrade_again(tmp_path):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    _make_legacy_db(legacy / "signals.db")
    SignalDB(str(legacy))
    backup = next((legacy / "backups").glob("signals_pre_*.db"))

    # 模拟回滚：用迁移前备份恢复出一个旧库，再用新版本启动（等价于降级后再升级）
    restored = tmp_path / "restored"
    restored.mkdir()
    shutil.copy2(backup, restored / "signals.db")

    db = SignalDB(str(restored))
    assert _query(db.db_path, "SELECT COUNT(*) FROM signals")[0][0] == 1
    assert [row[0] for row in _query(db.db_path, "SELECT version FROM schema_migrations")] == [BASELINE]
    assert len(list((restored / "backups").glob("signals_pre_*.db"))) == 1
