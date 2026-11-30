"""风险画像跟随决策周期：MTF 每周期一份 position，按需接口不固定 15m。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.multi_timeframe_service import MultiTimeframeService  # noqa: E402


def _candles(count=120, price=100.0, bar_range_pct=1.0):
    return [{"open": price, "high": price * (1 + bar_range_pct / 200),
             "low": price * (1 - bar_range_pct / 200), "close": price, "volume": 1.0}
            for _ in range(count)]


def test_compute_position_uses_requested_timeframe():
    service = MultiTimeframeService()
    requested = {}

    def fake_fetch(symbol, timeframe, limit=None):
        requested["tf"] = timeframe
        return _candles()

    service._client.fetch_candles = fake_fetch
    profile = service.compute_position("BTC-USDT", "4H")

    assert requested["tf"] == "4H"
    assert profile["available"] is True
    assert profile["timeframe"] == "4H"
    assert profile["source"] == "on_demand"
    assert profile["atr_pct"] == 1.0
    assert profile["stop_distance_pct"] == 2.0  # 2×ATR


def test_position_for_prefers_mtf_cache():
    service = MultiTimeframeService()
    service._cache["BTC-USDT"] = {
        "timeframes": [{"timeframe": "4H", "position": {"available": True, "atr_pct": 1.5}}]
    }

    def fail_fetch(*args, **kwargs):
        raise AssertionError("命中缓存时不应再取 K 线")

    service._client.fetch_candles = fail_fetch
    profile = service.position_for("BTC-USDT", "4H")
    assert profile["source"] == "mtf_cache"
    assert profile["timeframe"] == "4H"


def test_stale_row_keeps_position_key():
    service = MultiTimeframeService()
    row = service._stale_row("1H", "取数失败")
    assert "position" in row and row["position"] is None
