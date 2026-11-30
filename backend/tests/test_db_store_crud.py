"""SignalDB 读写/查询/维护方法的最小合法数据测试（全部使用临时库，不接触运行态数据）。"""
import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.db_store import SignalDB  # noqa: E402


@dataclass
class _Analysis:
    direction: str = "LONG"
    score: int = 80
    level: str = "强"
    risk: str = "LOW"
    price: float = 100.5
    data_source: str = "test"


@pytest.fixture()
def db(tmp_path):
    return SignalDB(str(tmp_path / "data"))


def _exec(db, sql, params=()):
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(sql, params)
        conn.commit()


def _scalar(db, sql, params=()):
    with sqlite3.connect(db.db_path) as conn:
        return conn.execute(sql, params).fetchone()[0]


def _sig(direction="LONG", score=70, level="L1", risk="LOW", raw_direction=None, price=10.0):
    analysis = {"direction": direction, "score": score, "level": level,
                "risk": risk, "price": price, "data_source": "okx"}
    return {
        "analysis": analysis,
        "raw_direction": raw_direction if raw_direction is not None else direction,
        "mark_price": 10.0,
        "index_price": 10.1,
        "timeframe": "5m",
        "decision_trace": {"ok": True},
    }


def test_save_signal_variants(db):
    assert db.save_signal("NONE-USDT", {}) == 0

    dc_id = db.save_signal("DC-USDT", {
        "analysis": _Analysis(),
        "mark_price": 101.0,
        "index_price": 102.0,
        "raw_direction": "LONG",
        "decision_trace": {"step": 1},
    })
    assert dc_id > 0
    row = db.get_recent_signals("DC-USDT")[0]
    assert row["direction"] == "LONG"
    assert row["score"] == 80 and row["level"] == "强" and row["risk"] == "LOW"
    assert row["mark_price"] == 101.0 and row["index_price"] == 102.0
    assert row["data_source"] == "test"
    assert row["decision_trace"] == {"step": 1}
    assert "analysis" not in row["raw_signal"]
    assert row["raw_signal"]["mark_price"] == 101.0

    dict_id = db.save_signal("DICT-USDT", {"analysis": {
        "direction": "SHORT", "score": 30, "level": "中", "risk": "HIGH",
        "price": 5.0, "data_source": "binance",
    }})
    assert dict_id > 0
    row = db.get_recent_signals("DICT-USDT")[0]
    assert row["direction"] == "SHORT" and row["raw_direction"] == "SHORT"
    assert row["score"] == 30 and row["price"] == 5.0
    assert row["data_source"] == "binance"
    assert row["decision_trace"] is None or row["decision_trace"] == ""

    assert db.save_signal("BAD-USDT", {"analysis": "oops"}) > 0
    row = db.get_recent_signals("BAD-USDT")[0]
    assert row["direction"] == "NEUTRAL" and row["score"] == 0
    assert row["data_source"] == "okx"


