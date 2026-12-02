"""下行风险刻度（HAR + RS⁻），内部风险度量。

只回答一件事：未来 7 日的下行半方差，处于该品种自身历史的哪个分位。
用途仅限「建议仓位」与「止损距离」的风险调节：
  - 不参与方向判断与五维评分；
  - 不输出 VaR 数值，不输出任何布尔信号；
  - 不对外提供交易建议措辞。

数据口径：OKX 公开日线，只用已收盘 K 线；按 UTC 自然日聚合。
模型：RS⁻ = 当日下跌收益的平方（日线上等价于下行半方差），
用 HAR(1,7,30) 对 RS⁻ 做滚动 OLS 预测，样本不足时明确返回不可用。
"""
from __future__ import annotations

import logging
import math
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from app.core.config import settings
from app.services.db_store import SignalDB
from app.services.oke_client import OKEClient

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BAR = "1D"
HORIZON_DAYS = 7
MIN_SAMPLES_FOR_OLS = 120
PERCENTILE_HISTORY_DAYS = 365

# 分位 → 仓位/止损系数。低于中位数不放大风险，只在高分位收缩。
POSITION_FACTOR_AT_MAX = 0.7
STOP_FACTOR_AT_MAX = 1.3


def _solve_linear(matrix: List[List[float]], vector: List[float]) -> List[float]:
    a = [list(map(float, row)) + [float(y)] for row, y in zip(matrix, vector)]
    n = len(vector)
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-14:
            raise ValueError("singular HAR design matrix")
        a[col], a[pivot] = a[pivot], a[col]
        scale = a[col][col]
        a[col] = [x / scale for x in a[col]]
        for row in range(n):
            if row == col:
                continue
            factor = a[row][col]
            a[row] = [x - factor * y for x, y in zip(a[row], a[col])]
    return [a[i][-1] for i in range(n)]


def _har_row(rs: Sequence[float], i: int) -> List[float]:
    return [
        1.0,
        rs[i],
        sum(rs[max(0, i - 6):i + 1]) / min(7, i + 1),
        sum(rs[max(0, i - 29):i + 1]) / min(30, i + 1),
    ]


