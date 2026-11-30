"""预测状态回写与特征快照（临时库，不接触运行态数据）。"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.db_store import SignalDB  # noqa: E402


@pytest.mark.parametrize(
    "results,expected",
    [
        ([], "pending"),
        ([("30m", "WIN")], "partial"),
        ([("30m", "WIN"), ("1h", "LOSS")], "partial"),
        ([("30m", "WIN"), ("1h", "LOSS"), ("4h", "FLAT")], "verified"),
        ([("30m", "WIN"), ("1h", "LOSS"), ("4h", "insufficient_data")], "partial"),
        ([("30m", "failed"), ("1h", "failed"), ("4h", "failed")], "partial"),
    ],
    ids=["none", "one", "two", "three", "nonterminal", "failed-only"],
)
def test_derive_verify_status_table(results, expected):
    assert SignalDB.derive_verify_status(results) == expected


def test_refresh_status_and_features_roundtrip(tmp_path):
    db = SignalDB(str(tmp_path / "data"))
    pid = db.save_prediction("BTC-USDT", "LONG", 70, "观察", "BULL", 100.0, ["理由"])
    assert db.get_last_prediction("BTC-USDT")["verify_status"] == "pending"

    base = {
        "prediction_id": pid,
        "symbol": "BTC-USDT",
        "verify_status": "verified",
        "outcome": "WIN",
        "verified_at": "2026-11-30T00:00:00+00:00",
        "entry_price": 100.0,
        "exit_price": 101.0,
        "gross_return": 0.01,
        "net_return": 0.0094,
        "verify_version": 2,
    }
    db.add_prediction_result({**base, "horizon": "30m"})
    assert db.refresh_prediction_status(pid) == "partial"
    db.add_prediction_result({**base, "horizon": "1h"})
    db.add_prediction_result({**base, "horizon": "4h"})
    assert db.refresh_prediction_status(pid) == "verified"

    with sqlite3.connect(db.db_path) as conn:
        versions = [r[0] for r in conn.execute(
            "SELECT verify_version FROM prediction_results WHERE prediction_id = ?", (pid,)
        )]
    assert versions == [2, 2, 2]

    assert db.get_prediction_features(pid) is None
    db.save_prediction_features(pid, "BTC-USDT", "15m", {"schema": 1, "score": 70})
    assert db.get_prediction_features(pid)["score"] == 70


def test_results_default_to_v1_when_version_missing(tmp_path):
    db = SignalDB(str(tmp_path / "data"))
    pid = db.save_prediction("ETH-USDT", "SHORT", 40, "中性", "BEAR", 2000.0, [])
    db.add_prediction_result({
        "prediction_id": pid, "symbol": "ETH-USDT", "horizon": "30m",
        "verify_status": "verified", "outcome": "LOSS",
        "verified_at": "2026-11-30T00:00:00+00:00",
    })
    with sqlite3.connect(db.db_path) as conn:
        version = conn.execute(
            "SELECT verify_version FROM prediction_results WHERE prediction_id = ?", (pid,)
        ).fetchone()[0]
    assert version == 1