def test_save_signal_sampled_branches(db):
    sym = "SMP-USDT"
    assert db.save_signal_sampled("SM-NONE", {}) == 0
    assert db.save_signal_sampled("SM-BAD", {"analysis": "oops"}) == 0

    # dataclass 分支：首条既写信号行也写压缩快照
    assert db.save_signal_sampled("SM-DC", {"analysis": _Analysis(score=70)}) > 0
    assert _scalar(db, "SELECT COUNT(*) FROM signal_snapshots WHERE symbol='SM-DC'") == 1

    def signal_rows():
        return _scalar(db, "SELECT COUNT(*) FROM signals WHERE symbol = ?", (sym,))

    def snapshot_rows():
        return _scalar(db, "SELECT COUNT(*) FROM signal_snapshots WHERE symbol = ?", (sym,))

    # 首条：写行 + 快照
    assert db.save_signal_sampled(sym, _sig()) > 0
    assert signal_rows() == 1 and snapshot_rows() == 1
    # 完全相同的判断：不写行、不写快照
    assert db.save_signal_sampled(sym, _sig()) == 0
    assert signal_rows() == 1 and snapshot_rows() == 1
    # 评分变化超过阈值：写行，方向未变所以不写快照
    assert db.save_signal_sampled(sym, _sig(score=90)) > 0
    assert signal_rows() == 2 and snapshot_rows() == 1
    # 方向变化：写行 + 快照
    assert db.save_signal_sampled(sym, _sig(direction="SHORT", score=90)) > 0
    assert signal_rows() == 3 and snapshot_rows() == 2
    # 等级/风险变化：写行
    assert db.save_signal_sampled(sym, _sig(direction="SHORT", score=90, level="L2")) > 0
    assert db.save_signal_sampled(sym, _sig(direction="SHORT", score=90, level="L2", risk="HIGH")) > 0
    assert signal_rows() == 5
    # raw_direction 变化：写行，但方向没变，不写快照
    assert db.save_signal_sampled(
        sym, _sig(direction="SHORT", score=90, level="L2", risk="HIGH", raw_direction="NEUTRAL")
    ) > 0
    assert signal_rows() == 6 and snapshot_rows() == 2

    # heartbeat：距上次写入超过 5 分钟，即使判断未变也补一行
    state = db._signal_state[sym]
    state["written_at"] = datetime.now(timezone.utc) - timedelta(minutes=10)
    assert db.save_signal_sampled(
        sym, _sig(direction="SHORT", score=90, level="L2", risk="HIGH", raw_direction="NEUTRAL")
    ) > 0
    assert signal_rows() == 7 and snapshot_rows() == 2

    # 快照降采样到期：不写行，但补一份快照，返回 0
    state = db._signal_state[sym]
    state["snapshot_at"] = datetime.now(timezone.utc) - timedelta(minutes=10)
    assert db.save_signal_sampled(
        sym, _sig(direction="SHORT", score=90, level="L2", risk="HIGH", raw_direction="NEUTRAL")
    ) == 0
    assert signal_rows() == 7 and snapshot_rows() == 3


def test_analysis_snapshot_and_shadow_score(db):
    sid = db.save_analysis_snapshot("BTC-USDT", {"trend": 1, "momentum": 2}, trend_phase="up")
    assert sid > 0
    with sqlite3.connect(db.db_path) as conn:
        row = conn.execute(
            "SELECT trend_score, momentum_score, volume_score, oi_score, funding_score, trend_phase "
            "FROM analysis_snapshots WHERE id = ?", (sid,),
        ).fetchone()
    assert row == (1, 2, 0, 0, 0, "up")
    assert db.save_analysis_snapshot("ETH-USDT", {}) > 0

    snapshot = {"direction": "LONG", "official_score": 1, "shadow_score": 2,
                "official_oi_score": 3, "shadow_oi_score": 4, "score_version": 2}
    first = db.save_shadow_score("BTC-USDT", "15m", snapshot, 0.5)
    assert first > 0
    # 节流窗口内重复写入返回 None
    assert db.save_shadow_score("BTC-USDT", "15m", snapshot, 0.5) is None
    # min_interval_seconds=0 时允许再次写入
    assert db.save_shadow_score("BTC-USDT", "15m", snapshot, None, min_interval_seconds=0) > 0
    assert _scalar(db, "SELECT score_version FROM shadow_scores WHERE id = ?", (first,)) == 2
    assert _scalar(db, "SELECT oi_change_pct FROM shadow_scores WHERE id = ?", (first,)) == 0.5

    default_version = db.save_shadow_score("ETH-USDT", "1h", {"direction": "SHORT"}, 1.0)
    assert _scalar(db, "SELECT score_version FROM shadow_scores WHERE id = ?", (default_version,)) == 1


def test_order_flow_snapshot_roundtrip(db):
    plain = db.save_order_flow_snapshot(
        "BTC-USDT", 5,
        {"buy_volume": 1.0, "sell_volume": 2.0, "delta": -1.0, "quality": {"ok": True}},
    )
    with_payload = db.save_order_flow_snapshot(
        "ETH-USDT", 5, {"buy_volume": 3.0}, payload={"raw": [1, 2]},
    )
    assert plain > 0 and with_payload > 0

    items = db.query_order_flow_snapshots()
    assert [i["symbol"] for i in items] == ["ETH-USDT", "BTC-USDT"]
    assert items[1]["quality"] == {"ok": True}
    assert "payload_z" not in items[0]

    assert len(db.query_order_flow_snapshots(symbol="BTC-USDT")) == 1
    assert len(db.query_order_flow_snapshots(start="2000-01-01")) == 2
    assert db.query_order_flow_snapshots(end="2000-01-01") == []
    # limit 为 0 时回退到默认 200
    assert len(db.query_order_flow_snapshots(limit=0)) == 2

    # quality 非 JSON / 空串时容错为 {}
    _exec(db, "UPDATE order_flow_snapshots SET quality = 'not-json' WHERE id = ?", (plain,))
    _exec(db, "UPDATE order_flow_snapshots SET quality = '' WHERE id = ?", (with_payload,))
    assert all(item["quality"] == {} for item in db.query_order_flow_snapshots())


