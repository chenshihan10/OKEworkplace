from __future__ import annotations

import json
import logging
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.services.alert_store import AlertStore
from app.services.direction_tracker import DirectionTracker
from app.services.event_bus import event_bus
from app.services.db_store import SignalDB
from app.models import WatchItem
from app.services.oke_client import OKEClient
from app.services.signal_engine import signal_engine
from app.services.position_sizing import apply_downside_scale, volatility_profile
from app.services.prediction_logger import prediction_logger
from app.services.prediction_context import prediction_context_service

# 持久化文件路径
if getattr(sys, 'frozen', False):
    from app.core.paths import DATA_DIR
    WATCHLIST_FILE = DATA_DIR / "watchlist.json"
else:
    WATCHLIST_FILE = Path(__file__).resolve().parent.parent.parent / "watchlist.json"


def _load_watchlist() -> list[WatchItem]:
    try:
        if WATCHLIST_FILE.exists() and WATCHLIST_FILE.stat().st_size > 4:
            with open(WATCHLIST_FILE, "r") as f:
                data = json.load(f)
            if data:
                return [WatchItem(**item) for item in data]
        _old_path = Path(__file__).resolve().parent.parent / "data" / "watchlist.json"
        if _old_path.exists() and _old_path.stat().st_size > 4:
            with open(_old_path, "r") as f:
                data = json.load(f)
            if data:
                items = [WatchItem(**item) for item in data]
                _save_watchlist(items)
                return items
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("Failed to load watchlist: %s", e)
    return []


def _save_watchlist(items: list[WatchItem]) -> None:
    try:
        with open(WATCHLIST_FILE, "w") as f:
            json.dump([item.dict() for item in items], f, indent=2)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("Failed to save watchlist: %s", e)


# OI 变化率的回看窗口（秒）：15m 周期看 15 分钟，其余周期统一看 1 小时。
# 仅调整取数口径，评分权重与阈值保持不变。
OI_LOOKBACK_SECONDS = {"15m": 15 * 60, "1H": 60 * 60, "4H": 60 * 60}
OI_MAX_HISTORY_SECONDS = 2 * 60 * 60
# 资金费率历史缓存：费率每 8 小时结算一次，30 分钟刷新一次足够
FUNDING_HIST_TTL_SECONDS = 30 * 60
FUNDING_HIST_MIN_POINTS = 20


def calc_oi_change_pct(samples, now_ts: float, lookback_s: int) -> float:
    """按时间窗口计算 OI 变化率（%）。

    samples 为升序 (ts, open_interest)；窗口覆盖不足 90% 时返回 0，
    避免启动初期用几秒钟的样本冒充 15m/1H 变化率。
    """
    if not samples:
        return 0.0
    current = samples[-1][1]
    if current <= 0:
        return 0.0
    if now_ts - samples[0][0] < lookback_s * 0.9:
        return 0.0
    target = now_ts - lookback_s
    prev = None
    for ts, oi in samples:
        if ts <= target and oi > 0:
            prev = oi
    if prev is None:
        return 0.0
    return round((current - prev) / prev * 100, 4)


def _analysis_to_dict(analysis) -> dict:
    """将 AnalysisResult dataclass 转为可 JSON 序列化的 dict"""
    d = asdict(analysis)
    d["indicators"] = analysis.indicators
    d["components"] = analysis.components
    return d