def _daily_series(candles: Sequence[dict]) -> Tuple[List[int], List[float], Dict[int, float]]:
    """把日线 K 线转成 (UTC 日序号, RS⁻, 收盘价)。只保留已收盘且价格有效的 K 线。"""
    days: List[int] = []
    rs: List[float] = []
    closes: Dict[int, float] = {}
    previous: Optional[float] = None
    today = int(datetime.now(timezone.utc).timestamp() // 86400)
    for candle in candles:
        if str(candle.get("confirm", "1")) != "1":
            continue
        close = float(candle.get("close") or 0)
        if close <= 0:
            continue
        try:
            ts = int(float(candle.get("ts")))
        except (TypeError, ValueError):
            continue
        if ts > 10 ** 11:
            ts //= 1000
        day = ts // 86400
        if day >= today:  # 当天未收盘，不参与
            continue
        if previous is not None:
            ret = math.log(close / previous)
            value = ret * ret if ret < 0 else 0.0
        else:
            value = 0.0
        previous = close
        closes[day] = close
        days.append(day)
        rs.append(value)
    return days, rs, closes


def _ols_forecast(rs: Sequence[float], t: int, train_window: int) -> Optional[float]:
    """在 t 时刻只用 t-7 之前已实现标签的样本拟合，返回未来 7 日 RS 预测。"""
    end = t - HORIZON_DAYS
    start = max(30, end - train_window + 1)
    samples = [
        (_har_row(rs, s), sum(rs[s + 1:s + 1 + HORIZON_DAYS]))
        for s in range(start, end + 1)
        if s + HORIZON_DAYS <= t
    ]
    if len(samples) < MIN_SAMPLES_FOR_OLS:
        return None
    x, y = zip(*samples)
    xtx = [[sum(row[j] * row[k] for row in x) for k in range(4)] for j in range(4)]
    xty = [sum(row[j] * yy for row, yy in zip(x, y)) for j in range(4)]
    try:
        beta = _solve_linear(xtx, xty)
    except ValueError:
        return None
    return max(0.0, sum(a * b for a, b in zip(beta, _har_row(rs, t))))


def _percentile_rank(values: Sequence[float], current: float) -> Optional[float]:
    if not values:
        return None
    below = sum(1 for v in values if v < current)
    equal = sum(1 for v in values if v == current)
    return round((below + 0.5 * equal) / len(values) * 100, 1)


def _bucket(percentile: Optional[float]) -> Tuple[str, str]:
    if percentile is None:
        return "UNKNOWN", "样本不足"
    if percentile <= 25:
        return "LOW", "低"
    if percentile >= 75:
        return "HIGH", "高"
    return "NORMAL", "中"


def _factors(percentile: Optional[float]) -> Tuple[float, float]:
    """分位越高，仓位越小、止损越宽。低分位不做放大，避免把风险刻度当收益信号。"""
    if percentile is None or percentile <= 50:
        return 1.0, 1.0
    k = min(1.0, (percentile - 50) / 50)
    return (round(1 - (1 - POSITION_FACTOR_AT_MAX) * k, 3),
            round(1 + (STOP_FACTOR_AT_MAX - 1) * k, 3))


class DownsideRiskService:
    def __init__(self) -> None:
        self._client = OKEClient(
            settings.oke_base_url, settings.oke_api_key, settings.oke_secret_key
        )
        self._db = SignalDB()
        self._cache: Dict[str, dict] = {}
        self._lock = threading.Lock()
        self.last_run: Optional[str] = None
        self.last_error: Optional[str] = None

    # ── 对外只读：供仓位计算使用，绝不阻塞 5 秒轮询 ─────────
    def get_scale(self, symbol: str) -> Optional[dict]:
        with self._lock:
            cached = self._cache.get(symbol)
        if cached and self._is_fresh(cached):
            return cached
        stored = self._load_stored(symbol)
        if stored and self._is_fresh(stored):
            with self._lock:
                self._cache[symbol] = stored
            return stored
        return None

    def scale_view(self, symbol: str) -> dict:
        """给界面/诊断用的摘要：只有分档与分位，没有 VaR、没有信号。"""
        scale = self.get_scale(symbol)
        if not scale:
            return {"available": False, "reason": "尚未计算或已过期"}
        return {
            "available": True,
            "bucket": scale.get("bucket"),
            "bucket_label": scale.get("bucket_label"),
            "percentile": scale.get("percentile"),
            "as_of": scale.get("as_of"),
            "schema_version": scale.get("schema_version"),
            "position_factor": scale.get("position_factor"),
            "stop_factor": scale.get("stop_factor"),
            "note": "下行波动分位，仅用于调整建议仓位与止损距离，不构成方向判断",
        }

    # ── 计算与缓存 ───────────────────────────────────────
    @staticmethod
    def _is_fresh(payload: dict) -> bool:
        try:
            computed = datetime.fromisoformat(payload.get("computed_at"))
        except (TypeError, ValueError):
            return False
        if computed.tzinfo is None:
            computed = computed.replace(tzinfo=timezone.utc)
        max_age = timedelta(hours=max(1, settings.risk_scale_refresh_hours))
        if datetime.now(timezone.utc) - computed > max_age:
            return False
        # as_of 是最后一根已收盘日线；UTC 与本地跨日时会比今天早一天，
        # 因此只要求不落后 2 天，避免把正常的隔日数据误判为过期。
        try:
            as_of = datetime.fromisoformat(payload.get("as_of")).date()
        except (TypeError, ValueError):
            return False
        today = datetime.now(timezone.utc).date()
        return (today - as_of).days <= 2

    def _load_stored(self, symbol: str) -> Optional[dict]:
        try:
            return self._db.get_latest_risk_scale(symbol, BAR, SCHEMA_VERSION)
        except Exception as exc:  # noqa: BLE001 —— 读缓存失败不影响主流程
            logger.warning("读取下行风险刻度失败 %s: %s", symbol, exc)
            return None

    def compute(self, symbol: str, candles: Sequence[dict]) -> Optional[dict]:
        days, rs, _ = _daily_series(candles)
        if len(rs) < MIN_SAMPLES_FOR_OLS + HORIZON_DAYS + 30:
            return {
                "symbol": symbol,
                "available": False,
                "reason": f"历史样本不足（{len(rs)} 个交易日）",
            }

        train_window = max(MIN_SAMPLES_FOR_OLS + HORIZON_DAYS, min(600, len(rs)))
        history: List[float] = []
        current: Optional[float] = None
        # 只需要最近一年多的预测值来定位分位，避免每次全量重算 900 天
        start_t = max(0, len(rs) - PERCENTILE_HISTORY_DAYS - 1)
        for t in range(start_t, len(rs)):
            forecast = _ols_forecast(rs, t, train_window)
            if forecast is None:
                continue
            if t < len(rs) - 1:
                history.append(forecast)
            else:
                current = forecast
        if current is None:
            return {"symbol": symbol, "available": False, "reason": "HAR 拟合失败"}

        recent = history[-PERCENTILE_HISTORY_DAYS:]
        percentile = _percentile_rank(recent, current)
        if percentile is not None and len(recent) < settings.risk_scale_min_history:
            percentile = None
        bucket, label = _bucket(percentile)
        position_factor, stop_factor = _factors(percentile)
        return {
            "schema_version": SCHEMA_VERSION,
            "symbol": symbol,
            "available": True,
            "bar": BAR,
            "horizon_days": HORIZON_DAYS,
            "as_of": datetime.fromtimestamp(days[-1] * 86400, timezone.utc).date().isoformat(),
            "computed_at": datetime.now(timezone.utc).isoformat(),
            "samples": {
                "daily_days": len(rs),
                "har_train": train_window,
                "percentile_history": len(recent),
            },
            "forecast_rs": round(current, 8),
            "percentile": percentile,
            "bucket": bucket,
            "bucket_label": label,
            "position_factor": position_factor,
            "stop_factor": stop_factor,
            "method": "HAR(1,7,30)+RS-",
        }

    def refresh_symbol(self, symbol: str) -> Optional[dict]:
        candles = self._client.fetch_history_candles(
            symbol, BAR, settings.risk_scale_lookback_days
        )
        payload = self.compute(symbol, candles)
        if not payload or not payload.get("available", True):
            logger.info("下行风险刻度不可用 %s: %s", symbol, (payload or {}).get("reason"))
            return None
        with self._lock:
            self._cache[symbol] = payload
        try:
            self._db.save_risk_scale(payload)
        except Exception as exc:  # noqa: BLE001 —— 落库失败不影响本次计算
            logger.warning("下行风险刻度落库失败 %s: %s", symbol, exc)
        return payload

    def refresh_all(self, symbols: Sequence[str]) -> dict:
        """按天缓存：只刷新过期或有新交易日的品种。"""
        refreshed, skipped, failed = [], [], []
        for symbol in list(dict.fromkeys(symbols)):
            try:
                if self.get_scale(symbol):
                    skipped.append(symbol)
                    continue
                self.refresh_symbol(symbol)
                refreshed.append(symbol)
            except Exception as exc:  # noqa: BLE001 —— 单品种失败不影响其它
                failed.append({"symbol": symbol, "error": str(exc)})
                logger.warning("下行风险刻度刷新失败 %s: %s", symbol, exc)
        self.last_run = datetime.now(timezone.utc).isoformat()
        self.last_error = failed[0]["error"] if failed else None
        return {"refreshed": refreshed, "skipped": skipped, "failed": failed}

    def status(self) -> dict:
        with self._lock:
            cached = {
                symbol: {
                    "bucket": item.get("bucket"),
                    "percentile": item.get("percentile"),
                    "as_of": item.get("as_of"),
                }
                for symbol, item in self._cache.items()
            }
        return {
            "enabled": settings.risk_scale_enabled,
            "schema_version": SCHEMA_VERSION,
            "bar": BAR,
            "last_run": self.last_run,
            "last_error": self.last_error,
            "cached": cached,
        }


downside_risk_service = DownsideRiskService()
