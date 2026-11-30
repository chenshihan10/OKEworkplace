"""绩效质量视图：毛/净分离、分视界、置信区间、成本门槛、品种分类、影子评分与运行监控。

只读统计，不参与任何评分/判断。供前端「研究」页使用（/api/v3/performance/quality）。
"""
from __future__ import annotations

import random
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
