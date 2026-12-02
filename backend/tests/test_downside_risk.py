"""下行风险刻度：日线聚合、分位分档、仓位/止损调节与落库往返。

全部离线：不访问 OKX，不启动调度器，不读写生产数据库。
"""
import math
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import downside_risk_service as drs  # noqa: E402
from app.services.db_store import SignalDB  # noqa: E402
from app.services.performance_quality import PerformanceQuality  # noqa: E402
from app.services.position_sizing import apply_downside_scale  # noqa: E402


def _daily_candles(count: int, seed: float = 0.01):
    """构造一段确定的日线：交替涨跌，保证 RS 有波动但不随机。"""
    candles = []
    price = 100.0
    start = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    for i in range(count):
        change = 1 + math.sin(i * 0.7) * 0.02 + (seed if i % 5 == 0 else -seed * 0.6)
        nxt = price * change
        candles.append({
            "ts": start + i * 86400_000,
            "open": price, "high": max(price, nxt) * 1.001,
            "low": min(price, nxt) * 0.999, "close": nxt,
            "confirm": "1",
        })
        price = nxt
    return candles


def test_daily_series_drops_today_and_unconfirmed():
    candles = _daily_candles(5)
    today = int(datetime.now(timezone.utc).timestamp() * 1000) // 86400_000
    candles.append({
        "ts": today * 86400_000, "open": 1, "high": 1, "low": 1, "close": 1, "confirm": "1",
    })
    candles.append({
        "ts": (today + 1) * 86400_000, "open": 1, "high": 1, "low": 1, "close": 1, "confirm": "0",
    })
    days, rs, closes = drs._daily_series(candles)
    assert len(days) == 5
    assert all(day != today for day in days)
    assert all(value >= 0 for value in rs)
    assert len(closes) == 5


def test_compute_bucket_and_factors_monotonic():
    service = drs.DownsideRiskService()
    payload = service.compute("BTC-USDT", _daily_candles(420))
    assert payload["available"] is True
    assert payload["schema_version"] == drs.SCHEMA_VERSION
    assert payload["as_of"] and payload["computed_at"]
    assert payload["samples"]["daily_days"] == 420
    assert payload["bucket"] in ("LOW", "NORMAL", "HIGH", "UNKNOWN")

    low_pos, low_stop = drs._factors(10)
    high_pos, high_stop = drs._factors(95)
    mid_pos, mid_stop = drs._factors(50)
    assert low_pos == low_stop == mid_pos == mid_stop == 1.0
    assert high_pos < 1.0 < high_stop  # 高分位：减仓、放宽止损


def test_compute_marks_insufficient_history():
    service = drs.DownsideRiskService()
    payload = service.compute("NEW-USDT", _daily_candles(40))
    assert payload["available"] is False
    assert "样本不足" in payload["reason"]


def test_apply_downside_scale_adjusts_position_and_stop():
    profile = {
        "available": True,
        "atr_pct": 2.0,
        "stop_distance_pct": 4.0,
        "suggested_position_pct": 6.3,
        "vol_regime": "NORMAL",
    }
    scale = {
        "available": True, "schema_version": 1, "as_of": "2026-12-01",
        "bucket": "HIGH", "bucket_label": "高", "percentile": 95.0,
        "position_factor": 0.7, "stop_factor": 1.3,
    }
    result = apply_downside_scale(dict(profile), scale)

    assert result["base_stop_distance_pct"] == 4.0
    assert result["base_suggested_position_pct"] == 6.3
    assert result["stop_distance_pct"] == pytest.approx(5.2)
    assert result["suggested_position_pct"] < 6.3
    assert result["downside_scale"]["bucket"] == "HIGH"
    # 方向/评分相关字段不参与：这里只改风险参数
    assert result["vol_regime"] == "NORMAL"


def test_apply_downside_scale_without_scale_keeps_atr():
    profile = {"available": True, "stop_distance_pct": 4.0,
               "suggested_position_pct": 6.3}
    result = apply_downside_scale(dict(profile), None)
    assert result["stop_distance_pct"] == 4.0
    assert result["suggested_position_pct"] == 6.3
    assert result["downside_scale"]["available"] is False


def test_risk_scale_roundtrip(tmp_path):
    db = SignalDB(db_dir=str(tmp_path))
    payload = {
        "schema_version": 1, "symbol": "BTC-USDT", "bar": "1D", "as_of": "2026-12-01",
        "computed_at": "2026-12-01T00:00:00+00:00",
        "samples": {"daily_days": 300, "har_train": 300, "percentile_history": 200},
        "forecast_rs": 0.0012, "percentile": 61.2,
        "bucket": "NORMAL", "bucket_label": "中",
        "position_factor": 0.93, "stop_factor": 1.04,
    }
    db.save_risk_scale(payload)
    stored = db.get_latest_risk_scale("BTC-USDT", "1D", 1)
    assert stored["bucket"] == "NORMAL"
    assert stored["samples"]["daily_days"] == 300
    assert db.get_risk_scale("BTC-USDT", "2026-12-01")["percentile"] == 61.2
    # 不同口径版本互不覆盖
    assert db.get_latest_risk_scale("BTC-USDT", "1D", 2) is None