def test_prediction_context_roundtrip(db):
    pid = db.save_prediction("BTC-USDT", "LONG", 70, "L", "BULL", 100.0, ["a"])
    db.save_prediction_context(pid, "BTC-USDT", "15m", "bull", 1,
                               {"res": "bull"}, 45.0, {"bias": 45}, {"trend": "up"})
    ctx = db.query_prediction_context(pid)
    assert ctx["symbol"] == "BTC-USDT" and ctx["timeframe"] == "15m"
    assert ctx["mtf_resonance"] == "bull" and ctx["mtf_alignment"] == 1
    assert ctx["mtf_json"] == {"res": "bull"} and ctx["orderflow_json"] == {"bias": 45}
    assert ctx["orderflow_bias"] == 45.0 and ctx["market_json"] == {"trend": "up"}
    assert db.query_prediction_context(9999) is None

    # 允许空字段；每条预测最多一行，重复写入忽略
    pid2 = db.save_prediction("ETH-USDT", "SHORT", 30, "N", "BEAR", 2000.0, [])
    db.save_prediction_context(pid2, "ETH-USDT", None, None, None, None, None, None, None)
    ctx2 = db.query_prediction_context(pid2)
    assert ctx2["timeframe"] is None and ctx2["mtf_json"] is None and ctx2["market_json"] is None
    db.save_prediction_context(pid, "BTC-USDT", "1h", "bear", -1, None, -1.0, None, None)
    assert db.query_prediction_context(pid)["mtf_resonance"] == "bull"

    # 坏 JSON 容错为 None
    _exec(db, "UPDATE prediction_context SET mtf_json='{bad', orderflow_json='x', market_json='y' "
              "WHERE prediction_id = ?", (pid,))
    ctx = db.query_prediction_context(pid)
    assert ctx["mtf_json"] is None and ctx["orderflow_json"] is None and ctx["market_json"] is None


def test_prediction_queries_and_features(db):
    p1 = db.save_prediction("BTC-USDT", "LONG", 70, "L", "BULL", 100.0,
                            ["r1"], timeframe="15m", strategy_version="v1")
    p2 = db.save_prediction("ETH-USDT", "SHORT", 40, "N", "BEAR", 2000.0, [])

    assert db.get_last_prediction("BTC-USDT")["id"] == p1
    assert db.get_last_prediction("NONE-USDT") is None

    items, total = db.query_predictions()
    assert total == 2 and len(items) == 2
    assert items[0]["id"] == p2 and items[0]["reasons"] == []
    btc_items, btc_total = db.query_predictions(symbol="BTC-USDT")
    assert btc_total == 1 and btc_items[0]["reasons"] == ["r1"]
    assert btc_items[0]["strategy_version"] == "v1"
    assert db.query_predictions(start="2000-01-01")[1] == 2
    assert db.query_predictions(end="2000-01-01")[1] == 0
    page, page_total = db.query_predictions(limit=1, offset=1)
    assert page_total == 2 and len(page) == 1

    # reasons 坏 JSON 时保留原字符串
    _exec(db, "UPDATE predictions SET reasons = 'oops' WHERE id = ?", (p1,))
    assert db.query_predictions(symbol="BTC-USDT")[0][0]["reasons"] == "oops"

    assert db.get_prediction_features(p1) is None
    assert db.save_prediction_features(p1, "BTC-USDT", "15m", {"score": 70}, schema_version=2) is True
    assert db.get_prediction_features(p1) == {"score": 70}
    # 同一 prediction_id 覆盖写
    assert db.save_prediction_features(p1, "BTC-USDT", "15m", {"score": 71}) is True
    assert db.get_prediction_features(p1) == {"score": 71}


