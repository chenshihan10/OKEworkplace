"""v2.1 市场分析 API 路由"""
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, status
from datetime import datetime, timezone

from app.core.config import settings
from app.services.market_service import market_service
from app.services.multi_timeframe_service import multi_timeframe_service
from app.services.db_store import SignalDB
from app.services.decision_engine import build_decision_trace, compute_confidence, detect_trend_phase
from app.services.market_regime import classify_from_signal
from app.services.position_sizing import volatility_profile

router = APIRouter()


def _estimate_pending_status(symbol: str) -> dict:
    prices = market_service._latest_prices
    signals = market_service._latest_signals_cache

    estimated_bytes = 0
    missing_items = []

    if symbol not in prices:
        estimated_bytes += 1024 * 5
        missing_items.append("TickerData")

    if symbol not in signals:
        estimated_bytes += 4 * 1024 * 1024
        missing_items.append("SignalData")

    estimated_mb = round(max(estimated_bytes / (1024 * 1024), 0.45), 2)
    estimated_seconds = 5 if "SignalData" in missing_items else 2

    return {
        "status": "DATA_SYNCING",
        "symbol": symbol,
        "estimated_data_size": f"{estimated_mb} MB",
        "estimated_wait_time": f"{estimated_seconds}s",
        "missing_components": missing_items,
        "msg": "量化核心指标暂未同步完毕，系统拒绝输出存在误判风险的数据"
    }


def _generate_recommendation(analysis, capital_behavior: dict) -> dict:
    """v2.5.2：不再用「分数 ≥70 就买卖」的隐含规则。

    诊断结论（docs/progress/第10步）显示总分与后续收益无单调关系，高分反而更差，
    因此这里只给方向观察，不输出 BUY/SELL；风险提示改用资金费率历史分位。
    """
    score = analysis.score
    direction = analysis.direction
    level = analysis.level
    risk = analysis.risk
    components = analysis.components
    reasons = list(analysis.reasons)  # 复制一份
    behavior = capital_behavior.get("type", "")

    if direction == "LONG":
        signal, direction_label = "MONITOR", "偏多观察"
    elif direction == "SHORT":
        signal, direction_label = "MONITOR_SHORT", "偏空观察"
    else:
        signal, direction_label = "WAIT", "中性观望"

    # 风险调整
    if risk == "HIGH" and signal in ("MONITOR", "MONITOR_SHORT"):
        reasons.append("风险等级高，建议降低仓位或观望")

    # 资金费率拥挤提示：按历史分位，不再用绝对阈值
    percentile = analysis.indicators.get("funding_percentile")
    if percentile is not None:
        if percentile >= 90:
            reasons.append(f"资金费率处于历史高位（{percentile:.0f} 分位），多头拥挤")
        elif percentile <= 10:
            reasons.append(f"资金费率处于历史低位（{percentile:.0f} 分位），空头拥挤")

    # 资金行为补充
    if "新增资金推动" in behavior and direction == "LONG":
        reasons.append("资金行为验证：新增多头资金推动")
    elif "新增资金推空" in behavior and direction == "SHORT":
        reasons.append("资金行为验证：新增空头资金推动")
    elif "背离" in behavior:
        reasons.append(f"资金行为与方向不一致：{behavior}")

    return {
        "signal": signal,
        "direction": direction_label,
        "reason": reasons,
        "score": score,
        "level": level,
        "risk": risk,
    }


