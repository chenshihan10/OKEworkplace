"""绩效质量视图：毛/净分离、分视界、置信区间、成本门槛、品种分类、影子评分与运行监控。

只读统计，不参与任何评分/判断。供前端「研究」页使用（/api/v3/performance/quality）。
"""
from __future__ import annotations

import json
import random
import zlib
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.core.config import settings
from app.services.db_store import SignalDB

BOOTSTRAP_ROUNDS = 300
BOOTSTRAP_SEED = 20261127
PERCENTILES = (2.5, 97.5)


def _pct(value: Optional[float], digits: int = 3) -> Optional[float]:
    return None if value is None else round(value * 100, digits)


def _percentile(sorted_values: List[float], p: float) -> Optional[float]:
    if not sorted_values:
        return None
    k = (len(sorted_values) - 1) * (p / 100.0)
    lo, hi = int(k), min(int(k) + 1, len(sorted_values) - 1)
    frac = k - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def _metrics(rows: List[dict]) -> Dict:
    verified = [r for r in rows if r.get("outcome") in ("WIN", "LOSS", "FLAT")]
    wins = sum(1 for r in verified if r["outcome"] == "WIN")
    losses = sum(1 for r in verified if r["outcome"] == "LOSS")
    flats = sum(1 for r in verified if r["outcome"] == "FLAT")
    nets = [float(r["net_return"]) for r in verified if r.get("net_return") is not None]
    grosses = [float(r["gross_return"]) for r in verified if r.get("gross_return") is not None]
    return {
        "wins": wins,
        "losses": losses,
        "flats": flats,
        "win_rate": (wins / len(verified) * 100) if verified else None,
        "directional_accuracy": (wins / (wins + losses) * 100) if (wins + losses) else None,
        "avg_net_pct": (sum(nets) / len(nets) * 100) if nets else None,
        "median_gross_pct": (sorted(grosses)[len(grosses) // 2] * 100) if grosses else None,
    }


def _bootstrap(rows: List[dict]) -> Dict:
    """对结果行做有放回重采样，给胜率/方向准确率/平均净收益的 95% 区间。"""
    if len(rows) < 10:
        return {"method": "sample_too_small", "n": len(rows)}
    rng = random.Random(BOOTSTRAP_SEED)
    samples = {"win_rate": [], "directional_accuracy": [], "avg_net_pct": []}
    n = len(rows)
    for _ in range(BOOTSTRAP_ROUNDS):
        picked = [rows[rng.randrange(n)] for _ in range(n)]
        m = _metrics(picked)
        for key in samples:
            if m.get(key) is not None:
                samples[key].append(m[key])
    out = {"method": "percentile", "rounds": BOOTSTRAP_ROUNDS, "n": n, "ci": {}}
    for key, values in samples.items():
        values.sort()
        out["ci"][key] = [
            None if not values else round(_percentile(values, PERCENTILES[0]), 2),
            None if not values else round(_percentile(values, PERCENTILES[1]), 2),
        ]
    return out


def _symbol_class(symbol: str) -> str:
    base = (symbol or "").split("-")[0].upper()
    return "tokenized_stock" if base in {s.upper() for s in settings.tokenized_stock_symbols} else "crypto"


class PerformanceQuality:
    def __init__(self) -> None:
        self._db = SignalDB()

    def overview(self, schema: Optional[int] = 2,
                 shadow_version: Optional[int] = None) -> Dict:
        """schema 过滤预测口径；shadow_version 过滤影子评分版本（None 为全量）。"""
        cost_pct = 2 * (settings.verify_fee_rate + settings.verify_slippage_rate) * 100
        with self._db._connect() as conn:  # noqa: SLF001  只读查询
            conn.row_factory = None
            raw = list(conn.execute(
                "SELECT p.id, p.symbol, p.direction, r.horizon, r.verify_status, "
                "r.outcome, r.gross_return, r.net_return, "
                "COALESCE(f.schema_version, 1) AS schema_version "
                "FROM predictions p JOIN prediction_results r ON r.prediction_id = p.id "
                "LEFT JOIN prediction_features f ON f.prediction_id = p.id"
            ))
        all_rows = [dict(zip(
            ("prediction_id", "symbol", "direction", "horizon", "verify_status",
             "outcome", "gross_return", "net_return", "schema_version"), r))
            for r in raw]
        schema_counts: Dict[str, int] = {}
        for r in all_rows:
            key = str(r["schema_version"])
            schema_counts[key] = schema_counts.get(key, 0) + 1
        rows = [r for r in all_rows if schema is None or r["schema_version"] == schema]

        def build(group_rows: List[dict]) -> Dict:
            preds = len({r["prediction_id"] for r in group_rows})
            base = {
                "predictions": preds,
                "results": len(group_rows),
                "verified": sum(1 for r in group_rows if r["outcome"] in ("WIN", "LOSS", "FLAT")),
            }
            base.update(_metrics(group_rows))
            base["ci"] = _bootstrap(group_rows)
            verified = [r for r in group_rows if r["outcome"] in ("WIN", "LOSS", "FLAT")]
            cover = [r for r in verified if (r.get("gross_return") or 0) * 100 > cost_pct]
            base["cost_pct"] = round(cost_pct, 3)
            base["gross_cover_rate_pct"] = round(len(cover) / len(verified) * 100, 2) if verified else None
            base["cost_verdict"] = (
                "毛收益不足以覆盖成本" if base["median_gross_pct"] is not None
                and base["median_gross_pct"] <= cost_pct else "毛收益高于成本门槛"
            )
            return base

        horizons = sorted({r["horizon"] for r in rows if r["horizon"]})
        by_horizon = []
        for h in horizons:
            item = build([r for r in rows if r["horizon"] == h])
            item["horizon"] = h
            by_horizon.append(item)

        symbols = sorted({r["symbol"] for r in rows})
        by_symbol = []
        for s in symbols:
            item = build([r for r in rows if r["symbol"] == s])
            item["symbol"] = s
            item["class"] = _symbol_class(s)
            by_symbol.append(item)

        classes = {}
        for cls in ("crypto", "tokenized_stock"):
            group = [r for r in rows if _symbol_class(r["symbol"]) == cls]
            classes[cls] = build(group)

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "schema_filter": schema,
            "schema_counts": schema_counts,
            "overall": build(rows),
            "by_horizon": by_horizon,
            "by_symbol": by_symbol,
            "by_class": classes,
            "shadow": self._shadow_stats(shadow_version),
            "monitor": self._monitor_stats(),
            "definition": {
                "win_rate": "WIN / 已回验（含 FLAT 分母）",
                "directional_accuracy": "WIN / (WIN+LOSS)",
                "avg_net_pct": "已验证结果的平均净收益（含 FLAT），已扣双边手续费与滑点",
                "median_gross_pct": "已验证结果毛收益中位数，未扣成本",
                "gross_cover_rate_pct": "毛收益 > 单次成本的占比，衡量成本门槛",
                "ci": "对结果行做 300 次有放回重采样的 2.5%~97.5% 分位区间",
                "class": "代币化股票按 OKE_TOKENIZED_STOCK_SYMBOLS 划分",
                "schema": "schema=2 仅新口径（资金费率分位+仓位参数），1 为旧口径，null 为不过滤",
            },
        }

    def _shadow_stats(self, version: Optional[int] = None) -> Dict:
        """影子评分统计，按 score_version 分组；version 只影响顶层聚合，versions 始终给全量分组。

        说明：影子记录当前没有与预测结果关联，因此这里的“表现”指影子与正式评分的
        差值分布（含方差、零 OI 占比、时间范围），不是胜率。
        """
        with self._db._connect() as conn:  # noqa: SLF001
            conn.row_factory = None
            raw = list(conn.execute(
                "SELECT symbol, official_score, shadow_score, official_oi, shadow_oi, "
                "oi_change_pct, created_at, COALESCE(score_version, 1) "
                "FROM shadow_scores"
            ))
        if not raw:
            return {"rows": 0, "version_filter": version, "versions": {}}
        cols = ("symbol", "official_score", "shadow_score", "official_oi", "shadow_oi",
                "oi_change_pct", "created_at", "score_version")
        data = [dict(zip(cols, r)) for r in raw]

        def aggregate(rows: List[dict]) -> Dict:
            if not rows:
                return {"rows": 0}
            gaps = [(d["shadow_score"] or 0) - (d["official_score"] or 0) for d in rows]
            oi_gaps = [(d["shadow_oi"] or 0) - (d["official_oi"] or 0) for d in rows]
            mean_gap = sum(gaps) / len(gaps)
            zero_change = sum(1 for d in rows if not d["oi_change_pct"])
            by_symbol = {}
            for d in rows:
                by_symbol.setdefault(d["symbol"], []).append(
                    (d["shadow_score"] or 0) - (d["official_score"] or 0))
            return {
                "rows": len(rows),
                "avg_official_score": round(
                    sum(d["official_score"] or 0 for d in rows) / len(rows), 2),
                "avg_shadow_score": round(
                    sum(d["shadow_score"] or 0 for d in rows) / len(rows), 2),
                "avg_gap": round(mean_gap, 2),
                "avg_oi_gap": round(sum(oi_gaps) / len(oi_gaps), 2),
                "gap_std": round(
                    (sum((g - mean_gap) ** 2 for g in gaps) / len(gaps)) ** 0.5, 2),
                "gap_range": [min(gaps), max(gaps)],
                "zero_oi_change_share_pct": round(zero_change / len(rows) * 100, 2),
                "first_at": min(d["created_at"] for d in rows),
                "last_at": max(d["created_at"] for d in rows),
                "by_symbol": {
                    s: round(sum(v) / len(v), 2) for s, v in sorted(by_symbol.items())
                },
            }

        versions = {}
        for ver in sorted({d["score_version"] for d in data}):
            versions[str(ver)] = aggregate([d for d in data if d["score_version"] == ver])

        filtered = data if version is None else [
            d for d in data if d["score_version"] == version]
        result = aggregate(filtered)
        result["version_filter"] = version
        result["versions"] = versions
        result["note"] = (
            "v1 为旧 OI 口径（变化不可用时固定低分），v2 起 OI 对齐正式分项；"
            "影子暂未与预测结果关联，表现只体现与正式分的差值分布"
        )
        return result

    def _monitor_stats(self) -> Dict:
        now = datetime.now(timezone.utc)
        bucket = (now - timedelta(minutes=now.minute % 15,
                                  seconds=now.second, microseconds=now.microsecond))
        bucket_str = bucket.strftime("%Y-%m-%dT%H:%M")
        with self._db._connect() as conn:  # noqa: SLF001
            conn.row_factory = None
            recent = list(conn.execute(
                "SELECT symbol, created_at FROM predictions "
                "WHERE substr(created_at,1,10) >= date('now','-1 day')"
            ))
            dup_buckets = list(conn.execute(
                "SELECT symbol, substr(created_at,1,13) || ':' || "
                "printf('%02d', (CAST(substr(created_at,15,2) AS INT)/15)*15) AS bucket, "
                "COUNT(*) AS c FROM predictions "
                "WHERE substr(created_at,1,10) >= date('now','-1 day') "
                "GROUP BY symbol, bucket HAVING c > 1 ORDER BY c DESC LIMIT 10"
            ))
            over_results = list(conn.execute(
                "SELECT COUNT(*) FROM (SELECT prediction_id FROM prediction_results "
                "GROUP BY prediction_id HAVING COUNT(*) > 3)"
            ))
            null_tf = list(conn.execute(
                "SELECT COUNT(*) FROM predictions WHERE timeframe IS NULL OR timeframe = ''"
            ))
        per_candle = {}
        for symbol, created_at in recent:
            if created_at.startswith(bucket_str):
                per_candle[symbol] = per_candle.get(symbol, 0) + 1
        return {
            "current_candle": bucket_str + "Z",
            "current_candle_writes": per_candle,
            "duplicate_buckets_24h": [
                {"symbol": s, "bucket": b, "count": c} for s, b, c in dup_buckets
            ],
            "results_over_3_per_prediction": over_results[0][0] if over_results else 0,
            "predictions_without_timeframe": null_tf[0][0] if null_tf else 0,
            "direction_flips": _direction_snapshot(),
        }


    def trend(self, days: int = 14, horizon: Optional[str] = None,
              schema: Optional[int] = 2) -> Dict:
        """按自然日聚合的准确率/收益趋势；样本不足的日期只给计数不给结论。

        schema 默认 2（新口径）；1 为旧口径；None 为不过滤。
        """
        days = max(1, min(int(days), 90))
        end = datetime.now(timezone.utc)
        start_day = (end - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        sql = ("SELECT date(r.verified_at) AS d, r.outcome, r.net_return, "
               "COALESCE(f.schema_version, 1) AS schema_version "
               "FROM prediction_results r "
               "JOIN predictions p ON p.id = r.prediction_id "
               "LEFT JOIN prediction_features f ON f.prediction_id = r.prediction_id "
               "WHERE r.outcome IN ('WIN','LOSS','FLAT') AND r.verified_at >= ?")
        params: List = [start_day.isoformat()]
        if horizon:
            sql += " AND r.horizon = ?"
            params.append(horizon)
        if schema is not None:
            sql += " AND COALESCE(f.schema_version, 1) = ?"
            params.append(schema)
        with self._db._connect() as conn:  # noqa: SLF001  只读查询
            rows = list(conn.execute(sql, params))

        buckets: Dict[str, Dict] = {}
        for day, outcome, net, _schema_version in rows:
            b = buckets.setdefault(day, {"wins": 0, "losses": 0, "flats": 0,
                                         "net_sum": 0.0, "net_n": 0})
            if outcome == "WIN":
                b["wins"] += 1
            elif outcome == "LOSS":
                b["losses"] += 1
            else:
                b["flats"] += 1
            if net is not None:
                b["net_sum"] += float(net)
                b["net_n"] += 1

        series = []
        cursor = start_day.date()
        while cursor <= end.date():
            key = cursor.isoformat()
            b = buckets.get(key)
            verified = (b["wins"] + b["losses"] + b["flats"]) if b else 0
            item = {
                "date": key,
                "verified": verified,
                "wins": b["wins"] if b else 0,
                "losses": b["losses"] if b else 0,
                "flats": b["flats"] if b else 0,
                "win_rate": None,
                "directional_accuracy": None,
                "avg_net_pct": None,
                "insufficient_sample": verified < 30,
            }
            if verified:
                item["win_rate"] = round(item["wins"] / verified * 100, 2)
                denom = item["wins"] + item["losses"]
                item["directional_accuracy"] = (
                    round(item["wins"] / denom * 100, 2) if denom else None
                )
                if b["net_n"]:
                    item["avg_net_pct"] = round(b["net_sum"] / b["net_n"] * 100, 3)
            series.append(item)
            cursor += timedelta(days=1)

        return {
            "days": days,
            "horizon": horizon or "all",
            "schema": schema,
            "start": start_day.isoformat(),
            "end": end.isoformat(),
            "min_sample": 30,
            "note": "按 verified_at 自然日聚合；样本 <30 的日期不给结论；schema 默认 2（新口径）",
            "series": series,
        }


    # ── 风险视角：R 倍数 / 止损触发 / MFE-MAE / 成本 ──────────────

    @staticmethod
    def _stop_distance_pct(schema, blob):
        """从既有特征快照取该笔的初始风险（止损距离%）；无快照返回 None。"""
        if not blob:
            return None
        try:
            payload = json.loads(zlib.decompress(blob))
        except Exception:  # noqa: BLE001
            return None
        if schema in (2, 3):
            vol = payload.get("volatility") or {}
            if schema >= 3 and vol.get("stop_distance_pct"):
                # schema 3 起止损距离可能被下行风险分位放宽，R 的分母以实际距离为准
                return round(float(vol["stop_distance_pct"]), 4)
            atr, mult = vol.get("atr_pct"), vol.get("stop_multiplier")
        else:
            ind = (payload.get("analysis") or {}).get("indicators") or {}
            atr_raw, price = ind.get("atr14"), payload.get("price")
            atr = (atr_raw / price * 100) if (atr_raw and price) else None
            mult = None
        if not atr:
            return None
        return round(float(atr) * float(mult or settings.atr_stop_multiplier), 4)

    def risk_view(self) -> Dict:
        """风险视角统计：全部用已落库字段，不新增采集。

        R = 净收益 ÷ 初始风险；初始风险仅对存有特征快照的预测可算，
        因此 R 部分会明确标注覆盖率。
        """
        cost_pct = 2 * (settings.verify_fee_rate + settings.verify_slippage_rate) * 100
        with self._db._connect() as conn:  # noqa: SLF001  只读查询
            raw = list(conn.execute(
                "SELECT p.id, p.symbol, p.direction, r.horizon, r.gross_return, "
                "r.net_return, r.mfe, r.mae, r.estimated_cost, "
                "f.schema_version, f.payload_z "
                "FROM predictions p JOIN prediction_results r ON r.prediction_id = p.id "
                "LEFT JOIN prediction_features f ON f.prediction_id = p.id "
                "WHERE r.outcome IN ('WIN','LOSS','FLAT')"
            ))
        rows = []
        risk_cache: Dict[int, Optional[float]] = {}
        for (pid, symbol, direction, horizon, gross, net, mfe, mae,
             est_cost, schema, blob) in raw:
            if pid not in risk_cache:
                risk_cache[pid] = self._stop_distance_pct(schema, blob)
            rows.append({
                "prediction_id": pid, "symbol": symbol, "direction": direction,
                "horizon": horizon, "gross": gross, "net": net,
                "mfe": mfe, "mae": mae, "cost": est_cost,
                "risk_pct": risk_cache[pid],
            })
        return self._risk_summary(rows, cost_pct)

    def _risk_summary(self, rows: List[dict], cost_pct: float) -> Dict:
        def dist(values: List[float]) -> Dict:
            vals = sorted(values)
            if not vals:
                return {"p25": None, "p50": None, "p75": None, "p90": None, "mean": None}
            return {
                "p25": round(_percentile(vals, 25), 3),
                "p50": round(_percentile(vals, 50), 3),
                "p75": round(_percentile(vals, 75), 3),
                "p90": round(_percentile(vals, 90), 3),
                "mean": round(sum(vals) / len(vals), 3),
            }

        r_rows = [r for r in rows
                  if r["risk_pct"] and r["net"] is not None and r["risk_pct"] > 0]
        r_values = [r["net"] * 100 / r["risk_pct"] for r in r_rows]
        edges = (-2.0, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0)
        labels = ["≤ -2R", "-2 ~ -1.5R", "-1.5 ~ -1R", "-1 ~ -0.5R", "-0.5 ~ 0R",
                  "0 ~ 0.5R", "0.5 ~ 1R", "1 ~ 1.5R", "1.5 ~ 2R", "≥ 2R"]
        counts = [0] * len(labels)
        for value in r_values:
            idx = 0
            while idx < len(edges) and value > edges[idx]:
                idx += 1
            counts[idx] += 1
        total_r = len(r_values)

        triggered = [r for r in r_rows
                     if r["mae"] is not None and r["mae"] * 100 >= r["risk_pct"]]
        triggered_ids = {id(r) for r in triggered}
        not_triggered = [r for r in r_rows if id(r) not in triggered_ids]
        r_of = lambda items: [i["net"] * 100 / i["risk_pct"] for i in items]  # noqa: E731

        by_horizon = []
        for horizon in sorted({r["horizon"] for r in r_rows}):
            group = [r for r in r_rows if r["horizon"] == horizon]
            vals = r_of(group)
            trig = [r for r in group
                    if r["mae"] is not None and r["mae"] * 100 >= r["risk_pct"]]
            by_horizon.append({
                "horizon": horizon,
                "samples": len(group),
                "avg_r": round(sum(vals) / len(vals), 3) if vals else None,
                "median_r": round(_percentile(sorted(vals), 50), 3) if vals else None,
                "stop_trigger_rate_pct": round(len(trig) / len(group) * 100, 1) if group else None,
            })

        excursion = [r for r in rows if r["mfe"] is not None and r["mae"] is not None]
        gross_values = [r["gross"] * 100 for r in rows if r["gross"] is not None]
        total_gross = sum(gross_values)
        total_abs_gross = sum(abs(v) for v in gross_values)
        total_cost = cost_pct * len(gross_values)
        positive_gross = sum(v for v in gross_values if v > 0)
        mean_gross = total_gross / len(gross_values) if gross_values else None
        wins = sum(1 for r in rows if r["net"] is not None and r["net"] > 0)
        losses = sum(1 for r in rows if r["net"] is not None and r["net"] <= 0)

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "sample": {
                "results": len(rows),
                "r_available": len(r_rows),
                "r_coverage_pct": round(len(r_rows) / len(rows) * 100, 1) if rows else None,
            },
            "r": {
                "mean": round(sum(r_values) / len(r_values), 3) if r_values else None,
                "median": round(_percentile(sorted(r_values), 50), 3) if r_values else None,
                "p25": round(_percentile(sorted(r_values), 25), 3) if r_values else None,
                "p75": round(_percentile(sorted(r_values), 75), 3) if r_values else None,
                "p90": round(_percentile(sorted(r_values), 90), 3) if r_values else None,
                "positive_share_pct": round(
                    sum(1 for v in r_values if v > 0) / len(r_values) * 100, 1) if r_values else None,
                "buckets": [
                    {"label": label, "count": count,
                     "share_pct": round(count / total_r * 100, 1) if total_r else 0}
                    for label, count in zip(labels, counts)
                ],
                "note": "R = 净收益 ÷ 初始风险（止损距离）；仅存有特征快照的预测可算",
            },
            "stop": {
                "samples": len(r_rows),
                "triggered": len(triggered),
                "trigger_rate_pct": round(len(triggered) / len(r_rows) * 100, 1) if r_rows else None,
                "avg_r_triggered": round(
                    sum(r_of(triggered)) / len(triggered), 3) if triggered else None,
                "avg_r_not_triggered": round(
                    sum(r_of(not_triggered)) / len(not_triggered), 3) if not_triggered else None,
                "note": "以 MAE ≥ 止损距离 视为触发（路径口径，未还原分钟级顺序）",
            },
            "excursion": {
                "samples": len(excursion),
                "mfe_pct": dist([r["mfe"] * 100 for r in excursion]),
                "mae_pct": dist([r["mae"] * 100 for r in excursion]),
                "note": "MFE/MAE 为持有窗口内的最大有利/不利偏移，相对入场价；覆盖全部有路径数据的回验结果",
            },
            "cost": {
                "per_trade_pct": round(cost_pct, 3),
                "samples": len(gross_values),
                "gross_le_cost_samples": sum(1 for v in gross_values if v <= cost_pct),
                "gross_le_cost_share_pct": round(
                    sum(1 for v in gross_values if v <= cost_pct)
                    / len(gross_values) * 100, 1) if gross_values else None,
                "total_cost_pct": round(total_cost, 1),
                "total_gross_pct": round(total_gross, 1),
                "cost_over_gross_pct": round(total_cost / abs(total_gross) * 100, 1)
                if total_gross else None,
                "cost_over_abs_gross_pct": round(total_cost / total_abs_gross * 100, 1)
                if total_abs_gross else None,
                "positive_gross_pct": round(positive_gross, 1),
                "cost_over_positive_gross_pct": round(total_cost / positive_gross * 100, 1)
                if positive_gross else None,
                "mean_gross_pct": round(mean_gross, 3) if mean_gross is not None else None,
                "note": "成本已从净收益中扣除；这里单独量化它占样本与毛收益的比例",
            },
            "by_horizon": by_horizon,
            "win_rate_reference": {
                "win_rate_pct": round(wins / (wins + losses) * 100, 1) if (wins + losses) else None,
                "note": "仅作参考，不参与风险排序",
            },
        }


def _direction_snapshot() -> list:
    try:
        from app.services.health_monitor import direction_monitor
        return direction_monitor.snapshot()
    except Exception:  # noqa: BLE001
        return []


performance_quality = PerformanceQuality()


def performance_quality_overview(schema: Optional[int] = 2,
                                 shadow_version: Optional[int] = None) -> Dict:
    return performance_quality.overview(schema=schema, shadow_version=shadow_version)


def performance_trend_view(days: int = 14, horizon: Optional[str] = None,
                           schema: Optional[int] = 2) -> Dict:
    return performance_quality.trend(days=days, horizon=horizon, schema=schema)


def performance_risk_view() -> Dict:
    return performance_quality.risk_view()