def test_stop_distance_reads_final_value_for_schema3():
    import json
    import zlib

    payload = {
        "volatility": {"atr_pct": 2.0, "stop_multiplier": 2.0, "stop_distance_pct": 5.2},
        "risk_scale": {"schema_version": 1},
    }
    blob = zlib.compress(json.dumps(payload).encode("utf-8"))
    assert PerformanceQuality._stop_distance_pct(3, blob) == 5.2
    # schema 2 继续用 ATR × 倍数，不受新字段影响
    assert PerformanceQuality._stop_distance_pct(2, blob) == 4.0


# ─── 冷启动：刻度未就绪时不落空快照，事后再补齐 ────────────
def _signal_with_scale(available: bool) -> dict:
    return {
        "analysis": {
            "direction": "LONG", "score": 55, "level": "参考", "reasons": ["测试"],
            "indicators": {"atr14": 0.5, "funding_percentile": 50.0},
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
            "available": True, "atr_pct": 0.5, "atr_percentile": 70.0,
            "vol_regime": "NORMAL", "suggested_position_pct": 25.0,
            "stop_distance_pct": 1.0,
            "downside_scale": {"available": available, "schema_version": 1,
                               "as_of": "2026-11-30", "bucket": "HIGH",
                               "percentile": 82.0, "position_factor": 0.75,
                               "stop_factor": 1.3},
        },
    }


def test_logger_skips_prediction_until_scale_ready(tmp_path):
    from app.services.prediction_logger import PredictionLogger

    db = SignalDB(str(tmp_path / "data"))
    logger = PredictionLogger()
    logger._db = db

    assert logger.maybe_log("BTC-USDT", _signal_with_scale(False), 100.0) is None
    assert db.get_last_prediction("BTC-USDT") is None

    prediction_id = logger.maybe_log("BTC-USDT", _signal_with_scale(True), 100.0)
    assert prediction_id is not None
    payload = db.get_prediction_features(prediction_id)
    assert payload["risk_scale"]["available"] is True
    assert payload["risk_scale"]["bucket"] == "HIGH"


def test_backfill_risk_scale_uses_prior_snapshot_only(tmp_path):
    from datetime import timedelta

    from app.services.prediction_logger import PredictionLogger

    db = SignalDB(str(tmp_path / "data"))
    logger = PredictionLogger()
    logger._db = db

    older = (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()
    db.save_risk_scale({
        "schema_version": 1, "symbol": "BTC-USDT", "bar": "1D", "as_of": older,
        "computed_at": datetime.now(timezone.utc).isoformat(),
        "samples": {"daily_days": 500, "har_train": 500, "percentile_history": 365},
        "percentile": 81.0, "bucket": "HIGH", "bucket_label": "高",
        "position_factor": 0.75, "stop_factor": 1.3,
    })

    pid = db.save_prediction("BTC-USDT", "LONG", 50, "参考", "TREND", 100.0, ["x"])
    db.save_prediction_features(pid, "BTC-USDT", "15m", {
        "schema": 3, "risk_scale": {"available": False, "reason": "尚未计算"},
        "volatility": {"stop_distance_pct": 1.0},
    }, 3)
    created_at_before = db._connect().execute(
        "SELECT created_at FROM prediction_features WHERE prediction_id = ?", (pid,)
    ).fetchone()[0]

    # 另一个品种没有任何历史快照，应保持不可补
    pid2 = db.save_prediction("ETH-USDT", "SHORT", 40, "参考", "TREND", 100.0, ["x"])
    db.save_prediction_features(pid2, "ETH-USDT", "15m", {
        "schema": 3, "risk_scale": {"available": False, "reason": "尚未计算"},
    }, 3)

    result = logger.backfill_risk_scale()
    assert result == {"filled": 1, "unfillable": 1}

    payload = db.get_prediction_features(pid)
    assert payload["risk_scale"]["available"] is True
    assert payload["risk_scale"]["bucket"] == "HIGH"
    assert payload["risk_scale"]["as_of"] == older
    assert payload["risk_scale"]["backfilled"] is True
    # 原始写入时间不被改写
    created_at_after = db._connect().execute(
        "SELECT created_at FROM prediction_features WHERE prediction_id = ?", (pid,)
    ).fetchone()[0]
    assert created_at_before == created_at_after
    assert (db.get_prediction_features(pid2)["risk_scale"])["available"] is False
