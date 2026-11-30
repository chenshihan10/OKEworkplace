"""v2.5.2：总分语义、资金费率分位、波动率仓位建议。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.model.market_score import _score_funding, _score_to_level  # noqa: E402
from app.services.position_sizing import volatility_profile  # noqa: E402


def test_level_is_no_longer_a_strength_tier():
    for score in (0, 40, 55, 70, 85, 100):
        assert _score_to_level(score) == "参考"


FUNDING_CASES = [
    # (方向, 分位, 期望分数)
    ("LONG", 5, 10),
    ("LONG", 25, 7),
    ("LONG", 50, 5),
    ("LONG", 80, 3),
    ("LONG", 95, 1),
    ("SHORT", 95, 10),
    ("SHORT", 80, 7),
    ("SHORT", 50, 5),
    ("SHORT", 25, 3),
    ("SHORT", 5, 1),
]


@pytest.mark.parametrize("direction,percentile,expected", FUNDING_CASES)
def test_funding_uses_history_percentile(direction, percentile, expected):
    assert _score_funding(direction, 0.0, percentile) == expected


def test_funding_percentile_edge_is_inclusive_and_clamped():
    assert _score_funding("LONG", 0.0, 10) == 10
    assert _score_funding("LONG", 0.0, 90) == 3
    assert _score_funding("SHORT", 0.0, 90) == 10
    # 越界分位应被夹到 0-100，不抛异常
    assert _score_funding("LONG", 0.0, -5) == 10
    assert _score_funding("LONG", 0.0, 130) == 1


def test_funding_falls_back_to_absolute_bands_without_history():
    assert _score_funding("LONG", 0.0, None) == 7
    assert _score_funding("LONG", 0.06, None) == 1
    assert _score_funding("SHORT", -0.06, None) == 1
    assert _score_funding("NEUTRAL", 0.0, None) == 5
    # 分位一旦可用，常数病灶不再出现
    assert _score_funding("LONG", 0.0, 50) == 5


def _candles(bar_range_pct: float, count: int = 60, price: float = 100.0):
    candles = []
    for i in range(count):
        high = price * (1 + bar_range_pct / 200)
        low = price * (1 - bar_range_pct / 200)
        candles.append({"open": price, "high": high, "low": low,
                        "close": price, "volume": 1.0})
    return candles


def test_position_shrinks_as_volatility_rises():
    low_vol = _candles(0.5)
    high_vol = _candles(3.0)
    prof_low = volatility_profile(low_vol, atr14=0.5, price=100.0)
    prof_high = volatility_profile(high_vol, atr14=3.0, price=100.0)

    assert prof_low["available"] and prof_high["available"]
    assert prof_low["suggested_position_pct"] > prof_high["suggested_position_pct"]
    assert prof_low["suggested_position_pct"] <= settings.max_position_pct
    assert prof_low["stop_distance_pct"] == pytest.approx(
        0.5 * settings.atr_stop_multiplier, rel=1e-6)


def test_position_unavailable_without_atr():
    prof = volatility_profile(_candles(1.0), atr14=None, price=100.0)
    assert prof["available"] is False
    assert "ATR" in prof["reason"]
