"""数据目录与一次性迁移的离线自证。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import paths  # noqa: E402


def test_migrate_legacy_data_moves_files_and_skips_existing(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "signals.db").write_bytes(b"db")
    (legacy / "watchlist.json").write_text('["BTC"]', encoding="utf-8")
    (legacy / "user_trades.db").write_bytes(b"old")
    (legacy / "backups").mkdir()
    (legacy / "backups" / "b1.db").write_bytes(b"b1")

    data = tmp_path / "local" / "OKEworkplace" / "data"
    data.mkdir(parents=True)
    (data / "user_trades.db").write_bytes(b"new")  # 目标已存在时不覆盖

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(legacy / "OKEworkplace_v2.5.2.0.exe"), raising=False)
    monkeypatch.setattr(paths, "DATA_DIR", data)

    result = paths.migrate_legacy_data()

    assert "signals.db" in result["files"]
    assert "watchlist.json" in result["files"]
    assert "user_trades.db" not in result["files"]
    assert (data / "user_trades.db").read_bytes() == b"new"
    assert (data / "signals.db").read_bytes() == b"db"
    assert not (legacy / "signals.db").exists()
    assert (data / "backups" / "b1.db").read_bytes() == b"b1"
    assert "backups" in result["dirs"]


def test_migrate_noop_in_dev(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path / "data")
    result = paths.migrate_legacy_data()
    assert result["files"] == [] and result["dirs"] == []
