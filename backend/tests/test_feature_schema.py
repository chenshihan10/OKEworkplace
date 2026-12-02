"""P0：特征口径版本隔离（schema=2 新口径）与绩效过滤。"""
import os
import sqlite3
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.db_store import SignalDB  # noqa: E402
from app.services.performance_quality import PerformanceQuality  # noqa: E402


def _seed_prediction(db, symbol, with_features=False):
    pid = db.save_prediction(
        symbol=symbol, direction="LONG", score=50, level="参考", regime="BEAR",
        price=100.0, reasons=[], timeframe="15m", price_type="candle_close",
        strategy_version="test",
    )
    if with_features:
        db.save_prediction_features(pid, symbol, "15m", {"schema": 2}, schema_version=2)
    now = datetime.now(timezone.utc).isoformat()
    for horizon in ("30m", "1h", "4h"):
        db.add_prediction_result({
            "prediction_id": pid, "symbol": symbol, "horizon": horizon,
            "verify_status": "verified", "outcome": "WIN",
            "verified_at": now, "entry_price": 100.0, "exit_price": 101.0,
            "gross_return": 0.01, "net_return": 0.0094, "verify_version": 2,
        })
    return pid


def test_feature_schema_version_is_stored(tmp_path):
    db = SignalDB(str(tmp_path / "data"))
    pid = _seed_prediction(db, "ETH-USDT", with_features=True)
    with sqlite3.connect(db.db_path) as conn:
        version = conn.execute(
            "SELECT schema_version FROM prediction_features WHERE prediction_id = ?", (pid,)
        ).fetchone()[0]
    assert version == 2
    assert db.get_prediction_features(pid)["schema"] == 2


def test_performance_overview_defaults_to_new_schema(tmp_path):
    db = SignalDB(str(tmp_path / "data"))
    _seed_prediction(db, "BTC-USDT", with_features=False)   # 旧口径（无快照 => 1）
    _seed_prediction(db, "ETH-USDT", with_features=True)    # 新口径
    service = PerformanceQuality()
    service._db = db

    new = service.overview(schema=2)
    assert new["schema_filter"] == 2
    assert new["overall"]["predictions"] == 1
    assert new["schema_counts"] == {"1": 3, "2": 3}

    old = service.overview(schema=1)
    assert old["overall"]["predictions"] == 1

    both = service.overview(schema=None)
    assert both["overall"]["predictions"] == 2


def test_logger_writes_schema3_snapshot(tmp_path):
    """新预测的特征快照必须是 schema=3：带资金费率分位、仓位参数与下行风险刻度。"""
    from app.core.config import settings
    from app.services.prediction_logger import PredictionLogger

    db = SignalDB(str(tmp_path / "data"))
    logger = PredictionLogger()
    logger._db = db
    signal = {
        "analysis": {
            "direction": "LONG", "score": 55, "level": "参考", "reasons": ["测试"],
            "indicators": {"atr14": 0.5, "funding_percentile": 88.0},
            "components": {"trend": 20},
        },
        "candles": [
            {"ts": 1780000000000, "open": 100, "high": 101, "low": 99, "close": 100},
            {"ts": 1780000900000, "open": 100, "high": 101, "low": 99, "close": 100},
        ],
        "timeframe": "15m",
        "price": 100.0,
        "ema20": 100.0, "ema60": 99.0, "ema120": 98.0, "atr14": 0.5,
        "position": {
            "atr_pct": 0.5, "atr_percentile": 70.0, "vol_regime": "NORMAL",
            "suggested_position_pct": 25.0, "stop_distance_pct": 1.3,
            "base_stop_distance_pct": 1.0,
            "downside_scale": {
                "available": True, "schema_version": 1, "as_of": "2026-11-30",
                "bucket": "HIGH", "percentile": 82.0,
                "position_factor": 0.75, "stop_factor": 1.3,
            },
        },
        "funding_rate_dict": {"funding_rate": 0.02, "percentile": 88.0},
    }
    pid = logger.maybe_log("BTC-USDT", signal, 100.0)
    assert pid is not None
    payload = db.get_prediction_features(pid)
    assert payload["schema"] == 3
    assert payload["funding_rate"]["percentile"] == 88.0
    assert payload["funding_rate"]["window_periods"] == 100
    assert payload["volatility"]["stop_multiplier"] == settings.atr_stop_multiplier
    assert payload["volatility"]["risk_per_trade_pct"] == settings.risk_per_trade_pct
    assert payload["volatility"]["max_position_pct"] == settings.max_position_pct
    # R 的分母使用最终止损距离，并保留调整前的值便于追溯
    assert payload["volatility"]["stop_distance_pct"] == 1.3
    assert payload["volatility"]["base_stop_distance_pct"] == 1.0
    assert payload["risk_scale"]["available"] is True
    assert payload["risk_scale"]["bucket"] == "HIGH"
    assert payload["risk_scale"]["as_of"] == "2026-11-30"


def test_trend_filters_by_schema(tmp_path):
    db = SignalDB(str(tmp_path / "data"))
    _seed_prediction(db, "BTC-USDT", with_features=False)
    _seed_prediction(db, "ETH-USDT", with_features=True)
    service = PerformanceQuality()
    service._db = db

    new = service.trend(days=7, schema=2)
    assert new["schema"] == 2
    assert sum(item["verified"] for item in new["series"]) == 3
    both = service.trend(days=7, schema=None)
    assert sum(item["verified"] for item in both["series"]) == 6
