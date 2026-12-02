"""波动率与仓位管理（v2.5.2）。

诊断结论（docs/progress/第10步）：方向预测在当前市场没有边际，
因此这里不做方向判断，只回答两个问题：
  1. 当前波动处于自身历史的什么位置（低/中/高）；
  2. 在给定「单笔可承受风险」与「ATR 止损」下，仓位上限应该是多少。

所有参数来自 settings（OKE_RISK_PER_TRADE_PCT / OKE_MAX_POSITION_PCT /
OKE_ATR_STOP_MULTIPLIER），只读计算，不参与评分与方向。
"""
from __future__ import annotations

from typing import Dict, List, Optional

from app.core.config import settings


def _true_ranges(candles: List[dict]) -> List[float]:
    out: List[float] = []
    for i, candle in enumerate(candles):
        high = float(candle.get("high") or 0)
        low = float(candle.get("low") or 0)
        if high <= 0 or low <= 0:
            out.append(0.0)
            continue
        if i == 0:
            out.append(high - low)
            continue
        prev_close = float(candles[i - 1].get("close") or 0)
        if prev_close <= 0:
            out.append(high - low)
            continue
        out.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return out


def atr_percent_series(candles: List[dict], period: int = 14) -> List[float]:
    """滚动 ATR%（ATR / 当根收盘价），用于判断当前波动在自身历史中的分位。"""
    if len(candles) <= period:
        return []
    trs = _true_ranges(candles)
    closes = [float(c.get("close") or 0) for c in candles]
    series: List[float] = []
    for end in range(period, len(trs) + 1):
        close = closes[end - 1]
        if close <= 0:
            continue
        window = trs[end - period:end]
        series.append(sum(window) / period / close * 100)
    return series


def _percentile_rank(values: List[float], current: float) -> Optional[float]:
    if not values:
        return None
    below = sum(1 for v in values if v < current)
    equal = sum(1 for v in values if v == current)
    return round((below + 0.5 * equal) / len(values) * 100, 1)


def volatility_profile(candles: List[dict], atr14: Optional[float],
                       price: float) -> Dict:
    """返回波动率画像与建议仓位。数据不足时明确返回不可用，不给默认结论。"""
    if not price or price <= 0:
        return {"available": False, "reason": "缺少有效价格"}
    if atr14 is None or atr14 <= 0:
        return {"available": False, "reason": "缺少 ATR，波动率不可用"}

    atr_pct = atr14 / price * 100
    history = atr_percent_series(candles or [])
    percentile = _percentile_rank(history, atr_pct) if len(history) >= 20 else None

    if percentile is None:
        regime = "UNKNOWN"
        regime_label = "历史样本不足"
    elif percentile <= 25:
        regime = "LOW"
        regime_label = "低波动"
    elif percentile >= 75:
        regime = "HIGH"
        regime_label = "高波动"
    else:
        regime = "NORMAL"
        regime_label = "中波动"

    stop_pct = atr_pct * settings.atr_stop_multiplier
    if stop_pct <= 0:
        suggested = None
    else:
        suggested = min(settings.max_position_pct,
                        settings.risk_per_trade_pct / stop_pct * 100)

    return {
        "available": True,
        "atr_pct": round(atr_pct, 3),
        "atr_percentile": percentile,
        "vol_regime": regime,
        "vol_regime_label": regime_label,
        "stop_distance_pct": round(stop_pct, 3),
        "risk_per_trade_pct": settings.risk_per_trade_pct,
        "suggested_position_pct": round(suggested, 1) if suggested is not None else None,
        "max_position_pct": settings.max_position_pct,
        "note": "建议仓位 = 名义敞口占权益比例（不是保证金占用）；按可用资金百分比计，不构成方向建议",
    }


def apply_downside_scale(profile: Dict, scale: Optional[Dict]) -> Dict:
    """把下行风险刻度接到建议仓位与止损距离上；方向与评分完全不参与。

    scale 来自 downside_risk_service（HAR + RS⁻ 的分位分档）。分位越高：
    仓位按比例收缩、止损按比例放宽，保持「单笔风险预算」不变。
    刻度不可用时保留原有 ATR 口径，并明确标注原因。
    """
    if not isinstance(profile, dict) or not profile.get("available"):
        return profile
    if not scale or not scale.get("available"):
        profile["downside_scale"] = {
            "available": False,
            "reason": (scale or {}).get("reason") or "尚未计算",
        }
        return profile

    position_factor = float(scale.get("position_factor") or 1.0)
    stop_factor = float(scale.get("stop_factor") or 1.0)
    base_stop = profile.get("stop_distance_pct")
    base_position = profile.get("suggested_position_pct")

    if base_stop:
        adjusted_stop = round(base_stop * stop_factor, 3)
        adjusted_position = None
        if adjusted_stop > 0:
            adjusted_position = min(
                settings.max_position_pct,
                settings.risk_per_trade_pct / adjusted_stop * 100 * position_factor,
            )
        profile["base_stop_distance_pct"] = base_stop
        profile["base_suggested_position_pct"] = base_position
        # 系数为 1 时保持原值，避免四舍五入造成无意义的变化
        if position_factor != 1.0 or stop_factor != 1.0:
            profile["stop_distance_pct"] = adjusted_stop
            if adjusted_position is not None:
                profile["suggested_position_pct"] = round(adjusted_position, 1)

    profile["downside_scale"] = {
        "available": True,
        "bucket": scale.get("bucket"),
        "bucket_label": scale.get("bucket_label"),
        "percentile": scale.get("percentile"),
        "as_of": scale.get("as_of"),
        "schema_version": scale.get("schema_version"),
        "samples": scale.get("samples"),
        "position_factor": position_factor,
        "stop_factor": stop_factor,
        "note": "下行波动分位，仅用于调整风险预算与止损距离，不构成方向判断",
    }
    profile["note"] = (
        "建议仓位 = 名义敞口占权益比例（不是保证金占用）；"
        "已按下行风险分位调整仓位与止损距离，不构成方向建议"
    )
    return profile