def test_prediction_results_and_verifiable(db):
    good = db.save_prediction("BTC-USDT", "LONG", 70, "L", "BULL", 100.0, [])
    done = db.save_prediction("ETH-USDT", "SHORT", 40, "L", "BEAR", 2000.0, [])

    def result(pid, horizon, symbol="BTC-USDT", outcome="WIN", status="verified",
               verified_at="2026-11-30T00:00:00+00:00"):
        return {
            "prediction_id": pid, "symbol": symbol, "horizon": horizon,
            "verify_status": status, "outcome": outcome, "entry_price": 100.0,
            "exit_price": 101.0, "gross_return": 0.01, "net_return": 0.009,
            "verified_at": verified_at,
        }

    assert db.add_prediction_result(result(good, "30m")) is True
    # 同一 (prediction_id, horizon) 幂等
    assert db.add_prediction_result(result(good, "30m")) is False
    assert db.get_result_keys([]) == {}
    assert db.get_result_keys([good]) == {(good, "30m"): "verified"}

    for horizon in ("30m", "1h", "4h"):
        assert db.add_prediction_result(result(done, horizon, symbol="ETH-USDT")) is True
    assert db.refresh_prediction_status(done) == "verified"

    items, total = db.query_prediction_results()
    assert total == 4 and len(items) == 4
    assert db.query_prediction_results(symbol="ETH-USDT")[1] == 3
    assert db.query_prediction_results(horizon="30m")[1] == 2
    assert db.query_prediction_results(status="verified")[1] == 4
    assert db.query_prediction_results(start="2000-01-01")[1] == 4
    assert db.query_prediction_results(end="2000-01-01")[1] == 0
    page, page_total = db.query_prediction_results(limit=2, offset=2)
    assert page_total == 4 and len(page) == 2

    # good 缺 1h/4h 仍在待回验队列；done 三个视界齐全被排除
    pending = db.get_verifiable_predictions("2999-01-01T00:00:00+00:00")
    pending_ids = {row["id"] for row in pending}
    assert good in pending_ids and done not in pending_ids
    assert db.get_verifiable_predictions("2000-01-01T00:00:00+00:00") == []

    # 只清理超过重试间隔的 failed 结果
    assert db.add_prediction_result(
        result(good, "1h", outcome=None, status="failed",
               verified_at="2000-01-01T00:00:00+00:00")
    ) is True
    assert db.add_prediction_result(
        result(good, "4h", outcome=None, status="failed",
               verified_at="2999-01-01T00:00:00+00:00")
    ) is True
    assert db.purge_stale_failed_results("2020-01-01T00:00:00+00:00") == 1


def test_context_summary_buckets(db):
    p1 = db.save_prediction("BTC-USDT", "LONG", 70, "L", "BULL", 100.0, [])
    p2 = db.save_prediction("ETH-USDT", "SHORT", 40, "L", "BEAR", 2000.0, [])
    p3 = db.save_prediction("SOL-USDT", "LONG", 55, "N", "RANGE", 20.0, [])
    db.save_prediction_context(p1, "BTC-USDT", "15m", "bull", 1, {"r": 1}, 50.0, {"b": 1}, {"m": 1})
    db.save_prediction_context(p2, "ETH-USDT", "15m", "bear", -1, None, -50.0, None, None)
    db.save_prediction_context(p3, "SOL-USDT", None, None, None, None, None, None, None)

    def add(pid, horizon, outcome):
        db.add_prediction_result({
            "prediction_id": pid, "symbol": "X", "horizon": horizon,
            "verify_status": "verified", "outcome": outcome,
            "net_return": 0.01, "gross_return": 0.01,
            "verified_at": "2026-11-30T00:00:00+00:00",
        })

    add(p1, "30m", "WIN")
    add(p1, "1h", "LOSS")
    add(p2, "30m", "LOSS")
    add(p3, "30m", "WIN")

    summary = db.context_summary(min_sample=1)
    assert summary["min_sample"] == 1
    assert "definition" in summary

    mtf = {group["bucket"]: group for group in summary["mtf_resonance"]}
    assert set(mtf) == {"bull", "bear", "unavailable"}
    assert mtf["bull"]["wins"] == 1 and mtf["bull"]["losses"] == 1
    assert mtf["bull"]["insufficient_sample"] is False
    assert mtf["bull"]["win_rate"] == 50.0
    assert mtf["unavailable"]["predictions"] == 1
    assert mtf["unavailable"]["win_rate"] == 100.0

    flow = {group["bucket"]: group for group in summary["orderflow_bias"]}
    assert set(flow) == {"bullish", "bearish", "unavailable"}
    assert flow["bullish"]["win_rate"] == 50.0
    assert flow["bearish"]["win_rate"] == 0.0
    assert flow["bearish"]["directional_accuracy"] == 0.0

    limited = db.context_summary(min_sample=100)
    for group in limited["mtf_resonance"] + limited["orderflow_bias"]:
        assert group["insufficient_sample"] is True
        assert group["win_rate"] is None
        assert group["directional_accuracy"] is None
        assert group["avg_net_return"] is None
        assert group["avg_gross_return"] is None


