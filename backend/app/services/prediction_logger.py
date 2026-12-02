"""V3.0 Prediction Logger：把“有方向”的判断落库，供后续 Future Validator 回验。

节流规则（避免 5 秒轮询刷表）：
  1. 只记录 direction 为 LONG / SHORT 的判断，NEUTRAL 不入库；
  2. 同一币种 + 同一周期，同一根 K 线只记一条（按已收盘 K 线的收盘时刻去重）；
  3. 跨 K 线后：方向变化立即记录；方向未变时，距上一条记录超过
     OKE_PREDICTION_MIN_INTERVAL_MINUTES（默认 30 分钟）才再记一条。
说明：第 2 条是硬去重。LONG/SHORT 在噪声里来回抖时会逐次触发“方向变化立即记录”，
曾出现一根 15m K 线写入 252 条的情况，因此每条记录必须先通过 K 线去重。
回验字段（verify_status/verified_at/outcome/price_after/pnl_pct）本轮留空。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from app.core.config import APP_VERSION, settings
from app.services.db_store import SignalDB
from app.services.market_regime import classify_from_signal

PRICE_TYPE = "candle_close"
# 特征快照口径版本：
#   1 = 旧口径（funding 恒 7、无仓位参数）
#   2 = v2.5.2 起的分位/仓位口径
#   3 = 2.5.3 起加入下行风险刻度（HAR + RS⁻），止损距离可能已被风险分位调整
# 新口径必须升版本，避免与旧样本混算。
FEATURE_SCHEMA_VERSION = 3
FUNDING_WINDOW_PERIODS = 100
FUNDING_WINDOW_APPROX_DAYS = 33

# 周期 → 秒数。用于把「已收盘 K 线」换算成该 K 线的收盘时刻。
TIMEFRAME_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1H": 3600, "2H": 7200, "4H": 14400, "1D": 86400, "1W": 604800,
}


class PredictionLogger:
    def __init__(self) -> None:
        self._db = SignalDB()

    @staticmethod
    def _field(analysis, name: str, default=None):
        if analysis is None:
            return default
        if isinstance(analysis, dict):
            return analysis.get(name, default)
        return getattr(analysis, name, default)

    def maybe_log(self, symbol: str, signal: dict, price: Optional[float]) -> Optional[int]:
        """满足节流条件时写入一条预测，返回记录 ID；否则返回 None。"""
        analysis = (signal or {}).get("analysis")
        direction = self._field(analysis, "direction")
        if direction not in ("LONG", "SHORT"):
            return None

        # 价格口径统一为「K 线收盘」：取最后一根已收盘 K 线的 close，
        # 与 Future Validator 的 exit_price 口径保持一致，避免 last/close 混用。
        candles = (signal or {}).get("candles") or []
        entry_price = None
        if len(candles) >= 2:
            entry_price = float(candles[-2].get("close") or 0) or None
        elif candles:
            entry_price = float(candles[-1].get("close") or 0) or None
        if entry_price is None:
            return None

        timeframe = (signal or {}).get("timeframe") or "15m"
        close_ts = self._candle_close_ts(candles, timeframe)

        last = self._db.get_last_prediction(symbol)
        # 硬去重：同一币种 + 同一周期，同一根 K 线只允许一条。
        # created_at 是写入时刻，写入发生在 K 线收盘后几秒内，
        # 因此「上一条写入时刻 >= 本根 K 线收盘时刻」即可判定该 K 线已记过。
        if last and close_ts is not None and last.get("timeframe") == timeframe:
            last_ts = self._to_epoch(last.get("created_at"))
            if last_ts is not None and last_ts >= close_ts - 2:
                return None

        if last and last.get("direction") == direction:
            elapsed = self._elapsed_minutes(last.get("created_at"))
            if elapsed is not None and elapsed < settings.prediction_min_interval_minutes:
                return None

        # 风险刻度未就绪时不落库：否则会写下 risk_scale 为空的 schema 3 快照，
        # 与后续样本混算。行情每 5 秒刷新一次，刻度算完后本根 K 线会自动补写。
        position = (signal or {}).get("position") or {}
        if settings.risk_scale_enabled and position.get("available"):
            downside = position.get("downside_scale") or {}
            if not downside.get("available"):
                return None

        regime = classify_from_signal(signal or {}, entry_price)
        score = self._field(analysis, "score", 0) or 0
        level = self._field(analysis, "level", "") or ""
        reasons = self._field(analysis, "reasons", []) or []

        prediction_id = self._db.save_prediction(
            symbol=symbol,
            direction=direction,
            score=score,
            level=level,
            regime=regime.get("regime", "UNKNOWN"),
            price=entry_price,
            reasons=list(reasons)[:5],
            timeframe=timeframe,
            price_type=PRICE_TYPE,
            strategy_version=APP_VERSION,
        )
        # 完整特征快照：只对新预测生效（历史数据没有可回补的特征）
        if prediction_id:
            try:
                self._db.save_prediction_features(
                    prediction_id, symbol, timeframe,
                    self._feature_payload(
                        symbol, timeframe, entry_price, direction, score,
                        level, regime, reasons, signal or {},
                    ),
                    schema_version=FEATURE_SCHEMA_VERSION,
                )
            except Exception as exc:  # noqa: BLE001  快照失败不影响预测落库
                import logging
                logging.getLogger(__name__).warning("prediction features not saved: %s", exc)
        return prediction_id

    def _feature_payload(self, symbol: str, timeframe: str, entry_price: float,
                         direction: str, score, level: str, regime: dict,
                         reasons, signal: dict) -> dict:
        """把决策时刻可见的输入固化下来，便于日后复现/评估，不必回查历史快照。"""
        analysis = (signal or {}).get("analysis")
        indicators = self._field(analysis, "indicators", {}) or {}
        components = self._field(analysis, "components", {}) or {}
        oi = signal.get("open_interest") or {}
        funding = signal.get("funding_rate_dict") or {}
        position = signal.get("position") or {}
        return {
            "schema": FEATURE_SCHEMA_VERSION,
            "symbol": symbol,
            "timeframe": timeframe,
            "price": entry_price,
            "price_type": PRICE_TYPE,
            "direction": direction,
            "score": score,
            "level": level,
            "regime": regime,
            "reasons": list(reasons)[:10],
            "indicators": indicators,
            "components": components,
            "cvd": signal.get("cvd"),
            "cvd_change": signal.get("cvd_change"),
            # 信号里的 OI 变化率/资金费率是扁平字段，缺嵌套 dict 时回退到它们
            "open_interest": {
                "open_interest": oi.get("open_interest"),
                "change_pct": oi.get("change_pct", signal.get("oi_change_pct")),
            },
            "funding_rate": {
                "funding_rate": funding.get("funding_rate", signal.get("funding_rate")),
                "percentile": funding.get("percentile"),
                "window_periods": FUNDING_WINDOW_PERIODS,
                "window_approx_days": FUNDING_WINDOW_APPROX_DAYS,
                "next_funding_time": funding.get("next_funding_time"),
            },
            "volatility": {
                "atr_pct": position.get("atr_pct"),
                "atr_percentile": position.get("atr_percentile"),
                "vol_regime": position.get("vol_regime"),
                "stop_multiplier": settings.atr_stop_multiplier,
                "risk_per_trade_pct": settings.risk_per_trade_pct,
                "max_position_pct": settings.max_position_pct,
                "suggested_position_pct": position.get("suggested_position_pct"),
                # 最终止损距离（可能已被下行风险分位放宽），R 的分母以此为准
                "stop_distance_pct": position.get("stop_distance_pct"),
                "base_stop_distance_pct": position.get("base_stop_distance_pct"),
                "base_suggested_position_pct": position.get("base_suggested_position_pct"),
            },
            "risk_scale": self._risk_scale_payload(position.get("downside_scale") or {}),
            "mark_price": signal.get("mark_price"),
            "index_price": signal.get("index_price"),
            "strategy_version": APP_VERSION,
        }

    def backfill_risk_scale(self, limit: int = 500) -> dict:
        """补齐冷启动时写下的空风险刻度。

        只使用预测日之前最近的一条快照，避免用未来数据回填；补写的记录会带
        `backfilled: true`，与预测当时就带刻度的样本可区分。
        """
        filled = 0
        unfillable = 0
        for prediction_id, symbol, created_at, _blob in self._db.list_prediction_features(
            FEATURE_SCHEMA_VERSION, limit
        ):
            payload = self._db.get_prediction_features(prediction_id)
            if not payload:
                continue
            if (payload.get("risk_scale") or {}).get("available"):
                continue
            day = str(created_at or "")[:10]
            snapshot = self._db.get_risk_scale_before(symbol, day) if day else None
            if not snapshot:
                unfillable += 1
                continue
            block = self._risk_scale_payload({**snapshot, "available": True})
            block["backfilled"] = True
            payload["risk_scale"] = block
            self._db.update_prediction_feature_payload(prediction_id, payload)
            filled += 1
        return {"filled": filled, "unfillable": unfillable}

    @staticmethod
    def _risk_scale_payload(scale: dict) -> dict:
        """风险刻度的可追溯快照：口径版本、as_of、样本数都留档，便于日后复核。

        只做内部评估，不进入任何对外信号；forecast_rs 是下行半方差的原始预测值，
        不是 VaR，也不作为阈值使用。
        """
        if not scale.get("available"):
            return {"available": False, "reason": scale.get("reason") or "未启用"}
        return {
            "available": True,
            "schema_version": scale.get("schema_version"),
            "as_of": scale.get("as_of"),
            "bucket": scale.get("bucket"),
            "percentile": scale.get("percentile"),
            "samples": scale.get("samples"),
            "position_factor": scale.get("position_factor"),
            "stop_factor": scale.get("stop_factor"),
        }

    @staticmethod
    def _candle_close_ts(candles, timeframe: str) -> Optional[float]:
        """已收盘 K 线（candles[-2]）的收盘时刻（epoch 秒）。

        candles 为升序，最后一条是正在形成的 K 线；入库价格也取 candles[-2].close，
        两者口径一致。周期未知或缺少时间戳时返回 None（退化为只按方向/间隔节流）。
        """
        secs = TIMEFRAME_SECONDS.get(timeframe)
        if not secs or len(candles) < 2:
            return None
        raw = candles[-2].get("ts")
        if raw is None:
            return None
        try:
            ts = int(float(raw))
        except (TypeError, ValueError):
            return None
        if ts > 10 ** 11:  # 毫秒时间戳
            ts //= 1000
        return ts - ts % secs + secs

    @staticmethod
    def _to_epoch(created_at: Optional[str]) -> Optional[float]:
        if not created_at:
            return None
        try:
            ts = datetime.fromisoformat(created_at)
        except ValueError:
            return None
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.timestamp()

    @staticmethod
    def _elapsed_minutes(created_at: Optional[str]) -> Optional[float]:
        if not created_at:
            return None
        try:
            ts = datetime.fromisoformat(created_at)
        except ValueError:
            return None
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds() / 60


prediction_logger = PredictionLogger()