class MarketService:
    def __init__(self) -> None:
        saved = _load_watchlist()
        self._watch_items = saved if saved else [
            WatchItem(symbol="BTC-USDT", alias="Bitcoin", timeframe=settings.default_timeframes[1]),
            WatchItem(symbol="ETH-USDT", alias="Ethereum", timeframe=settings.default_timeframes[1]),
        ]
        self._latest_prices = {}
        self._latest_signals_cache = {}
        self._prev_cvd = {}
        self._prev_oi = {}  # 兼容保留：不再参与评分
        self._oi_samples: dict[str, deque] = {}  # 每币种的 OI 采样序列，用于 15m/1H 变化率
        self._funding_hist: dict[str, tuple] = {}  # symbol -> (fetched_at, [rate_pct, ...])
        self._trackers: dict[str, DirectionTracker] = {}  # v2.2：每个币种一个方向跟踪器
        self._alerts = AlertStore(settings.signal_cooldown_minutes)
        self._db = SignalDB()  # v2.2：SQLite 持久化
        self._started_at = datetime.now(timezone.utc)
        # 最近一次成功取数时间：网络状态与“数据停更”判断以此为准
        self._last_success_at = None
        # 最近一次取数异常（诊断用；成功后清空）
        self.last_error = None
        self._client = OKEClient(settings.oke_base_url, settings.oke_api_key, settings.oke_secret_key)
        self._executor = ThreadPoolExecutor(max_workers=10)
        # 单币种内部 8 个行情接口并行拉取，避免串行耗时超过 5 秒轮询周期
        self._fetch_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="oke-fetch")

    @staticmethod
    def _calc_cvd(trades: list) -> float:
        total = 0.0
        for trade in trades:
            size = float(trade.get("size", 0) or 0)
            if trade.get("side") == "buy":
                total += size
            elif trade.get("side") == "sell":
                total -= size
        return total

    def _funding_percentile(self, symbol: str, rate_pct: float):
        """当前费率在过去约 100 期（≈33 天）中的分位（0-100）；样本不足返回 None。

        历史按 30 分钟缓存，避免每 5 秒轮询都打历史接口。
        """
        now = time.time()
        cached = self._funding_hist.get(symbol)
        if not cached or now - cached[0] > FUNDING_HIST_TTL_SECONDS:
            try:
                points = self._client.fetch_funding_rate_history(symbol, 100)
                rates = [round(float(p.get("rate") or 0) * 100, 6) for p in points]
            except Exception as exc:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).warning("funding history failed %s: %s", symbol, exc)
                rates = cached[1] if cached else []
            self._funding_hist[symbol] = (now, rates)
            cached = self._funding_hist[symbol]
        rates = cached[1]
        if len(rates) < FUNDING_HIST_MIN_POINTS:
            return None
        below = sum(1 for r in rates if r < rate_pct)
        equal = sum(1 for r in rates if r == rate_pct)
        return round((below + 0.5 * equal) / len(rates) * 100, 2)

    def list_watch_items(self):
        return self._watch_items

    def list_available_coins(self):
        return self._client.fetch_all_tickers()

    def add_watch_item(self, item: WatchItem) -> WatchItem:
        self._watch_items = [x for x in self._watch_items if x.symbol != item.symbol]
        self._watch_items.append(item)
        _save_watchlist(self._watch_items)
        return item

    def remove_watch_item(self, symbol: str) -> None:
        self._watch_items = [x for x in self._watch_items if x.symbol != symbol]
        self._latest_prices.pop(symbol, None)
        self._latest_signals_cache.pop(symbol, None)
        _save_watchlist(self._watch_items)

    def _refresh_one(self, item: WatchItem) -> None:
        """v2.1：刷新单个币种数据（8 个接口并行拉取）"""
        f_ticker = self._fetch_pool.submit(self._client.fetch_ticker, item.symbol)
        f_candles = self._fetch_pool.submit(self._client.fetch_candles, item.symbol, item.timeframe)
        f_oi = self._fetch_pool.submit(self._client.fetch_open_interest, item.symbol)
        f_funding = self._fetch_pool.submit(self._client.fetch_funding_rate, item.symbol)
        f_mark = self._fetch_pool.submit(self._client.fetch_mark_price, item.symbol)
        f_index = self._fetch_pool.submit(self._client.fetch_index_price, item.symbol)
        f_trades = self._fetch_pool.submit(self._client.fetch_trades, item.symbol)
        f_books = self._fetch_pool.submit(self._client.fetch_books, item.symbol)

        ticker = f_ticker.result()
        candles = f_candles.result()
        open_interest = f_oi.result()
        funding_rate = f_funding.result()
        # 统一口径：换算成 %（与评分阈值一致），并计算当前费率在历史中的分位。
        # 历史不足时 percentile=None，评分侧退回绝对阈值。
        rate_pct = round((funding_rate.get("funding_rate") or 0) * 100, 6)
        funding_input = {
            "rate": rate_pct,
            "percentile": self._funding_percentile(item.symbol, rate_pct),
        }
        mark_price = f_mark.result()
        index_price = f_index.result()
        trades = f_trades.result()
        books = f_books.result()

        # OI 变化口径：15m 周期取 15 分钟变化，其余周期取 1 小时变化；
        # 窗口不足时返回 0，评分权重与阈值不变。
        current_oi = open_interest.get("open_interest", 0) or 0
        now_ts = time.time()
        samples = self._oi_samples.setdefault(item.symbol, deque())
        samples.append((now_ts, current_oi))
        while samples and now_ts - samples[0][0] > OI_MAX_HISTORY_SECONDS:
            samples.popleft()
        lookback = OI_LOOKBACK_SECONDS.get(item.timeframe, 60 * 60)
        oi_change_pct = calc_oi_change_pct(samples, now_ts, lookback)
        open_interest["change_pct"] = oi_change_pct
        self._prev_oi[item.symbol] = current_oi

        # v2.1 使用新信号引擎
        signal = signal_engine.evaluate(
            item.symbol, candles, ticker["price"], item.timeframe,
            open_interest, funding_input, trades, books,
        )

        previous_price = self._latest_prices.get(item.symbol, {}).get("price", ticker["price"])
        ticker["previous_price"] = previous_price

        # 计算 CVD
        cvd = self._calc_cvd(trades)
        prev_cvd = self._prev_cvd.get(item.symbol, cvd)
        signal["cvd"] = cvd
        signal["cvd_change"] = cvd - prev_cvd
        # 供预测特征快照留档：原始持仓量与变化率
        signal["open_interest"] = dict(open_interest)

        # 向后兼容：old signal 格式的 flat 字段
        analysis = signal["analysis"]
        signal["macd"] = analysis.indicators.get("macd", {})
        signal["volatility"] = analysis.indicators.get("atr14") or 0

        # 向后兼容：funding_rate dict 格式（analysis.py 旧代码依赖）
        signal["funding_rate_dict"] = {
            **funding_rate,
            "funding_rate": rate_pct,
            "percentile": funding_input["percentile"],
        }

        # 波动率与仓位建议：API 与预测快照共用同一份计算结果
        try:
            profile = volatility_profile(
                candles, analysis.indicators.get("atr14"), ticker["price"],
            )
            # 下行风险刻度：只调仓位与止损距离，不参与方向与评分；未就绪时保持 ATR 口径
            if settings.risk_scale_enabled and profile.get("available"):
                try:
                    from app.services.downside_risk_service import downside_risk_service
                    profile = apply_downside_scale(
                        profile, downside_risk_service.get_scale(item.symbol),
                    )
                except Exception as exc:  # noqa: BLE001
                    logging.getLogger(__name__).warning("risk scale skipped: %s", exc)
            signal["position"] = profile
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("position profile skipped: %s", exc)
            signal["position"] = {"available": False, "reason": "计算失败"}

        # 影子评分：只落库对比，任何异常都不影响正式评分与信号
        try:
            from app.services.shadow_score import shadow_snapshot
            shadow = shadow_snapshot(analysis, oi_change_pct)
            self._db.save_shadow_score(item.symbol, item.timeframe, shadow, oi_change_pct)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning("shadow score skipped: %s", exc)

        # v2.2：方向抖动控制 — 三层过滤
        if item.symbol not in self._trackers:
            self._trackers[item.symbol] = DirectionTracker(item.symbol)
        tracker = self._trackers[item.symbol]
        raw_dir = analysis.direction
        raw_score = analysis.score if analysis.score is not None else 0
        stabilized = tracker.feed(raw_dir, raw_score)
        # 只观测：记录原始/稳定方向的翻转频率，供健康页与异常排查使用
        try:
            from app.services.health_monitor import direction_monitor
            direction_monitor.record(item.symbol, raw_dir, stabilized["direction"])
        except Exception:  # noqa: BLE001
            pass
        # 更新分析结果为稳定方向
        signal["raw_direction"] = raw_dir  # 保留原始方向供诊断
        analysis.direction = stabilized["direction"]
        # 评分也使用稳定后的分数（实际未改变，保持与原始评分一致）
        # 但标记是否发生过方向变更
        signal["direction_changed"] = stabilized["should_notify"]

        # v2.2：标记价格 / 指数价格
        mark_px = mark_price.get("mark_price", 0) or 0
        idx_px = index_price.get("index_price", 0) or 0
        signal["mark_price"] = mark_px
        signal["index_price"] = idx_px
        signal["mark_index_spread"] = round(mark_px - idx_px, 2) if idx_px else 0
        signal["mark_index_spread_pct"] = round((mark_px - idx_px) / idx_px * 100, 4) if idx_px else 0

        self._latest_prices[item.symbol] = ticker
        self._latest_signals_cache[item.symbol] = signal
        self._prev_cvd[item.symbol] = cvd
        self._last_success_at = datetime.now(timezone.utc)

        # V3.0：有方向的判断按节流规则留档（同一币种同方向默认 30 分钟一条）
        try:
            prediction_id = prediction_logger.maybe_log(item.symbol, signal, ticker.get("price"))
            # 预测落库后写旁路上下文；MTF/订单流未预热时对应字段为 null，不影响预测本身
            if prediction_id:
                prediction_context_service.record(
                    prediction_id, item.symbol, item.timeframe,
                    signal=signal, price=ticker.get("price"),
                )
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("Failed to save prediction: %s", e)

        # v2.2：保存信号到 SQLite（判断变化才落行，原始快照压缩降采样）
        try:
            self._db.save_signal_sampled(
                item.symbol, signal,
                score_delta=settings.signal_score_delta,
                heartbeat_minutes=settings.signal_heartbeat_minutes,
                snapshot_minutes=settings.raw_snapshot_minutes,
            )
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("Failed to save signal to DB: %s", e)

        # v2.2：Event Bus 发布事件
        try:
            event_bus.publish("signal:updated", {"symbol": item.symbol, "signal": signal})
            event_bus.publish("price:updated", {"symbol": item.symbol, "price": ticker})
        except Exception:
            pass

        self._maybe_emit_alert(item.symbol, signal, ticker)

    def refresh_all(self) -> None:
        futures = {
            self._executor.submit(self._refresh_one, item): item
            for item in self._watch_items
        }
        for future in as_completed(futures):
            item = futures[future]
            try:
                future.result()
                self.last_error = None
            except Exception as e:
                self.last_error = f"{item.symbol}: {type(e).__name__}: {e}"
                import logging
                logging.getLogger(__name__).error(
                    "Refresh failed for %s: %s", item.symbol, e
                )

    def snapshot(self) -> dict:
        """v2.1 快照：signals 中包含 AnalysisResult 序列化数据"""
        signals_for_frontend = {}
        for symbol, signal in self._latest_signals_cache.items():
            s = dict(signal)
            analysis = signal.get("analysis")
            if analysis:
                s["analysis"] = _analysis_to_dict(analysis)
            signals_for_frontend[symbol] = s

        last_success = self._last_success_at
        return {
            # updated_at 表示“数据实际更新时间”，长时间取数失败时不会假装更新
            "updated_at": (last_success or self._started_at).isoformat(),
            "last_success_at": last_success.isoformat() if last_success else None,
            "last_error": self.last_error,
            "watch_items": [item.dict() for item in self._watch_items],
            "prices": self._latest_prices,
            "signals": signals_for_frontend,
            "alerts": self._alerts.list(20),
        }

    def last_success_at(self):
        """最近一次成功取数时间（UTC）；从未成功则为 None"""
        return self._last_success_at

    def latest_signals(self):
        result = []
        for symbol, signal in self._latest_signals_cache.items():
            s = dict(signal)
            analysis = signal.get("analysis")
            if analysis:
                s["analysis"] = _analysis_to_dict(analysis)
            result.append(s)
        return result

    def _maybe_emit_alert(self, symbol: str, signal: dict, ticker: dict) -> None:
        """v2.2 告警：使用 5 分档去重键 + 2 分钟冷却期"""
        price = ticker["price"]
        analysis = signal.get("analysis")
        if not analysis:
            return

        direction = analysis.direction
        score = analysis.score
        level = analysis.level

        # v2.5.2：不再用分数门槛决定是否告警（总分已改为参考指数）
        if direction == "NEUTRAL":
            return

        # v2.2：使用 5 分档去重键（替代 v2.1 的价格级去重）
        key = AlertStore.make_key(symbol, direction, score)
        if not self._alerts.should_emit(key):
            return

        direction_label = "做多" if direction == "LONG" else "做空"
        alert = {
            "symbol": symbol,
            "title": f"{symbol} {direction_label}信号 ({score}分/{level})",
            "price": price,
            "trend": level,
            "reason": " ; ".join(analysis.reasons) if analysis.reasons else "",
            "timeframe": signal.get("timeframe"),
            "score": score,
            "direction_label": direction_label,
            "timestamp": analysis.timestamp,
        }
        self._alerts.add(alert)

        # v2.2：保存分析快照到 SQLite
        try:
            components = analysis.components or {}
            self._db.save_analysis_snapshot(symbol, components)
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("Failed to save analysis snapshot: %s", e)


market_service = MarketService()
