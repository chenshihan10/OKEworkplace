"""SQLite 迁移台账与迁移前备份的小工具。

用法（不改变既有建表代码的缩进）：
    pending, backup = begin_migrations(conn, db_path, STEPS, prefix="user_trades")
    ...原有 CREATE/ALTER 语句...
    finish_migrations(conn, pending)

约定：步骤版本号一旦发布不可复用；所有 DDL 必须幂等，便于回滚后再次升级。
"""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


def begin_migrations(
    conn: sqlite3.Connection,
    db_path: str,
    steps: Sequence[Tuple[str, str]],
    *,
    prefix: str,
) -> Tuple[List[Tuple[str, str]], Optional[str]]:
    """返回待执行步骤与迁移前备份路径；备份失败只告警，不阻断启动。"""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if exists:
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        pending = [step for step in steps if step[0] not in applied]
    else:
        pending = list(steps)

    backup = _backup(conn, db_path, pending[-1][0], prefix) if pending else None

    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL,
            note TEXT
        )"""
    )
    return pending, backup


def finish_migrations(conn: sqlite3.Connection, pending: Sequence[Tuple[str, str]]) -> None:
    for version, note in pending:
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at, note) VALUES (?, ?, ?)",
            (version, datetime.now(timezone.utc).isoformat(), note),
        )


def _backup(conn: sqlite3.Connection, db_path: str, version: str, prefix: str) -> Optional[str]:
    try:
        tables = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0]
        if not tables or not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
            return None
        backup_dir = os.path.join(os.path.dirname(db_path), "backups")
        os.makedirs(backup_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(backup_dir, f"{prefix}_pre_{version}_{stamp}.db")
        dest = sqlite3.connect(path)
        try:
            conn.backup(dest)
        finally:
            dest.close()
        logger.info("%s 迁移前已备份：%s", prefix, path)
        return path
    except Exception as exc:  # 备份失败不阻断启动，但要在日志里留痕
        logger.warning("%s 迁移前备份失败：%s", prefix, exc)
        return None
