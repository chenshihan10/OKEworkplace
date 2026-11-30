"""风险视角聚合：R 倍数、止损触发、MFE/MAE、成本占比（全部来自既有字段）。"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.db_store import SignalDB  # noqa: E402
from app.services.performance_quality import PerformanceQuality  # noqa: E402

NOW = datetime.now(timezone.utc).isoformat()


def _add_result(db, pid, horizon, gross, net, mfe, mae):
    db.add_prediction_result({
        "prediction_id": pid, "symbol": "BTC-USDT", "horizon": horizon,
        "verify_status": "verified", "outcome": "WIN" if net > 0 else "LOSS",
        "verified_at": NOW, "entry_price": 100.0, "exit_price": 100.0,
        "gross_return": gross, "net_return": net, "mfe": mfe, "mae": mae,
        "estimated_cost": 0.0014, "verify_version": 2,
    })


def test_risk_view_uses_snapshot_stop_distance(tmp_path):
    db = SignalDB(str(tmp_path / "data"))
    snap = db.save_prediction(symbol="BTC-USDT", direction="LONG", score=50,
                              level="参考", regime="BEAR", price=100.0, reasons=[],
                              timeframe="15m", price_type="candle_close",
                              strategy_version="t")
    db.save_prediction_features(snap, "BTC-USDT", "15m",
                                {"schema": 2, "volatility": {"atr_pct": 1.0,
                                                             "stop_multiplier": 2.0}},
                                schema_version=2)
    _add_result(db, snap, "30m", 0.012, 0.0106, 0.015, 0.005)
    _add_result(db, snap, "1h", -0.02, -0.0214, 0.004, 0.025)
    _add_result(db, snap, "4h", 0.0, -0.0014, 0.006, 0.019)

    no_feat = db.save_prediction(symbol="ETH-USDT", direction="SHORT", score=40,
                                 level="参考", regime="BEAR", price=100.0, reasons=[],
                                 timeframe="15m", price_type="candle_close",
                                 strategy_version="t")
    _add_result(db, no_feat, "30m", 0.01, 0.0086, 0.01, 0.02)

    legacy = db.save_prediction(symbol="SOL-USDT", direction="LONG", score=40,
                                level="参考", regime="BEAR", price=100.0, reasons=[],
                                timeframe="15m", price_type="candle_close",
                                strategy_version="t")
    db.save_prediction_features(legacy, "SOL-USDT", "15m",
                                {"schema": 1, "price": 100.0,
                                 "analysis": {"indicators": {"atr14": 1.0}}},
                                schema_version=1)
    _add_result(db, legacy, "30m", 0.011, 0.01, 0.012, 0.004)

    service = PerformanceQuality()
    service._db = db
    view = service.risk_view()

    assert view["sample"]["results"] == 5
    assert view["sample"]["r_available"] == 4          # 无快照的那条不算 R
    assert view["sample"]["r_coverage_pct"] == 80.0
    assert view["r"]["median"] == 0.215                # [-1.07, -0.07, 0.5, 0.53]
    assert sum(b["count"] for b in view["r"]["buckets"]) == 4
    assert view["stop"]["triggered"] == 1
    assert view["stop"]["trigger_rate_pct"] == 25.0
    assert view["excursion"]["samples"] == 5
    assert view["cost"]["per_trade_pct"] == 0.14
    assert view["cost"]["gross_le_cost_samples"] == 2  # -2.0% 与 0.0%
    assert view["cost"]["gross_le_cost_share_pct"] == 40.0
    assert view["by_horizon"][0]["horizon"] == "1h" or view["by_horizon"][0]["horizon"] == "30m"