def test_performance_summary_and_detail(db):
    p1 = db.save_prediction("BTC-USDT", "LONG", 70, "L", "BULL", 100.0, [], timeframe="15m")
    p2 = db.save_prediction("ETH-USDT", "SHORT", 40, "N", "BEAR", 2000.0, [], timeframe="15m")
    p3 = db.save_prediction("BTC-USDT", "LONG", 55, "N", "RANGE", 100.0, [], timeframe="15m")
    db.save_prediction("SOL-USDT", "LONG", 60, "N", "RANGE", 20.0, [], timeframe="15m")

    def add(pid, horizon, outcome, status, net, gross):
        db.add_prediction_result({
            "prediction_id": pid, "symbol": "X", "horizon": horizon,
            "verify_status": status, "outcome": outcome,
            "gross_return": gross, "net_return": net,
            "mfe": 0.03, "mae": -0.005,
            "verified_at": "2026-11-30T00:00:00+00:00",
        })

    add(p1, "30m", "WIN", "verified", 0.01, 0.02)
    add(p1, "1h", "LOSS", "verified", -0.01, -0.005)
    add(p2, "30m", "FLAT", "verified", 0.0, 0.0)
    add(p3, "30m", None, "insufficient_data", None, None)

    summary = db.performance_summary()
    overall = summary["overall"]
    assert overall["predictions"] == 4
    assert overall["results"] == 4
    assert overall["verified"] == 3
    assert overall["wins"] == 1 and overall["losses"] == 1 and overall["flats"] == 1
    assert overall["insufficient_data"] == 1
    assert overall["pending_predictions"] == 1
    assert overall["win_rate"] == round(1 / 3 * 100, 2)
    assert overall["directional_accuracy"] == 50.0
    assert overall["avg_net_return"] == 0.0
    assert "definition" in summary

    by_symbol = {row["symbol"]: row for row in summary["by_symbol"]}
    assert set(by_symbol) == {"BTC-USDT", "ETH-USDT", "SOL-USDT"}
    assert by_symbol["BTC-USDT"]["predictions"] == 2
    assert by_symbol["BTC-USDT"]["results"] == 3
    assert by_symbol["BTC-USDT"]["wins"] == 1
    assert by_symbol["SOL-USDT"]["pending_predictions"] == 1

    by_horizon = {row["horizon"]: row for row in summary["by_horizon"]}
    assert set(by_horizon) == {"30m", "1h"}
    assert by_horizon["30m"]["results"] == 3
    assert by_horizon["1h"]["results"] == 1

    # 过滤条件：无匹配时计数为 0、胜率为 None
    empty = db.performance_summary(symbol="NONE-USDT")
    assert empty["overall"]["predictions"] == 0
    assert empty["overall"]["win_rate"] is None
    assert db.performance_summary(end="2000-01-01")["overall"]["predictions"] == 0
    assert db.performance_summary(start="2000-01-01")["overall"]["predictions"] == 4

    # 明细按 prediction×result 展开；无结果的预测也占一行
    items, total = db.performance_detail()
    assert total == 5 and len(items) == 5
    assert all(item["prediction_id"] for item in items)
    win_row = next(item for item in items if item["outcome"] == "WIN")
    assert win_row["gross_return"] == 2.0
    assert win_row["net_return"] == 1.0
    assert win_row["mfe"] == 3.0 and win_row["mae"] == -0.5

    assert db.performance_detail(symbol="BTC-USDT")[1] == 3
    assert db.performance_detail(horizon="30m")[1] == 3
    assert db.performance_detail(status="verified")[1] == 3
    assert db.performance_detail(start="2000-01-01")[1] == 5
    assert db.performance_detail(end="2000-01-01") == ([], 0)
    page, page_total = db.performance_detail(limit=2, offset=2)
    assert page_total == 5 and len(page) == 2
    assert db.performance_detail(symbol="NONE-USDT") == ([], 0)