@router.get("/analysis/{symbol}")
def get_market_analysis(symbol: str, timeframe: Optional[str] = None):
    """v2.1 市场分析接口；timeframe 指定时，风险画像按该周期计算。"""
    try:
        prices = market_service._latest_prices
        signals = market_service._latest_signals_cache

        if symbol not in prices or symbol not in signals:
            pending_info = _estimate_pending_status(symbol)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=json.dumps(pending_info)
            )

        ticker = prices[symbol]
        signal = signals[symbol]
        analysis = signal.get("analysis")

        if not analysis or ticker.get("price", 0) == 0:
            pending_info = _estimate_pending_status(symbol)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=json.dumps(pending_info)
            )

        # 资金行为：需要真实买卖量（逐笔成交）才有意义。
        # 此前固定传 buy_volume=0 / sell_volume=0，分析器恒定输出“数据模糊”，属于误导性结论。
        # 在接入真实 trades 数据源之前，明确返回不可用，不再执行该计算。
        capital_behavior = {
            "type": "unavailable",
            "available": False,
            "reason": "缺少真实买卖量数据，资金行为暂不可用",
        }

        recommendation = _generate_recommendation(analysis, capital_behavior)

        # v2.5.2：方向不再给交易门槛，补充波动率与仓位建议
        # 优先用行情层已算好的结果（与预测快照共用），缺失时兜底计算
        position = signal.get("position") or volatility_profile(
            signal.get("candles") or [],
            analysis.indicators.get("atr14"),
            analysis.price,
        )
        # 指定周期时，风险画像跟随该周期（ATR/分位/止损距离/建议仓位各算一份）
        if timeframe:
            try:
                position = multi_timeframe_service.position_for(symbol, timeframe)
            except Exception as exc:  # noqa: BLE001
                position = {**position, "requested_timeframe": timeframe,
                            "request_error": str(exc)}

        # v2.2：Decision Trace + Confidence
        inputs_for_trace = signal  # signal dict 自带 ema20, ema60, rsi14, candles, etc.
        decision_trace = build_decision_trace(symbol, analysis, inputs_for_trace)
        confidence = compute_confidence(analysis, decision_trace)

        # v3.0 前置：市场状态分类（纯规则，不参与现有评分）
        market_regime = classify_from_signal(signal, analysis.price)

        return {
            "symbol": symbol,
            "price": analysis.price,
            "score": analysis.score,
            "level": analysis.level,
            "direction": analysis.direction,
            "raw_direction": signal.get("raw_direction"),        # v2.2：原始方向（过滤前）
            "direction_changed": signal.get("direction_changed", False),  # v2.2：是否发生了方向变更
            "mark_price": signal.get("mark_price", 0),
            "index_price": signal.get("index_price", 0),
            "mark_index_spread": signal.get("mark_index_spread", 0),
            "mark_index_spread_pct": signal.get("mark_index_spread_pct", 0),
            "risk": analysis.risk,
            "risk_factors": analysis.risk_factors,
            "components": analysis.components,
            "reasons": analysis.reasons,
            "indicators": analysis.indicators,
            "capital_behavior": capital_behavior,
            "recommendation": recommendation,
            "position": position,
            "position_timeframe": position.get("timeframe") or signal.get("timeframe"),
            "decision_trace": {
                "items": [vars(item) for item in decision_trace.items],
                "summary": decision_trace.summary,
            },
            "confidence": confidence,
            "trend_phase": decision_trace.trend_phase,  # v2.2：趋势阶段
            "market_regime": market_regime,  # v3.0：市场状态分类
            "data_source": analysis.data_source,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    except HTTPException as he:
        raise he
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/risk/position/{symbol}", summary="指定周期的波动率与建议仓位")
def risk_position(symbol: str, timeframe: str = "15m"):
    """风险口径跟随请求周期：4H 就用 4H 的 ATR 与分位，不复用 15m。"""
    try:
        profile = multi_timeframe_service.position_for(symbol, timeframe)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"周期或行情不可用: {exc}")
    return {"symbol": symbol, **profile}


@router.get("/market-regime/{symbol}")
def get_market_regime(symbol: str):
    """v3.0：单独查询市场状态（牛/熊/震荡/高波动/数据不足）

    该接口是只读的降级查询：数据未就绪、币种不在监控列表或判定异常时，
    统一返回 200 + regime=UNKNOWN，把原因放在 reasons/pending_info 里，
    不再抛 5xx（避免调用方把“暂未同步”当成接口故障）。
    """
    prices = market_service._latest_prices
    signals = market_service._latest_signals_cache

    if symbol not in prices or symbol not in signals:
        pending_info = _estimate_pending_status(symbol)
        return {
            "regime": "UNKNOWN",
            "label": "数据不足",
            "atr_pct": None,
            "ema_spread_pct": None,
            "reasons": [pending_info["msg"]],
            "thresholds": None,
            "symbol": symbol,
            "pending": True,
            "pending_info": pending_info,
        }

    ticker = prices[symbol]
    try:
        result = classify_from_signal(signals[symbol], ticker.get("price"))
    except Exception as e:  # 指标异常不应让整个查询报错
        return {
            "regime": "UNKNOWN",
            "label": "数据不足",
            "atr_pct": None,
            "ema_spread_pct": None,
            "reasons": [f"市场状态判定失败：{e}"],
            "thresholds": None,
            "symbol": symbol,
            "price": ticker.get("price"),
            "source": ticker.get("source"),
            "pending": False,
        }

    result["symbol"] = symbol
    result["price"] = ticker.get("price")
    result["source"] = ticker.get("source")
    return result


@router.get("/signals/history/{symbol}")
def get_signal_history(symbol: str, limit: int = 50):
    """v2.2 获取信号历史"""
    try:
        db = SignalDB()
        signals = db.get_recent_signals(symbol, limit=limit)
        stats = db.get_signal_stats(symbol)
        return {
            "symbol": symbol,
            "total": len(signals),
            "signals": signals,
            "stats": stats,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