def test_signal_statistics_and_recent(db):
    db.save_signal("BTC-USDT", {"analysis": {"direction": "LONG", "score": 10}})
    db.save_signal("BTC-USDT", {"analysis": {"direction": "SHORT", "score": 20}})

    stats = db.signal_stats()
    assert stats["rows"] == 2
    assert stats["file_bytes"] > 0
    assert stats["oldest"] and stats["newest"]
    assert stats["snapshot_rows"] == 0

    db.save_signal_sampled("ETH-USDT", {"analysis": {"direction": "LONG", "score": 5}})
    stats = db.signal_stats()
    assert stats["rows"] == 3
    assert stats["snapshot_rows"] == 1
    assert stats["snapshot_raw_bytes"] > 0
    assert stats["snapshot_z_bytes"] > 0

    recent = db.get_recent_signals("BTC-USDT")
    assert len(recent) == 2
    assert len(db.get_recent_signals("BTC-USDT", limit=1)) == 1

    # 坏 JSON 保留原始字符串
    _exec(db, "UPDATE signals SET raw_signal = 'oops', decision_trace = 'oops' "
              "WHERE symbol = 'BTC-USDT' AND direction = 'LONG'")
    hit = [row for row in db.get_recent_signals("BTC-USDT") if row["direction"] == "LONG"][0]
    assert hit["raw_signal"] == "oops" and hit["decision_trace"] == "oops"

    agg = db.get_signal_stats("BTC-USDT")
    assert agg["total_signals"] == 2
    assert agg["avg_score"] == 15.0 and agg["max_score"] == 20 and agg["min_score"] == 10
    assert agg["direction_counts"] == {"LONG": 1, "SHORT": 1}
    assert agg["last_signal_at"]

    empty = db.get_signal_stats("NONE-USDT")
    assert empty["total_signals"] == 0
    assert empty["avg_score"] == 0
    assert empty["max_score"] is None and empty["min_score"] is None
    assert empty["direction_counts"] == {}
    assert empty["last_signal_at"] is None


def test_prune_and_cleanup(db):
    for score in (10, 20, 30):
        db.save_signal("BTC-USDT", {"analysis": {"direction": "LONG", "score": score}})
    db.save_signal_sampled("ETH-USDT", {"analysis": {"direction": "LONG", "score": 1}})
    db.save_signal_sampled("SOL-USDT", {"analysis": {"direction": "SHORT", "score": 1}})

    old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
    old_iso = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    _exec(db, "UPDATE signals SET created_at = ? WHERE symbol = 'BTC-USDT' "
              "AND id IN (SELECT id FROM signals WHERE symbol = 'BTC-USDT' ORDER BY id ASC LIMIT 2)",
          (old_ts,))
    _exec(db, "UPDATE signal_snapshots SET created_at = ? WHERE symbol = 'ETH-USDT'", (old_ts,))

    pruned = db.prune_signals(days=7, batch_size=1)
    assert pruned["deleted"] == 2
    assert pruned["deleted_snapshots"] == 1
    assert pruned["batches"] == 3
    assert pruned["retention_days"] == 7
    assert _scalar(db, "SELECT COUNT(*) FROM signals") == 3
    assert _scalar(db, "SELECT COUNT(*) FROM signal_snapshots") == 1

    # 没有可删的行时批次归零
    again = db.prune_signals(days=7, batch_size=1)
    assert again["deleted"] == 0 and again["deleted_snapshots"] == 0 and again["batches"] == 0

    # 订单流采样：只删超期行
    old_flow = db.save_order_flow_snapshot("BTC-USDT", 5, {"buy_volume": 1.0})
    db.save_order_flow_snapshot("BTC-USDT", 5, {"buy_volume": 2.0})
    _exec(db, "UPDATE order_flow_snapshots SET created_at = ? WHERE id = ?", (old_iso, old_flow))
    flow_result = db.prune_order_flow(days=7)
    assert flow_result["deleted_orderflow"] == 1
    assert flow_result["retention_days"] == 7
    assert _scalar(db, "SELECT COUNT(*) FROM order_flow_snapshots") == 1

    # cleanup_old 清理超期 signals / analysis_snapshots，保留窗内数据
    db.save_analysis_snapshot("ETH-USDT", {"trend": 1})
    _exec(db, "UPDATE analysis_snapshots SET created_at = ? WHERE symbol = 'ETH-USDT'", (old_ts,))
    _exec(db, "UPDATE signals SET created_at = ? WHERE symbol = 'SOL-USDT'", (old_ts,))
    db.cleanup_old(days=7)
    assert _scalar(db, "SELECT COUNT(*) FROM signals") == 2
    assert _scalar(db, "SELECT COUNT(*) FROM analysis_snapshots") == 0
